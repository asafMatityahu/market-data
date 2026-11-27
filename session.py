"""What counts as a completed trading session.

Pure calendar and tape logic: frames in, dates out. No network, no I/O, no
yfinance import -- which is the whole reason it lives here rather than in
`data_fetcher`. `scanner_bridge` needs this predicate and may import
`scanner.*`, but `from scanner.data_fetcher import ...` in the bridge would
read as permission to use the scanner's fetcher, whatever the function's
purity, and the bridge deliberately keeps that private (see its `score_one`).
So the shared rule gets its own home and `data_fetcher` keeps its claim to be
the only module in the package touching yfinance.

Why one module rather than two copies
-------------------------------------
The thing that decides whether to SCAN (`scanner_bridge.latest_completed_bar`)
and the thing that decides whether to WRITE (`data_fetcher.fetch_history`) must
agree on what "complete" means. Two implementations of one rule is how they
drift apart, and here the drift is invisible until a scan records a session
that never happened -- which is exactly what did happen, three times, when the
two ends disagreed.

COMPLETENESS, NEVER MAGNITUDE
-----------------------------
Nothing here looks at how large a session was. A rule that rejected a session
for being unusually big would discard the four quarterly expiries -- the
highest-volume and most informative US sessions of the year -- and that is the
same class of error as trusting bad data, pointed the other way. Only two
things are consulted: the calendar, and whether the tape is dead.
"""

from __future__ import annotations

import logging

import pandas as pd

logger = logging.getLogger(__name__)

# The earliest calendar date anywhere on earth, used only when a frame arrives
# without a timezone. See `exchange_today`.
EARLIEST_TIMEZONE = "Etc/GMT+12"


def calendar_date(value) -> pd.Timestamp:
    """A bar's calendar date in its OWN exchange's local time. One scalar.

    THE RULE: strip the timezone, never convert it. yfinance localises each
    frame to its exchange, so a TASE bar is midnight `Asia/Jerusalem` and a US
    bar is midnight `America/New_York`. The date wanted is the one the exchange
    was open on, which is exactly the wall-clock date already sitting in the
    stamp -- so dropping the offset is right and re-expressing the instant in
    another zone is wrong.

    WHY THIS IS ONE FUNCTION NOW. The rule was reimplemented in six places
    across `session`, `scanner`, `storage` and three `tools` modules. It went
    wrong three times, and the third was the instructive one: the obvious fix,
    `pd.to_datetime(..., utc=True).normalize()`, silently relabelled every TASE
    Friday as a Thursday. Jerusalem midnight is 21:00 UTC the previous day, so
    conversion moves a positive-offset bar back a calendar day -- with no
    error, while erasing the exact quantity being measured. Note that a US bar
    survives the same mistake untouched (midnight EDT is 04:00 UTC, same date),
    which is why the bug hid: the market where it is harmless is the one most
    things are tested against.

    KNOWN SECOND IMPLEMENTATIONS, dashboard-side. The one-way rule forbids the
    dashboard importing `scanner/` except through `scanner_bridge`, so these
    stay separate, deliberately, and are listed here rather than left to be
    discovered -- the same bargain `scanner/tools/_bootstrap.py` documents:

      * `earnings_signal.py:135-136`, `earnings_signal.py:212`
      * `forecast_v3.py:180-182`
      * `forecast_monitor.py:169`, `forecast_monitor.py:235`

    All five strip rather than convert, audited 2026-09-22. If one of them ever
    grows a `utc=True`, it is this bug again.
    """
    stamp = pd.Timestamp(value)
    if stamp.tz is not None:
        stamp = stamp.tz_localize(None)
    return stamp.normalize()


def calendar_index(index) -> pd.DatetimeIndex:
    """`calendar_date` for a whole index, vectorised. Same rule, same warning.

    Separate from the scalar form because `DatetimeIndex.tz_localize(None)`
    does the job for the whole index at once, and mapping the scalar version
    over a 500-bar index to save four lines would be the slow way to be tidy.

    Accepts an index that is already tz-naive: `tz_localize(None)` is a no-op
    there, so callers do not each need the `if index.tz is not None` guard that
    six of them were carrying.
    """
    index = pd.DatetimeIndex(index)
    return (index.tz_localize(None) if index.tz is not None else index).normalize()


