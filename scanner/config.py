"""Scanner configuration: universe, indicator parameters, weights, run settings.

Every number an indicator or the scoring step uses lives here, not in the
calculation code -- so changing a lookback window or a weight never means
editing `indicators.py` or `scoring.py`.

Point-in-time convention (read this before touching indicators.py)
--------------------------------------------------------------------
Every indicator is computed "as of" a specific *completed* trading session,
never mid-session. Concretely: `as_of` identifies a bar that already exists in
the fetched history (its close is known), and every indicator uses only bars
with `index <= as_of`. "Today's volume" in the Relative Volume description
therefore means the volume on the `as_of` session -- which, when a scan is run
live, will in practice be *yesterday's* completed session until today's own
bar has closed. This is deliberate, not a limitation to patch around: yfinance
daily bars for a session in progress are unreliable/NaN until that session
closes, so treating the as_of bar as "the most recent completed session" is
what makes the exact same code path valid for both a live scan and a backtest
replay (rule: no separate implementation for the two).

The corollary for backtesting: a signal computed as of session T can only be
acted on starting at session T+1's Open -- never T's own Close, because T's
close is the moment the signal itself becomes fully known. `ENTRY_LAG_SESSIONS`
below encodes that lag explicitly rather than leaving it as an assumption
buried in the backtest code.
"""

from __future__ import annotations

import os
import pathlib

# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------
# Seeded from tickers already verified live against yfinance elsewhere in this
# project (see the dashboard's top-level config.py, which documents each TASE
# entry as individually checked). Not re-verified here, and deliberately not
# imported from that file -- see the package docstring for why this stays
# standalone. Step 2's data_fetcher smoke test is the first live check this
# list gets in *this* package; any ticker that turns out to be stale or wrong
# will surface there, and again as a per-ticker skip (never a silent zero)
# once the full-universe scan lands in step 4.

US_TICKERS: list[str] = [
    "AAPL",
    "MSFT",
    "GOOGL",
    "AMZN",
    "NVDA",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "CRM",
    "ADBE",
    "ORCL",
    "CSCO",
    "QCOM",
    "INTC",
    "NFLX",
    "JPM",
    "V",
    "MA",
    "GS",
    "BAC",
    "XOM",
    "CVX",
    "JNJ",
    "UNH",
    "PFE",
    "HD",
    "WMT",
    "COST",
    "PEP",
    "KO",
    "DIS",
    "MCD",
]

# .TA suffix required by yfinance for every TASE ticker.
IL_TICKERS: list[str] = [
    "POLI.TA",
    "LUMI.TA",
    "MZTF.TA",
    "DSCT.TA",
    "FIBI.TA",  # banks
    "PHOE.TA",
    "MGDL.TA",
    "HARL.TA",  # insurance
    "AZRG.TA",
    "MLSR.TA",
    "BIG.TA",  # real estate
    "NICE.TA",
    "TSEM.TA",
    "NVMI.TA",
    "CAMT.TA",  # tech/semis
    "BEZQ.TA",
    "PTNR.TA",  # telecom
    "TEVA.TA",
    "ICL.TA",
    "ESLT.TA",  # healthcare/industrials
    "DLEKG.TA",
    "ORA.TA",  # energy
    "SAE.TA",
    "STRS.TA",  # consumer
]


def market_of(ticker: str) -> str:
    """ "US" or "IL", from the ticker's suffix. The only market test in the package."""
    return "IL" if ticker.upper().endswith(".TA") else "US"


UNIVERSE: list[str] = US_TICKERS + IL_TICKERS

# ---------------------------------------------------------------------------
# Indicator windows
# ---------------------------------------------------------------------------
RELVOL_WINDOW = 20  # trailing sessions averaged for the volume baseline
BOLLINGER_WINDOW = 20
BOLLINGER_STD = 2.0
ATR_WINDOW = 14  # the ATR itself
ATR_BASELINE_WINDOW = 50  # trailing window of *ATR values* averaged as its baseline
MOMENTUM_WINDOW = 10  # rate-of-change lookback, in sessions

