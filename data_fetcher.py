"""The only module in this package that touches yfinance.

Every other module (indicators, scoring, storage, scanner) works exclusively
with the `FetchResult` this module returns. That boundary is deliberate: a
paid data source can replace `fetch_history`'s internals later without any
other module changing, and every yfinance-specific quirk (retry shape, column
presence, TASE sparsity) is dealt with in exactly one place.

Retry/validate shape mirrors the parent dashboard's `data_sources.py`
(`_validate` raises on a response that looks failed/partial, so the retry
loop treats "empty response" and "network exception" as the same kind of
failure -- an empty frame on attempt 1 of a rate-limited-but-valid ticker
deserves the same retry a timeout would get).
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field

import pandas as pd
import yfinance as yf

from .config import (
    AUTO_ADJUST,
    BACKOFF_JITTER_SECONDS,
    BASE_BACKOFF_SECONDS,
    MAX_ATTEMPTS,
    MIN_BARS_REQUIRED,
    REQUEST_TIMEOUT_SECONDS,
    market_of,
)

# The completed-session rule lives in `session.py`, not here, so the dashboard
# bridge can share this module's definition of "complete" without importing
# the fetcher itself. See that module's docstring.
from .session import drop_incomplete_bars

logger = logging.getLogger(__name__)

DEFAULT_PERIOD = "2y"  # matches config.DEFAULT_FETCH_PERIOD; kept local to avoid a
# circular read-back import loop should config ever need to import this module.
OHLCV_COLUMNS = ("Open", "High", "Low", "Close", "Volume")


@dataclass
class FetchResult:
    """Data plus enough provenance to report a problem instead of hiding it.

    `nan_counts` is computed on the frame as returned by yfinance, BEFORE any
    row is dropped -- so it reflects what was actually missing, not what
    survived cleanup. `dropped_rows` is rows removed because Close was
    entirely NaN (unusable for every indicator regardless of formula); any
    other NaN (e.g. Volume on a thin TASE session) is left in place for
    indicators.py to handle explicitly, never silently zeroed here.
    """

    ticker: str
    market: str
    frame: pd.DataFrame
    attempts: int = 1
    message: str = ""
    nan_counts: dict[str, int] = field(default_factory=dict)
    dropped_rows: int = 0
    # Bars removed because the session had not finished -- counted separately
    # from `dropped_rows` on purpose. "No Close" and "not over yet" are
    # different facts about different failures, and a single counter would make
    # a scan run mid-session look like a data-quality problem.
    incomplete_rows: int = 0

    @property
    def ok(self) -> bool:
        return not self.frame.empty

    @property
    def has_min_history(self) -> bool:
        """Whether this ticker cleared MIN_BARS_REQUIRED (config.py) -- the
        z-score-chain-derived floor below which a composite score would be
        computed over too small a sample to mean anything."""
        return len(self.frame) >= MIN_BARS_REQUIRED


def _validate(frame: pd.DataFrame | None) -> pd.DataFrame:
    """Raise on anything that looks like a failed or partial response.

    Raising here (rather than returning a sentinel) is what lets the retry
    loop treat "empty response" and "network exception" identically -- both
    are just reasons to try again, up to MAX_ATTEMPTS.
    """
    if frame is None or frame.empty:
        raise ValueError("empty response")
    missing = [c for c in OHLCV_COLUMNS if c not in frame.columns]
    if missing:
        raise ValueError(f"missing columns: {missing}")
    return frame


def _fetch_with_retry(ticker: str, period: str) -> tuple[pd.DataFrame, int]:
    """Fetch one ticker's raw history, retrying with jittered exponential backoff."""
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            raw = yf.Ticker(ticker).history(
                period=period,
                interval="1d",
                auto_adjust=AUTO_ADJUST,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            return _validate(raw), attempt
        # Broad by design: yfinance raises several different exception types
        # for the same underlying "try again" situations (network, JSON
        # decode, rate limit), and a scan over dozens of tickers must not die
        # because one of them hit a transient failure.
        except Exception as exc:
            last_error = exc
            if attempt < MAX_ATTEMPTS:
                delay = BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                delay += random.uniform(0, BACKOFF_JITTER_SECONDS)
                logger.debug(
                    "fetch attempt %d/%d failed for %s (%s); retrying in %.2fs",
                    attempt,
                    MAX_ATTEMPTS,
                    ticker,
                    exc,
                    delay,
                )
                time.sleep(delay)
    raise last_error if last_error else RuntimeError("unreachable")


def fetch_history(ticker: str, period: str = DEFAULT_PERIOD) -> FetchResult:
    """Fetch one ticker's daily OHLCV history.

    Never raises. A bad, delisted, or rate-limited ticker comes back as a
    FetchResult with an empty frame and a message -- so a scan over the full
    universe can skip one failure and keep going, and that failure is
    reported (logged + carried in the result) rather than silent.
    """
    market = market_of(ticker)
    try:
        raw, attempts = _fetch_with_retry(ticker, period)
    # Broad by design: see the matching comment in _fetch_with_retry.
    except Exception as exc:
        logger.warning("fetch failed for %s after %d attempt(s): %s", ticker, MAX_ATTEMPTS, exc)
        return FetchResult(
            ticker=ticker, market=market, frame=pd.DataFrame(), attempts=MAX_ATTEMPTS, message=str(exc)
        )

    # Report what was actually missing before anything gets dropped.
    nan_counts = {col: int(raw[col].isna().sum()) for col in OHLCV_COLUMNS}

    before = len(raw)
    frame = raw[raw["Close"].notna()].copy()
    frame.index.name = "Date"
    dropped = before - len(frame)

    if dropped:
        level = logging.INFO if market == "IL" else logging.WARNING
        # TASE sparsity is expected and unremarkable; the same drop rate on a
        # US large-cap would be a genuine data-quality surprise worth a louder log.
        logger.log(level, "%s: dropped %d/%d row(s) with no Close", ticker, dropped, before)

    # Applied HERE, at the one boundary every consumer crosses, rather than in
    # each of them. `score_fetched`, `trading_days`, `backfill` and the
    # measurement tools all read this frame, so none of them can forget the
    # check or implement a second version of it that drifts.
    frame, incomplete = drop_incomplete_bars(frame)
    if incomplete:
        logger.info(
            "%s: held back %d bar(s) dated today or later in the exchange's timezone -- "
            "an unfinished session is not a completed bar",
            ticker,
            incomplete,
        )

    messages = []
    if dropped:
        messages.append(f"dropped {dropped} row(s) with no Close")
    if incomplete:
        messages.append(f"held back {incomplete} unfinished session bar(s)")

    return FetchResult(
        ticker=ticker,
        market=market,
        frame=frame,
        attempts=attempts,
        message="; ".join(messages),
        nan_counts=nan_counts,
        dropped_rows=dropped,
        incomplete_rows=incomplete,
    )


if __name__ == "__main__":
    # Smoke test: one US ticker, one TASE ticker, raw output printed for
    # visual inspection -- including the numbers that settled the TASE
    # currency question (Close is in AGOROT, not ILS), which is why
    # config.py carries MIN_AVG_TURNOVER_USD and MIN_AVG_TURNOVER_AGOROT as
    # two separately named floors rather than one converted number.
    #
    # The comment here used to name a LIQUIDITY_FLOOR_TURNOVER["IL"]
    # placeholder. That constant was renamed during the liquidity-floor work
    # and this was the last reference to it left in the tree.
    #
    # Run:  python -m scanner.data_fetcher
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    for demo_ticker in ("AAPL", "TEVA.TA"):
        print(f"\n{'=' * 70}\n{demo_ticker}\n{'=' * 70}")
        result = fetch_history(demo_ticker)
        print(f"ok={result.ok}  market={result.market}  attempts={result.attempts}  rows={len(result.frame)}")
        print(f"has_min_history={result.has_min_history}  (need {MIN_BARS_REQUIRED})")
        if result.message:
            print(f"message: {result.message}")
        print(f"nan_counts (pre-drop): {result.nan_counts}")

        if result.ok:
            print(f"date range: {result.frame.index[0].date()} -> {result.frame.index[-1].date()}")
            print("\ntail(5):")
            print(result.frame.tail(5))

            recent = result.frame.tail(20)
            turnover = recent["Close"] * recent["Volume"]
            last_close = float(result.frame["Close"].iloc[-1])
            last_volume = float(result.frame["Volume"].iloc[-1])
            print(f"\nlast Close: {last_close:,.4f}")
            print(f"last Volume: {last_volume:,.0f}")
            print(f"20-session avg turnover (Close * Volume): {turnover.mean():,.2f}")
