"""CLI entry point: argparse, mode dispatch.

  scan      one-time scan over the universe, printed as a ranked table
  watch     not implemented yet (step 6)
  backtest  not implemented yet (step 7)

Usage:  python -m scanner.scanner scan [--market {both,us,il}] [--top N]
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pandas as pd

from . import config as c
from .data_fetcher import fetch_history
from .indicators import average_turnover
from .scoring import TickerScore, score_ticker
from .session import calendar_date, calendar_index
from .storage import (
    Exclusion,
    Provenance,
    ScanStatus,
    WriteOutcome,
    phantom_group_keys,
    read_history,
    record_scan_detail,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScanOutcome:
    """What one ticker produced in one scan: a score, or why there isn't one.

    Replaces `TickerScore | None`. That signature collapsed five distinct
    outcomes into one `None`, so `run_scan` could not tell a fetch failure from
    a liquidity exclusion and storage had nothing to record -- which is how a
    name gets dropped with no trace that it was ever considered, and how
    survivorship bias enters through the back door.

    One type rather than a union or a tuple: no `isinstance` dispatch at the
    call site, and nothing to unpack positionally.
    """

    ticker: str
    market: str
    status: ScanStatus
    as_of: pd.Timestamp | None = None
    score: TickerScore | None = None
    detail: str = ""

    @property
    def is_scored(self) -> bool:
        return self.status is ScanStatus.SCORED

    def __post_init__(self) -> None:
        """Enforce: scored iff a score is attached.

        This is the guard that makes a sixth status impossible to add
        carelessly. Introduce one, forget to decide whether it carries a score,
        and construction fails here rather than producing an outcome that some
        consumer silently mishandles.
        """
        if self.is_scored and self.score is None:
            raise ValueError(f"{self.ticker}: SCORED outcome must carry a score")
        if not self.is_scored and self.score is not None:
            raise ValueError(f"{self.ticker}: {self.status.value} outcome must not carry a score")


def _universe_for(market: str) -> list[str]:
    return {"both": c.UNIVERSE, "us": c.US_TICKERS, "il": c.IL_TICKERS}[market]


def _turnover_unit(market: str) -> str:
    """The unit turnover is measured in for this market.

    Extracted so the exclusion detail and the log line cannot describe the same
    number in different units -- the whole reason config keeps two separately
    named floors instead of one global threshold.
    """
    return "agorot" if market == "IL" else "USD"


@dataclass(frozen=True)
class LiquidityCheck:
    """A liquidity verdict together with the numbers behind it.

    `passes_liquidity_floor` answers yes/no, which is all the scan needs -- an
    excluded ticker is excluded. A caller that has to *explain* the verdict
    needs the margin too: "below the floor" and "at 0.25% of the floor" are
    very different warnings to put in front of someone.

    Exists so the dashboard can render that without importing
    `scanner.indicators` to re-measure turnover itself, and so the badge it
    shows and the detail written to storage are the same string by
    construction rather than two formatters that can drift.
    """

    ticker: str
    market: str
    turnover: float  # NaN when it could not be computed
    floor: float
    unit: str

    @property
    def is_measurable(self) -> bool:
        return self.turnover == self.turnover  # not NaN

    @property
    def passes(self) -> bool:
        """Unknown liquidity does NOT pass -- it is not the same claim as
        sufficient liquidity. See `passes_liquidity_floor`."""
        return self.is_measurable and self.turnover >= self.floor

    @property
    def ratio(self) -> float:
        """Turnover as a multiple of the floor. NaN when unmeasurable."""
        if not self.is_measurable or not self.floor:
            return float("nan")
        return self.turnover / self.floor

    def describe(self) -> str:
        """The margin in words. Language-neutral: the dashboard translates the
        surrounding label, not this measurement."""
        if not self.is_measurable:
            return (
                f"{c.LIQUIDITY_LOOKBACK_DAYS}-session avg turnover could not be computed; "
                f"floor {self.floor:,.0f} {self.unit}"
            )
        # 3 significant figures, not 2 decimal places: a name at 0.25% of its
        # floor would print "0.00x" under %.2f, losing exactly the
        # how-close-was-it information this string exists to carry.
        return (
            f"{c.LIQUIDITY_LOOKBACK_DAYS}-session avg turnover {self.turnover:,.0f} {self.unit} "
            f"vs floor {self.floor:,.0f} {self.unit} ({self.ratio:.3g}x)"
        )


def liquidity_check(ticker: str, market: str, frame, as_of, turnover: float | None = None) -> LiquidityCheck:
    """Measure `ticker`'s turnover against its market's floor. No logging.

    Pure measurement, so a caller can ask the question without producing a log
    line -- the dashboard renders a badge on every page load and should not
    write "EXCLUDED" to the log each time it does.
    """
    if turnover is None:
        turnover = average_turnover(frame, as_of)
    return LiquidityCheck(
        ticker=ticker,
        market=market,
        turnover=float(turnover),
        floor=float(c.min_avg_turnover_for(market)),
        unit=_turnover_unit(market),
    )


def passes_liquidity_floor(ticker: str, market: str, frame, as_of, turnover: float | None = None) -> bool:
    """Whether `ticker` clears its market's minimum average daily turnover.

    Both sides of this comparison are in the market's OWN native unit -- USD
    for US, agorot for TASE -- because neither the price series nor the floor
    is ever converted. That is the whole reason config exposes two separately
    named constants rather than one number (see config.min_avg_turnover_for).

    A NaN turnover (too little history, missing Close/Volume) does NOT pass.
    Unknown liquidity is not the same claim as sufficient liquidity, and a
    ticker whose turnover cannot be established is exactly the kind of thin
    or badly-covered name this floor exists to keep out of the ranking.

    `turnover` may be supplied by a caller that has already measured it, so the
    exclusion detail it writes to storage quotes the exact number this decision
    used. Recomputing it for the message instead would risk a detail that
    disagrees with its own verdict. Optional, so the 12 existing tests and any
    other caller keep working unchanged.

    Thin wrapper over `liquidity_check`: this function owns the logging, that
    one owns the measurement. A caller wanting the numbers without writing
    "EXCLUDED" to the log on every page render has somewhere else to go.
    """
    check = liquidity_check(ticker, market, frame, as_of, turnover=turnover)

    if not check.is_measurable:
        logger.info(
            "%s [%s]: EXCLUDED by liquidity floor -- turnover could not be computed "
            "(floor %s %s); unknown liquidity is not treated as passing",
            ticker,
            market,
            f"{check.floor:,.0f}",
            check.unit,
        )
        return False

    if not check.passes:
        logger.info(
            "%s [%s]: EXCLUDED by liquidity floor -- %s-session avg turnover %s %s is below the %s %s floor",
            ticker,
            market,
            c.LIQUIDITY_LOOKBACK_DAYS,
            f"{check.turnover:,.0f}",
            check.unit,
            f"{check.floor:,.0f}",
            check.unit,
        )
        return False

    return True


def scan_one(ticker: str, period: str = c.DEFAULT_FETCH_PERIOD) -> ScanOutcome:
    """Fetch and score one ticker. Always returns an outcome, never None.

    Five gates in a fixed order, each mapping to exactly one `ScanStatus`:

      1. fetch returned nothing            -> EXCLUDED_FETCH_FAILED
      2. fewer than MIN_BARS_REQUIRED bars -> EXCLUDED_INSUFFICIENT_HISTORY
      3. below the market's turnover floor -> EXCLUDED_LIQUIDITY
      4. scored, but no usable component   -> EXCLUDED_NO_USABLE_COMPONENTS
      5. otherwise                         -> SCORED

    **The order is what makes the statuses mutually exclusive.** Each gate
    assumes its predecessors passed -- gate 2 indexes `result.frame`, which only
    gate 1 can guarantee is non-empty; gate 3 needs enough history for a
    20-session turnover mean, which gate 2 guarantees. A ticker that would fail
    two gates is recorded against the first one it hits, so the reason is the
    earliest true one rather than whichever check happened to run.

    A ticker that scored on *some* components still comes back SCORED, flagged
    via `components_used`. That is a result worth seeing, not a failure --
    only a composite that is entirely NaN is an exclusion.
    """
    result = fetch_history(ticker, period=period)
    return score_fetched(result, ticker)


def score_fetched(result, ticker: str, as_of: pd.Timestamp | None = None) -> ScanOutcome:
    """Apply the five gates to an ALREADY-FETCHED result, at any bar.

    Split out of `scan_one` so a backfill can score many historical dates from
    one fetch: scoring costs ~4.7ms against ~966ms for a fetch, so re-fetching
    per date would be ~200x the work for identical output.

    Crucially this is the SAME implementation, not a parallel one. The gate
    ordering is what makes the statuses mutually exclusive and it is the part
    with tests; a second copy for historical dates would be free to drift.

    `as_of` defaults to the frame's last bar, which is what a live scan wants.
    Passing an earlier bar replays the gates as of that date.
    """
    if not result.ok:
        detail = result.message or "fetch returned no data"
        logger.warning("%s: no data (%s)", ticker, detail)
        # No as_of: there is no bar to name, and substituting today's date
        # would be exactly the wall-clock contamination storage avoids.
        return ScanOutcome(ticker, result.market, ScanStatus.EXCLUDED_FETCH_FAILED, detail=detail)

    if as_of is None:
        as_of = result.frame.index[-1]
    else:
        # Snap to a real bar in THIS frame.
        #
        # A caller replaying a date supplies a tz-naive calendar day, while
        # frames carry exchange-local timestamps (America/New_York,
        # Asia/Jerusalem). Comparing the two directly raises, and localising
        # the input would still leave `as_of` naming an instant no bar sits on
        # -- which `score_ticker`'s own `index <= as_of` would then interpret
        # differently from this function.
        #
        # Resolving to the last bar on or before that date gives every
        # downstream comparison the same tz-aware value taken from the data,
        # and matches the intent: "score as of the bar on or before D".
        index = result.frame.index
        calendar = calendar_index(index)
        target = calendar_date(as_of)
        on_or_before = index[calendar <= target]
        if on_or_before.empty:
            detail = f"no bar on or before {target:%Y-%m-%d}"
            return ScanOutcome(ticker, result.market, ScanStatus.EXCLUDED_INSUFFICIENT_HISTORY, detail=detail)
        as_of = on_or_before[-1]

    # Bars UP TO as_of, not the whole frame. For a live scan the two are equal,
    # but a backfill holds 2 years of bars while replaying a date early in that
    # window -- counting the whole frame would pass a date that genuinely had
    # too little history behind it, and score z-values over a sample that did
    # not exist yet.
    available = result.frame.loc[result.frame.index <= as_of]
    if len(available) < c.MIN_BARS_REQUIRED:
        detail = f"{len(available)} bar(s) available, MIN_BARS_REQUIRED={c.MIN_BARS_REQUIRED}"
        logger.info(
            "%s: %s -- z-scores would be computed over too small a sample to mean anything",
            ticker,
            detail,
        )
        return ScanOutcome(
            ticker,
            result.market,
            ScanStatus.EXCLUDED_INSUFFICIENT_HISTORY,
            as_of=as_of if len(available) else None,
            detail=detail,
        )

    # Liquidity floor, checked BEFORE scoring: an excluded ticker is excluded
    # from the output entirely, not scored and then filtered -- so a thin name
    # can never appear in a ranking at all.
    #
    # EXPECTED TO BE A NO-OP TODAY. Against the current 57-ticker universe
    # (US mega-caps + TA-35 constituents) every name clears its floor by two
    # to four orders of magnitude -- the thinnest are DIS at ~$810M/day and
    # PTNR.TA at ~673M agorot/day, versus floors of $2M and 200M agorot.
    # Zero exclusions here is the CORRECT result, not a sign the check is
    # broken. The floor only starts doing work once the universe includes
    # genuinely thin names, which is exactly when the single-print relative-
    # volume spike it guards against becomes possible.
    # Measured once, then handed to the gate, so the detail below quotes the
    # exact number the decision used rather than a second measurement of it.
    turnover = average_turnover(result.frame, as_of)
    check = liquidity_check(ticker, result.market, result.frame, as_of, turnover=turnover)
    if not passes_liquidity_floor(ticker, result.market, result.frame, as_of, turnover=turnover):
        # The stored detail and the dashboard's badge both come from
        # `describe()`, so two formatters cannot drift into describing one
        # measurement differently.
        return ScanOutcome(
            ticker,
            result.market,
            ScanStatus.EXCLUDED_LIQUIDITY,
            as_of=as_of,
            detail=check.describe(),
        )

    score = score_ticker(ticker, result.market, result.frame, as_of=as_of)

    if not score.ok:
        # Cleared every gate and still produced nothing scoreable. `scoring`'s
        # own note for this case is the bare "no usable components" -- it does
        # not record *why* each z-score came back NaN (those reasons are logged
        # at the indicator and z-score layers but not carried on the score), so
        # the detail names the components and says the reason is not on the row
        # rather than inventing one.
        unusable = sorted(name for name, component in score.components.items() if not component.usable)
        detail = (
            f"no usable component z-score: {', '.join(unusable) or 'none computed'}"
            f" -- per-component reasons are logged at scan time, not carried on the score"
        )
        logger.info("%s: %s", ticker, detail)
        return ScanOutcome(
            ticker,
            result.market,
            ScanStatus.EXCLUDED_NO_USABLE_COMPONENTS,
            as_of=as_of,
            detail=detail,
        )

    return ScanOutcome(ticker, result.market, ScanStatus.SCORED, as_of=as_of, score=score, detail=score.note)


def scan_outcomes(
    market: str = "both",
    period: str = c.DEFAULT_FETCH_PERIOD,
    results: dict | None = None,
) -> list[ScanOutcome]:
    """Scan a universe and return an outcome for EVERY ticker, scored or not.

    One row per name considered, which is what storage needs: a scan that
    reported only its survivors would leave an evaluation layer unable to tell
    a name that was never in the universe from one that was dropped.

    Order follows the universe, not the ranking -- `run_scan` sorts. Keeping
    this unsorted means the caller can zip it back against the universe.

    THE BAR SCORED IS THE MARKET'S LATEST TRADED SESSION, resolved once per
    market rather than per ticker. Scoring each ticker at its own last bar is
    what recorded IL 2026-09-18: the provider's stub bar for a day TASE never
    opened is that ticker's last bar, and one ticker cannot tell a dead
    exchange from its own halt. `trading_days` can, because it sees the whole
    market -- so the verdict is taken there, once, and handed down.

    Resolved HERE rather than inside `score_fetched` because that function
    holds one ticker's result and cannot see the group. Passing `as_of` in
    reuses the parameter `backfill` already replays with, rather than adding a
    second mechanism for the same idea.
    """
    universe = _universe_for(market)
    logger.info("scanning %d ticker(s) [%s]", len(universe), market)

    # Fetch once, score from the result. A caller that also wants missed
    # days passes the frames back in rather than paying for them twice.
    if results is None:
        results = _fetch_universe(market, period)

    as_of_by_market: dict[str, pd.Timestamp] = {}
    for one_market in ("US", "IL"):
        days = trading_days(results, one_market)
        if days:
            as_of_by_market[one_market] = days[-1]
            logger.info("%s: scoring the latest traded session, %s", one_market, f"{days[-1]:%Y-%m-%d}")

    # A market with no traded session at all (every fetch failed, or every
    # date dead) falls through to `score_fetched`'s own default. Nothing
    # recordable can come of it -- a failed fetch has no bar and an all-zero
    # market is refused by `record_scan` -- so this degrades rather than raises.
    outcomes = [
        score_fetched(results[ticker], ticker, as_of=as_of_by_market.get(c.market_of(ticker)))
        for ticker in universe
    ]

    by_status = Counter(outcome.status.value for outcome in outcomes)
    scored = by_status.get(ScanStatus.SCORED.value, 0)
    logger.info(
        "scanned %d ticker(s): %d scored, %d excluded (%s)",
        len(outcomes),
        scored,
        len(outcomes) - scored,
        ", ".join(f"{status}={count}" for status, count in sorted(by_status.items()) if status != "scored")
        or "none",
    )
    return outcomes


def _fetch_universe(market: str, period: str) -> dict[str, object]:
    """One fetch per ticker. The expensive half of everything below."""
    universe = _universe_for(market)
    with ThreadPoolExecutor(max_workers=c.MAX_FETCH_WORKERS) as pool:
        results = list(pool.map(lambda t: fetch_history(t, period=period), universe))
    return dict(zip(universe, results, strict=True))


def trading_days(results: dict, market: str, start=None, end=None) -> list[pd.Timestamp]:
    """Dates on which `market` actually traded, taken from the data.

    There is no correct alternative to asking the data. The US and TASE run
    different holiday calendars, so a computed calendar would need both and
    would rot silently.

    The UNION of bar dates across the market's tickers, not one probe ticker's:
    a single halted name would otherwise erase a real trading day. Free, because
    the frames are already fetched.

    A DATE ON WHICH NOBODY TRADED IS NOT A TRADING DAY. This function always
    claimed that and used to return the union of BAR dates, which is a
    different thing -- the provider emits a stub bar for a day the exchange was
    shut, so a phantom date was indistinguishable from a real one here. That
    gap is why the live scan scored IL 2026-09-18, a day TASE never opened.

    The test is the same one `storage.phantom_group_keys` applies to rows
    before writing them: a date is dropped only when EVERY ticker in the market
    printed a non-NaN zero. One halted name cannot remove a date, which is the
    same protection the union above already provides, and an all-NaN date is
    kept because unknown is not the same claim as dead.

    Every consumer inherits it -- `scan_outcomes` for the bar it scores,
    `backfill` and `_gap_fill` for the days they replay -- so none of them has
    to remember the distinction or implement it again.
    """
    dates: set[pd.Timestamp] = set()
    volumes: list[tuple[str, pd.Timestamp, object]] = []

    for ticker, result in results.items():
        if c.market_of(ticker) != market or not result.ok:
            continue
        frame = result.frame
        index = calendar_index(frame.index)
        dates.update(index)
        if "Volume" in frame.columns:
            volumes.extend(zip([market] * len(index), index, frame["Volume"], strict=True))

    phantom = {day for _, day in phantom_group_keys(volumes)}
    selected = sorted(dates - phantom)
    if start is not None:
        selected = [d for d in selected if d >= pd.Timestamp(start)]
    if end is not None:
        selected = [d for d in selected if d <= pd.Timestamp(end)]
    return selected


def missing_days(
    results: dict,
    market: str,
    recorded: set,
    start=None,
    end=None,
) -> list[pd.Timestamp]:
    """Trading days in range with no rows in `recorded`, for one market."""
    return [day for day in trading_days(results, market, start, end) if day not in recorded]


def scan_dates(
    results: dict,
    market: str,
    dates: Sequence[pd.Timestamp],
) -> list[ScanOutcome]:
    """Replay the gates across many dates from already-fetched frames.

    The whole point of the fetch/score split: 20 dates x 57 tickers is 20x the
    scoring (~5s) and 1x the fetching, not 20x both.
    """
    outcomes: list[ScanOutcome] = []
    for ticker, result in results.items():
        if c.market_of(ticker) != market:
            continue
        for as_of in dates:
            outcomes.append(score_fetched(result, ticker, as_of=as_of))
    return outcomes


def backfill(
    market: str = "both",
    days: int = 10,
    period: str = c.DEFAULT_FETCH_PERIOD,
    path=None,
    provenance: Provenance = Provenance.BACKFILL,
    exclude: Sequence[pd.Timestamp] | None = None,
    results: dict | None = None,
) -> int:
    """Reconstruct history for the last `days` trading days. Returns rows written.

    SURVIVORSHIP WARNING, and it is why these rows are labelled: this works
    from today's frames, so it sees only the tickers that still exist and still
    fetch *today*. A name delisted last month is not in the universe at all,
    and a name whose fetch failed on some past date has a bar for it now. The
    liquidity floor replays correctly -- `average_turnover` is point-in-time --
    but fetch failures and delistings cannot be reconstructed. See
    `storage.Provenance`.

    That is why `provenance` defaults to BACKFILL here and why
    `storage.read_history` excludes it by default. A gap fill of genuinely
    missed recent days passes GAP_FILL instead, and is grouped with live rows
    because the exclusions it could not record are days old rather than years.

    `exclude` names dates this call must not touch, whatever `days` spans.
    `scanner/tools/audit_history.py` passes the gap-fill window: a date the
    gap-fill path could have taken must never be written as a reconstruction,
    because the label would be a false statement about where the data came
    from. Ordering the two calls would usually achieve the same thing, and
    "usually" is not the standard for a provenance label.

    `results` lets a caller that has already fetched the universe hand the
    frames over rather than paying for them twice -- the same economy
    `_gap_fill` relies on.
    """
    if results is None:
        results = _fetch_universe(market, period)
    blocked = {pd.Timestamp(d).normalize() for d in (exclude or ())}
    recorded_by_market = _recorded_dates(path)

    scores: list[TickerScore] = []
    exclusions: list[Exclusion] = []
    total_days = 0

    for one_market in ("US", "IL"):
        if market != "both" and one_market.lower() != market:
            continue
        available = trading_days(results, one_market)
        if not available:
            continue
        wanted = available[-days:]
        pending = [
            d
            for d in wanted
            if d not in recorded_by_market.get(one_market, set())
            and pd.Timestamp(d).normalize() not in blocked
        ]
        if not pending:
            logger.info("%s: all %d requested day(s) already recorded", one_market, len(wanted))
            continue

        total_days += len(pending)
        logger.info(
            "%s: scoring %d missing day(s) from %s to %s",
            one_market,
            len(pending),
            f"{pending[0]:%Y-%m-%d}",
            f"{pending[-1]:%Y-%m-%d}",
        )
        for outcome in scan_dates(results, one_market, pending):
            if outcome.score is not None:
                scores.append(outcome.score)
            else:
                exclusions.append(
                    Exclusion(
                        ticker=outcome.ticker,
                        market=outcome.market,
                        status=outcome.status,
                        as_of=outcome.as_of,
                        detail=outcome.detail,
                    )
                )

    if not scores and not exclusions:
        logger.info("backfill: nothing to record")
        return 0

    written = record_scan_detail(
        scores=scores, exclusions=exclusions, path=path, provenance=provenance
    ).written
    logger.info("backfill: %d row(s) across %d day(s)", written, total_days)
    return written


def _recorded_dates(path) -> dict[str, set]:
    """Dates already on file, per market.

    Reads ALL provenances: a day already backfilled must not be backfilled
    again, even though the default read would hide those rows.

    `include_invalid_sessions=True` for the same reason, and it is deliberate
    rather than an oversight -- do not "fix" it. This function asks what is
    PHYSICALLY ON FILE, not what is valid: it exists so a day is not scored and
    appended twice. An invalid session's rows are still on disk and
    `record_scan` will still refuse the duplicate key, so hiding them here
    would only make `backfill`/`_gap_fill` re-fetch and re-score a day that
    cannot be written, and log that it was filling days it then did not fill.
    """
    frame = read_history(path=path, provenance=list(Provenance), include_invalid_sessions=True)
    if frame.empty:
        return {}
    return {market: set(rows["as_of"].dropna()) for market, rows in frame.groupby("market", observed=True)}


def _record_outcomes(outcomes: Sequence[ScanOutcome], provenance: Provenance, path=None) -> WriteOutcome:
    """Split outcomes into scores and exclusions and hand them to storage.

    Returns storage's own per-market account of the write rather than a row
    count: 0 rows written means "nothing new on the exchange" as often as it
    means "nothing to write", and only the first of those is worth a sentence
    on a screen. See `storage.WriteOutcome`.
    """
    scores = [outcome.score for outcome in outcomes if outcome.score is not None]
    exclusions = [
        Exclusion(
            ticker=outcome.ticker,
            market=outcome.market,
            status=outcome.status,
            as_of=outcome.as_of,
            detail=outcome.detail,
        )
        for outcome in outcomes
        if not outcome.is_scored
    ]
    return record_scan_detail(scores=scores, exclusions=exclusions, path=path, provenance=provenance)


def _gap_fill(
    results: dict,
    market: str,
    max_days: int,
    path=None,
    on_write: Callable[[WriteOutcome], None] | None = None,
) -> int:
    """Record recently missed trading days from frames already fetched.

    THE WINDOW IS `max_days` TRADING DAYS, and it used to be the whole fetch
    period. That is why this function had never once run: `missing` was
    measured against two years of bars, so it exceeded the limit
    unconditionally and refused every time. The evidence was a history with no
    gap-fill row in it at all.

    Bounding the window makes the limit reachable, and the two are now the same
    number by construction -- `missing_recent` cannot exceed `max_days` because
    the window only holds that many days.

    WHY BOUNDED IS CORRECT, and it is not mainly about cost. These rows are
    GAP_FILL, which `storage.read_history` includes by DEFAULT, and
    `Provenance` justifies that with "days the scan missed, whose data was
    available at the time, and whose rows are exactly what would have been
    recorded". True across a few days. False across two years: a reconstruction
    cannot record the fetch failures and delistings a live scan would have, so
    filling an old gap here would inject survivorship-biased rows into the
    measurement layer wearing the label "what the system actually saw" -- the
    exact trap `Provenance` exists to prevent. `storage.GAP_FILL_MAX_LAG_DAYS`
    already encodes the same judgement from the writing side.

    So an older gap is COUNTED AND REPORTED, never filled. And it should stay
    unfilled rather than be reconstructed later: live history begins when the
    system began recording, and letting it accumulate forward is a more
    truthful statement than a backfill that evaluation reads refuse to use by
    default anyway.

    The older gap logs at INFO, not WARNING, because it is a permanent
    steady-state condition rather than an anomaly -- and a permanent condition
    logged as a warning trains the reader to ignore the channel, which is
    exactly how the never-running bug above stayed invisible. The honest fix is
    that a standing gap should be visible in the UI rather than only in a log;
    that is not this function's to solve.
    """
    recorded = _recorded_dates(path)
    pending: list[pd.Timestamp] = []
    outcomes: list[ScanOutcome] = []

    for one_market in ("US", "IL"):
        if market != "both" and one_market.lower() != market:
            continue
        available = trading_days(results, one_market)
        if not available:
            continue
        # The latest bar is handled by the scan itself; only earlier days here.
        earlier = available[:-1]
        already = recorded.get(one_market, set())

        window = earlier[-max_days:]
        missing_recent = [d for d in window if d not in already]
        missing_older = [d for d in earlier[:-max_days] if d not in already]

        if missing_older:
            logger.info(
                "%s: %d trading day(s) before the %d-day automatic window are unrecorded "
                "(%s to %s). They are NOT being filled: a gap fill that old would be a "
                "reconstruction labelled as something the scan saw. `python -m scanner.scanner "
                "backfill` can record them explicitly as 'backfill', which evaluation reads "
                "exclude by default.",
                one_market,
                len(missing_older),
                max_days,
                f"{missing_older[0]:%Y-%m-%d}",
                f"{missing_older[-1]:%Y-%m-%d}",
            )

        if not missing_recent:
            continue
        pending.extend(missing_recent)
        outcomes.extend(scan_dates(results, one_market, missing_recent))

    if not outcomes:
        return 0
    outcome = _record_outcomes(outcomes, Provenance.GAP_FILL, path=path)
    if on_write is not None:
        on_write(outcome)
    written = outcome.written
    logger.info("gap fill: %d row(s) across %d missed day(s)", written, len(pending))
    return written


def run_scan(
    market: str = "both",
    period: str = c.DEFAULT_FETCH_PERIOD,
    persist: bool = True,
    gap_fill_days: int = c.GAP_FILL_MAX_DAYS,
    on_write: Callable[[WriteOutcome], None] | None = None,
) -> list[TickerScore]:
    """Scan a universe, record the whole scan, and return the ranked scores.

    Contract unchanged: only scoreable tickers, ranked. The exclusions go to
    storage, never into the ranking the CLI prints.

    `on_write` is how a caller learns what the write *did* without this
    function's return type changing to carry it. It is called once per write --
    the live one, then the gap fill if there is one -- with
    `storage.WriteOutcome`. A caller that only wants the ranking passes
    nothing and is unaffected.

    A callback rather than a second return value because the two writes are
    genuinely separate events with different provenance, and because every
    existing caller of this function wants exactly the list it already gets.

    **This is the only function that writes to the default history path**, and
    it writes unconditionally. A history that accumulates only when someone
    remembers a flag has holes, and a hole is indistinguishable from a day the
    scanner did not run -- so there is no CLI switch for this.

    That also keeps a backtest replay out of the live log structurally rather
    than by convention: a replay has no reason to call `run_scan` (which always
    scores the latest bar), and if it wants to persist it passes its own `path`
    to `record_scan`. `persist=False` exists for tests that want the scan
    without the side effect, not as a user-facing option.

    One batched write, on this thread, after the pool has finished -- not from
    inside the workers. 57 concurrent appends would need a lock and would turn
    one failure into dozens of partial ones.

    A storage failure is logged and swallowed by `record_scan`; the scan still
    returns its ranking. A lost row is bad, a lost scan is worse.
    """
    results = _fetch_universe(market, period)
    outcomes = scan_outcomes(market, period, results=results)

    if persist:
        live = _record_outcomes(outcomes, Provenance.LIVE)
        if on_write is not None:
            on_write(live)
        # Fill recently missed days from the frames already in hand. Riding on
        # this fetch is what makes it affordable -- a separate pass would pay
        # ~60s of fetching again for ~3s of scoring.
        _gap_fill(results, market, gap_fill_days, on_write=on_write)

    scores: list[TickerScore] = [outcome.score for outcome in outcomes if outcome.score is not None]
    scores.sort(key=lambda s: s.composite, reverse=True)
    return scores


def format_table(scores: list[TickerScore], top: int | None = None) -> str:
    """Ranked table. Shows every component's z-score, not just the composite,
    so a high score can be traced to which components drove it."""
    if not scores:
        return "No tickers could be scored."

    shown = scores[:top] if top else scores
    names = list(c.WEIGHTS)

    header = f"{'#':>3s}  {'ticker':<10s}{'mkt':<5s}{'composite':>11s}"
    for name in names:
        header += f"{name[:9]:>10s}"
    header += f"{'used':>6s}{'close':>12s}"

    lines = [header, "-" * len(header)]
    for rank, score in enumerate(shown, start=1):
        row = f"{rank:>3d}  {score.ticker:<10s}{score.market:<5s}{score.composite:>11.3f}"
        for name in names:
            z = score.zscore_of(name)
            row += f"{z:>10.2f}" if z == z else f"{'--':>10s}"  # z != z is NaN
        flag = "" if score.is_complete else "*"
        row += f"{score.components_used}/{len(names)}{flag:<2s}".rjust(6)
        row += f"{score.close:>12,.2f}"
        lines.append(row)

    incomplete = [s for s in shown if not s.is_complete]
    if incomplete:
        lines.append("")
        lines.append(f"* {len(incomplete)} ticker(s) scored on fewer than all {len(names)} components.")
        lines.append("  Composite is renormalised over the components present, not zero-filled.")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scanner", description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)

    scan_parser = subparsers.add_parser("scan", help="one-time scan over the universe")
    scan_parser.add_argument("--market", choices=("both", "us", "il"), default="both")
    scan_parser.add_argument("--period", default=c.DEFAULT_FETCH_PERIOD)
    scan_parser.add_argument("--top", type=int, default=None, help="show only the top N")
    scan_parser.add_argument("-v", "--verbose", action="store_true")

    backfill_parser = subparsers.add_parser("backfill", help="reconstruct history for recent trading days")
    backfill_parser.add_argument("--market", choices=("both", "us", "il"), default="both")
    backfill_parser.add_argument("--period", default=c.DEFAULT_FETCH_PERIOD)
    backfill_parser.add_argument(
        "--days", type=int, default=10, help="how many recent trading days to reconstruct"
    )
    backfill_parser.add_argument("-v", "--verbose", action="store_true")

    subparsers.add_parser("watch", help="live watch loop (not implemented -- step 6)")
    subparsers.add_parser("backtest", help="historical replay (not implemented -- step 7)")

    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO if getattr(args, "verbose", False) else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.mode == "scan":
        scores = run_scan(market=args.market, period=args.period)
        print(format_table(scores, top=args.top))
        print(f"\nScored {len(scores)} ticker(s).")
        return 0

    if args.mode == "backfill":
        # Explicit only, never automatic, and always labelled BACKFILL.
        # `storage.read_history` excludes those rows by default because they
        # carry a survivorship bias live rows do not -- see storage.Provenance.
        print(f"Reconstructing up to {args.days} trading day(s) per market.")
        print(
            "These rows are labelled 'backfill': they are computed from today's data, so they "
            "cannot record the fetch failures or delistings a live scan would have. Evaluation "
            "reads exclude them unless asked for explicitly."
        )
        written = backfill(market=args.market, days=args.days, period=args.period)
        print(f"Wrote {written} row(s).")
        return 0

    print(f"{args.mode} mode is not implemented yet.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