# Every raw indicator is z-scored against a rolling window of its OWN past
# values (mean/std), per the spec's opening line: "each [indicator] normalised
# to a z-score against that stock's own history". One shared window rather
# than four separately-tuned ones -- four raw-indicator windows plus four
# independent z-score windows is eight numbers to reason about before any
# real evidence exists about what's sensible. 60 sessions (~1 quarter)
# balances a statistically workable sample for a mean/std estimate against
# not demanding so much history that shorter-coverage TASE names get
# excluded outright. Easy to split into a per-indicator dict later once
# real scan output shows whether that's actually needed.
ZSCORE_BASELINE_WINDOW = 60


def _rolling_warmup(*windows: int) -> int:
    """Minimum bars for a chain of nested `.rolling(window=N)` stages to produce
    their first non-NaN value, where each stage is applied to the previous
    stage's own output series (e.g. rolling(50) applied to an ATR(14) series).

    pandas' `.rolling(N)` (default min_periods=N) needs N observations before
    its first valid output -- i.e. it costs (N-1) bars of run-up beyond the
    single bar it centers on. Costs compound additively down a chain: once a
    series itself only starts existing at some bar, a further rolling(M) stage
    needs M MORE valid values from that point on. So the whole chain needs
    sum(window - 1 for window in chain) + 1 raw input bars -- NOT the naive
    sum of the windows, which overcounts by one per stage after the first.
    """
    return sum(w - 1 for w in windows) + 1


# Full chain length per indicator: raw-indicator warm-up, THEN the z-score's
# own rolling(ZSCORE_BASELINE_WINDOW) applied on top of that raw series.
# Kept as named per-indicator constants (not just folded into one MIN_BARS_
# REQUIRED) so indicators.py can later report *which* indicator a ticker
# lacked enough history for, rather than one undifferentiated "insufficient
# history" -- consistent with rule 5 (missing data reported, never silently
# defaulted).
RELVOL_FULL_WARMUP = _rolling_warmup(RELVOL_WINDOW, ZSCORE_BASELINE_WINDOW)
BOLLINGER_FULL_WARMUP = _rolling_warmup(BOLLINGER_WINDOW, ZSCORE_BASELINE_WINDOW)
# ATR's raw stage is a *three*-stage chain, not two: True Range (max of
# High-Low, |High-prevClose|, |Low-prevClose|) needs the PREVIOUS bar's close
# to produce even its first value -- unlike Volume or Close, which are
# single-bar quantities, True Range needs 2 consecutive bars for 1 output.
# That is exactly the same cost shape as a rolling(2) window (1 bar of
# run-up), so it composes into the same chain formula as a leading stage.
# Confirmed empirically against real pandas rolling/diff output: omitting
# this stage understated the true warm-up boundary by exactly 1 bar.
TRUE_RANGE_WARMUP = 2
ATR_EXPANSION_FULL_WARMUP = _rolling_warmup(
    TRUE_RANGE_WARMUP, ATR_WINDOW, ATR_BASELINE_WINDOW, ZSCORE_BASELINE_WINDOW
)

# Momentum's raw stage is NOT a rolling(N) window -- it's a pct_change(N) /
# lag comparison (today's close vs. the close N sessions back), which needs
# N+1 observations for its first valid value (indices 0..N inclusive), not N.
# Using _rolling_warmup here would silently understate this chain by one bar.
MOMENTUM_RAW_WARMUP = MOMENTUM_WINDOW + 1
MOMENTUM_FULL_WARMUP = MOMENTUM_RAW_WARMUP + (ZSCORE_BASELINE_WINDOW - 1)

# Slack for the odd NaN session (holidays, thin TASE names) that eats into
# the theoretical bar count even when the calendar had enough sessions.
# Applied once, to the binding (longest) chain -- not per indicator, since
# it is not a per-indicator correction, it is margin against real-world gaps.
SLACK_BARS = 5