def exchange_today(frame: pd.DataFrame) -> pd.Timestamp:
    """Today's date in the exchange's own timezone, as a tz-naive date.

    Taken from the frame's index, which yfinance already returns localised to
    the exchange (`Asia/Jerusalem` for TASE, `America/New_York` for the US) --
    verified present on all 57 universe tickers. So this needs the exchange's
    TIMEZONE but not its HOURS, and no holiday calendar at all.

    The tz-less fallback is deliberately the earliest zone on earth rather than
    UTC. The guard keeps bars strictly BEFORE today, so a `today` computed too
    LATE keeps more bars and can admit an in-progress session; computed too
    EARLY it merely holds one extra bar back. UTC is too late for the Americas
    -- at 23:00 in New York it is already tomorrow in UTC, which would let that
    evening's unfinished bar through. UTC-12 can only ever be conservative.

    That branch is not hypothetical any more. The dashboard's fetch chain falls
    back to Stooq and AlphaVantage, both of which build a tz-naive index, so
    `scanner_bridge` reaches it whenever Yahoo is unavailable.
    """
    tz = getattr(frame.index, "tz", None)
    if tz is None:
        logger.warning(
            "frame has no timezone; falling back to %s for the completed-session "
            "check, which can only hold bars back, never release them early",
            EARLIEST_TIMEZONE,
        )
        tz = EARLIEST_TIMEZONE
    return pd.Timestamp.now(tz=tz).tz_localize(None).normalize()


def drop_incomplete_bars(frame: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Keep only bars dated strictly before today in the exchange's timezone.

    THE COMPLETENESS TEST. A bar dated 2026-09-14 when it is already 2026-09-15
    at the exchange is over, with certainty and without consulting anything: no
    session runs past midnight into the next calendar day. A bar dated today
    may or may not be finished, and nothing in the row distinguishes the two --
    which is how a scan at 08:19 UTC wrote 24 TASE rows at 6-26% of their own
    median volume and presented them as a completed session.

    Chosen over the provider's own `tradingPeriods` metadata, which is present
    for every universe ticker but is wrong in two ways that matter: it reports
    a full 09:50-17:30 session for TASE's shortened Friday, and it reported a
    complete session for 2026-09-18, a day on which all 24 TASE names traded
    zero volume. Metadata blind to exchange holidays cannot ground a
    completeness test. This rule needs no metadata at all.

    Costs one day of latency: today's bar is readable tomorrow. That is close
    to free in a system whose shortest indicator window is 10 bars, whose
    z-score baseline is 60, which requires 128 bars before it will score at
    all, and which has nothing acting intraday.
    """
    if frame.empty:
        return frame, 0

    today = exchange_today(frame)
    complete = calendar_index(frame.index) < today
    return frame[complete], int((~complete).sum())


def last_traded_session(frame: pd.DataFrame) -> pd.Timestamp | None:
    """The latest completed bar on which this frame actually traded, or None.

    Two filters, in order: drop bars that are not over yet, then drop bars with
    no volume. Returns a tz-naive, normalised date so it compares cleanly
    against `as_of`, which storage writes as a plain date.

    WHY ZERO VOLUME IS ALLOWED TO DISQUALIFY A BAR HERE, when the read and
    write rules both insist on judging a whole market at once:

    The group rule exists to protect OBSERVATIONS. A single zero-volume row is
    ambiguous between "the exchange was shut" and "this one name was halted",
    and dropping it per-row would delete a true observation about a halted
    name. That is the failure `storage.phantom_group_keys` is written to avoid.

    This function produces no observation. It produces a REFERENCE DATE, used
    only to ask "has the latest session been scanned yet?". Its frame is never
    scored, never stored, never measured. Skipping a zero-volume bar here
    discards nothing -- it moves a pointer.

    The ambiguity is still real, though, and it is resolved by the CALLER
    rather than here: `scanner_bridge.latest_completed_bar` asks two
    independent probes per market and takes the max. One halted name is covered
    by the other probe; both at zero on the same date is itself the evidence
    that the exchange was shut. That is the group rule in miniature, applied at
    the one place a single-ticker test would otherwise have been wrong.
    """
    complete, _ = drop_incomplete_bars(frame)
    if complete.empty or "Volume" not in complete.columns:
        return None

    traded = complete[complete["Volume"].fillna(0) > 0]
    if traded.empty:
        return None

    return calendar_date(traded.index[-1])