# The binding constraint is whichever indicator's full chain is longest --
# currently ATR Expansion, since it is the only one with two nested raw
# rolling stages before the z-score stage even starts. Getting this wrong in
# either direction is a real correctness bug, not just a startup nuisance:
# too low and a ticker's z-score gets computed over a too-small sample, which
# means the tickers with the LEAST history systematically produce the most
# extreme (least meaningful) scores -- exactly backwards from what a scanner
# should reward.
MIN_BARS_REQUIRED = (
    max(
        RELVOL_FULL_WARMUP,
        BOLLINGER_FULL_WARMUP,
        ATR_EXPANSION_FULL_WARMUP,
        MOMENTUM_FULL_WARMUP,
    )
    + SLACK_BARS
)  # 127 at current window values

# How much history to pull per ticker for a scan. Comfortably above
# MIN_BARS_REQUIRED; the backtest's own lookback is a separate, explicit
# argument (step 7), not this constant.
DEFAULT_FETCH_PERIOD = "2y"

# ---------------------------------------------------------------------------
# Composite weights
# ---------------------------------------------------------------------------
# Keys match each indicator's column/field name throughout the package, so
# scoring.py can iterate `WEIGHTS.items()` without a second mapping to keep
# in sync.
WEIGHTS: dict[str, float] = {
    "rel_volume": 0.35,
    "bollinger": 0.25,
    "atr_expansion": 0.20,
    "momentum": 0.20,
}

# Caught-at-import-time guard: a typo'd weight (e.g. two entries that sum to
# 0.9) would silently under-weight every score instead of erroring. Cheap
# enough to check unconditionally.
assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9, f"WEIGHTS must sum to 1.0, got {sum(WEIGHTS.values())}"

# OPEN ITEM (measured, deliberately not acted on): p99 tail skew
# ---------------------------------------------------------------------------
# `scanner/tools/measure_component_scales.py` measured every component's real
# distribution across all 57 universe tickers over 2y (25,779 observations).
# Result: the four z-scored components are far closer in scale than expected,
# and the effective-vs-nominal weight distortion is at most 1.2x, NOT the ~6:1
# that a single synthetic breakout event implied.
#
#   component       |p90|   |p99|   effective/nominal @p90   @p99
#   rel_volume      1.316   3.804          0.79x            1.18x
#   bollinger       1.755   2.765          1.06x            0.86x
#   atr_expansion   1.987   3.090          1.20x            0.96x
#   momentum        1.822   2.902          1.10x            0.90x
#
# Counter-intuitively, rel_volume has the SMALLEST typical magnitude at p90,
# not the largest -- volume's unboundedness shows up as tail SKEW, not as a
# uniformly inflated scale (rel_volume's p90->p99 ratio is 2.9x, versus ~1.6x
# for the other three).
#
# That skew is the open item: on the most extreme days -- exactly when this
# scanner is supposed to earn its keep -- rel_volume does carry more influence
# than its nominal 0.35 implies (1.18x at p99). No rescaling is applied, by
# explicit decision: the distortion is smaller than the precision at which
# these weights were chosen in the first place, and every available fix costs
# something real (clipping destroys the 7-sigma events the scanner exists to
# find; cross-sectional ranking changes the semantics to "unusual vs today's
# universe" and always crowns a winner on quiet days; dividing by a fitted
# |p90| constant adds another point-in-time/lookahead surface). Most
# importantly: whether the composite predicts anything at all is unmeasured
# until step 7, and calibrating weights before establishing there is an edge
# would be optimising a system that may have none.
#
# Revisit only if step 7 shows the composite has predictive value AND that
# value is concentrated in the p99 tail. Re-run the measurement script
# (ideally against a larger universe) before changing anything here.
#
# Also measured: US and TASE tail near-identically (p99 within 0.1-0.4 across
# all four components), so no market-specific normalisation is indicated.

# ---------------------------------------------------------------------------
# Price adjustment
# ---------------------------------------------------------------------------
# auto_adjust=True: yfinance returns total-return-adjusted OHLC (splits AND
# dividends folded into price). The same adjusted series feeds every
# indicator AND any forward-return calculation used in the backtest, which is
# what rule 4 (splits/dividends handled consistently) actually requires --
# using adjusted prices for indicators but raw Close for returns (or vice
# versa) is the inconsistency that rule exists to rule out. This mirrors the
# same choice already made in the parent dashboard's data_sources.py, for the
# same reason: with auto_adjust=False, yfinance back-adjusts splits but NOT
# dividends, which understates total return for dividend payers.
AUTO_ADJUST = True

# ---------------------------------------------------------------------------
# Execution / lookahead
# ---------------------------------------------------------------------------
# See the point-in-time convention in the module docstring. A signal as of
# session T is executable no earlier than T + ENTRY_LAG_SESSIONS' Open.
ENTRY_LAG_SESSIONS = 1
ENTRY_PRICE_FIELD = "Open"

# ---------------------------------------------------------------------------
# Data-quality guards (indicators.py)
# ---------------------------------------------------------------------------
# A single-session close-to-close ratio beyond this, in either direction, is
# treated as a data artifact rather than genuine price action -- the
# signature of a scale/unit discontinuity (confirmed real: TASE prices come
# back in agorot, not ILS -- a 100x factor) rather than a trading halt or
# crash, neither of which plausibly moves a properly split/dividend-adjusted
# price 10x in one session. Generous enough that no real market move should
# ever trip it; tight enough to reliably catch a 100x-style discontinuity.
# Only applies to the three Close-based indicators (Bollinger, ATR Expansion,
# Momentum) -- Relative Volume never touches price and cannot be affected by
# a price-unit discontinuity.
MAX_PLAUSIBLE_BAR_RATIO = 10.0

# How many calendar days a rolling window's row count is allowed to span
# before a run of missing trading days (data outage, undetected halt) is
# treated as a data-quality problem rather than an ordinary weekend/holiday
# gap.
#
# 1.8, not a rounder-looking 2.5 -- measured empirically, not guessed, because
# the first value chosen (2.5) turned out to be too loose to catch the exact
# scenario it exists for: a 40-trading-day deletion INSIDE a 64-row ATR
# window (only partially overlapping the window, since the window also
# contains clean rows either side of the gap) produces a ratio of ~2.27, not
# some obviously-huge number -- comfortably UNDER a 2.5 threshold, so the
# fault would have passed through silently. A clean window (pure weekends,
# via pandas bdate_range) measures ~1.39; a small 2-row holiday-style gap
# measures ~1.36 (deleting a couple of middle rows barely moves the ratio,
# since it changes the row count but not the window's start/end dates). 1.8
# sits with real margin above genuine holiday variation (even a dense real
# holiday cluster on top of weekends should stay under ~1.6) and real margin
# below a genuine multi-week gap (~2.27+).
MAX_CALENDAR_DAYS_PER_ROW = 1.8

# ---------------------------------------------------------------------------
# Liquidity floor
# ---------------------------------------------------------------------------
# Minimum average daily turnover (Close * Volume) for a ticker to be scored at
# all. Rule 2's whole point: Relative Volume on a thin name spikes on a single
# print, and such a name must never reach the top of a scan.
#
# CURRENCY UNITS ARE NOT INTERCHANGEABLE -- this is the whole reason there are
# two constants rather than one. Verified live across six TASE tickers: every
# one reports currency == "ILA" with regularMarketPrice exactly 100x
# marketCap/sharesOutstanding, i.e. yfinance quotes TASE in AGOROT, not
# shekels (1 ILS = 100 agorot). US tickers report "USD" at 1.0x. A single
# global threshold would therefore be wrong by exactly 100x for one market.
# The unit is in each constant's NAME so the two can never be silently
# compared against the wrong series.
MIN_AVG_TURNOVER_USD = 2_000_000  # USD per day (US market)

# 200,000,000 agorot = 2,000,000 ILS per day. Chosen as a STANDALONE liquidity
# standard -- "can a position be entered and exited without moving the price?"
# -- deliberately NOT derived from measure_turnover.py's observed distribution.
# Fitting the floor to the current 57-ticker universe would calibrate it to a
# hand-picked set of mega-caps and TA-35 constituents, which says nothing about
# the genuinely thin names the floor exists to catch. The measurement informed
# the decision that a floor is needed and that it must be per-currency; it did
# not set the number.
MIN_AVG_TURNOVER_AGOROT = 200_000_000  # agorot per day (TASE) == 2,000,000 ILS/day

# Sessions averaged for the turnover figure. Same trailing-window,
# point-in-time discipline as every indicator: see indicators.average_turnover.
LIQUIDITY_LOOKBACK_DAYS = 20


def min_avg_turnover_for(market: str) -> float:
    """The turnover floor for `market`, in that market's own native unit.

    Returns the floor denominated in the SAME unit as the turnover figure it
    will be compared against (USD for US, agorot for TASE) -- callers must
    never convert, because the price series itself is never converted.
    """
    return float(MIN_AVG_TURNOVER_AGOROT if market == "IL" else MIN_AVG_TURNOVER_USD)


# ---------------------------------------------------------------------------
# Networking (mirrors data_sources.py's retry constants in the parent
# dashboard, for the same shape of problem: yfinance is an unofficial,
# unrated endpoint that benefits from jittered backoff rather than a hammer).
# ---------------------------------------------------------------------------
MAX_FETCH_WORKERS = 6
MAX_ATTEMPTS = 3
BASE_BACKOFF_SECONDS = 0.6
BACKOFF_JITTER_SECONDS = 0.4
REQUEST_TIMEOUT_SECONDS = 15

# ---------------------------------------------------------------------------
# Watch mode
# ---------------------------------------------------------------------------
# Decision (confirmed): completed bars only, no intraday approximation -- an
# intraday Relative Volume reading is meaningless without a time-of-day
# volume profile, which is out of scope. Under that constraint, a fixed
# wall-clock poll that just re-runs an identical scan every WATCH_POLL_SECONDS
# is wasted work: nothing changes until a session's bar actually completes.
#
# So watch mode still polls on this interval, but each poll first does a
# cheap check -- has the latest COMPLETED bar for a market advanced past the
# last one already processed for that market? -- and only performs a real
# scan+score+store pass when it has. This is deliberately per-market rather
# than global: US and TASE close at different times on different calendars,
# and a poll that fires because NYSE just closed must not also force a
# redundant re-score of TASE names whose latest bar has not moved. Exact
# mechanics (what "last processed" is compared against -- an in-memory
# value vs. reading storage.py's own history so watch mode is resumable
# across restarts) are decided at step 6, once storage.py exists to lean on.
WATCH_POLL_SECONDS = 300

# How many recently missed trading days a scan fills in passing.
# Mirrors `config.SCANNER_GAP_FILL_MAX_DAYS` on the dashboard side; kept
# separate because `scanner/` must not import the dashboard. A larger gap is
# reported and left to the explicit `backfill` command.
GAP_FILL_MAX_DAYS = 10

# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
# The scanner's own data directory -- separate from the dashboard's top-level
# data/, which holds unrelated runtime state (watchlist.json, faults.jsonl).
# Mixing scan history in there would make two independently-growing, gitignored
# datasets harder to reason about separately.
#
# REDIRECTABLE BY ENVIRONMENT, for one reason: `tools/check_rtl_visual.py` has
# to launch the real app to photograph it, and the real app auto-runs a scan,
# which appended to the real history every time the gate ran. A check that
# changes its own subject is not a check -- and it made the scan_history hash
# invariant unsatisfiable. The gate now points this at a temporary copy.
#
# Unset -- the normal case, including every real run of the app and the whole
# test suite -- leaves the path exactly as it was. Read once at import, so a
# child process is configured by its environment and nothing in-process can
# move the directory out from under an open file.
STORAGE_DIR_ENV = "INVESTMENT_MONITOR_SCANNER_DATA"
_storage_override = os.environ.get(STORAGE_DIR_ENV)
STORAGE_DIR = (
    pathlib.Path(_storage_override).resolve()
    if _storage_override
    else pathlib.Path(__file__).resolve().parent / "data"
)
