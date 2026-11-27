"""Indicator functions: dataframe + as-of cutoff in, a raw-value time series out.

Point-in-time contract
-----------------------
Every function takes `(df, as_of)` and internally restricts itself to
`df.index <= as_of` before computing anything (`_trim`). This is the single
place lookahead prevention lives -- a property of the function itself, not an
invariant a caller has to remember to uphold on every call, and it is what
lets scan mode (as_of = latest bar) and backtest mode (as_of = each historical
replay date) call the exact same code.

Why a Series, not a bare float
-------------------------------
The original module contract was "dataframe in, number out". This returns a
`pd.Series` instead, and that is a deliberate deviation worth stating plainly
rather than sliding past: scoring.py's z-score step needs a *series* of each
raw indicator's past values (config.ZSCORE_BASELINE_WINDOW days) to compute
the mean/std it z-scores today's value against. Building that by calling a
single-value version of these functions 60 times per ticker per indicator --
and hundreds of times per backtest replay date -- would both waste work and,
worse, mean the rolling/discontinuity/gap logic below exists once per call
site instead of once here. The value AT `as_of` is `series.iloc[-1]`; that is
"the number" in the spec's original sense. The rest of the series is what
makes z-scoring and backtesting correct and efficient rather than redundant.

Fault contract
--------------
Every function returns a `pd.Series` aligned to the as-of-trimmed input's
index. Ordinary rolling warm-up (the first N-1 bars of any window are
legitimately NaN) produces NaN silently -- that is expected on every call and
logging it would be pure noise. Anything else that prevents a value from
being computed -- a missing column, too few total rows, a data gap, a
suspected unit discontinuity, a non-finite ratio from a degenerate
denominator -- produces NaN for the affected bars AND a log line naming the
specific reason. Never an unhandled exception, never a silently-computed
`inf` masquerading as an extreme reading, never NaN with no diagnostic trail.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from .config import (
    ATR_BASELINE_WINDOW,
    ATR_WINDOW,
    BOLLINGER_STD,
    BOLLINGER_WINDOW,
    LIQUIDITY_LOOKBACK_DAYS,
    MAX_CALENDAR_DAYS_PER_ROW,
    MAX_PLAUSIBLE_BAR_RATIO,
    MOMENTUM_WINDOW,
    RELVOL_WINDOW,
)

logger = logging.getLogger(__name__)


def _trim(df: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame:
    """Bars with index <= as_of. The one place every function enforces the cutoff."""
    return df.loc[df.index <= as_of]


def _nan_series(window: pd.DataFrame) -> pd.Series:
    """All-NaN, aligned to window's index -- the uniform shape of every failure return."""
    return pd.Series(np.nan, index=window.index, dtype=float)


def _require_columns(df: pd.DataFrame, columns: tuple[str, ...], indicator: str) -> bool:
    missing = [c for c in columns if c not in df.columns]
    if missing:
        logger.warning("%s: missing column(s) %s", indicator, missing)
        return False
    return True


def _has_excessive_gap(window: pd.DataFrame, indicator: str) -> bool:
    """True if the window's calendar span implies a run of missing trading days.

    A plain `.rolling(N)` counts ROWS, not calendar days -- deleting 30
    consecutive trading days from the middle of a frame does not reduce the
    row count enough to trip a warm-up check, and pandas would happily
    compute a rolling average over the stretched-out, non-contiguous result
    without complaint. This is the check that catches that specifically.
    """
    if len(window) < 2:
        return False
    span_days = (window.index[-1] - window.index[0]).days
    if span_days > len(window) * MAX_CALENDAR_DAYS_PER_ROW:
        logger.warning(
            "%s: window spans %d calendar day(s) over %d row(s) (>%.1f/row) -- "
            "likely missing trading days, not ordinary weekends/holidays",
            indicator,
            span_days,
            len(window),
            MAX_CALENDAR_DAYS_PER_ROW,
        )
        return True
    return False


def _check_input_nans(window: pd.DataFrame, columns: tuple[str, ...], indicator: str) -> None:
    """Log when the RELEVANT trailing window contains NaN in an input column.

    Purely diagnostic -- pandas' own rolling/pct_change machinery already
    propagates a NaN input to a NaN output correctly on its own, with no help
    needed here. What is missing without this check is the log line: a NaN
    injected mid-window produces a correctly-NaN result but, left to pandas
    alone, zero explanation of why. Caught by fault injection -- the values
    came out right, the diagnostic trail did not exist at all.
    """
    for column in columns:
        n_nan = int(window[column].isna().sum())
        if n_nan:
            logger.warning(
                "%s: %d NaN value(s) in %s within the required window -- "
                "propagates to NaN in the output for any bar whose window includes them",
                indicator,
                n_nan,
                column,
            )


def _discontinuity_mask(close: pd.Series, lookback: int, indicator: str) -> pd.Series:
    """True for any bar whose trailing `lookback`-bar window contains a
    single-session close-to-close ratio beyond MAX_PLAUSIBLE_BAR_RATIO in
    either direction -- the signature of a scale/unit discontinuity (e.g.
    agorot vs ILS), not genuine price action. Scoped to `lookback` (the
    caller's own required window) so only bars whose actual inputs are
    contaminated get flagged, not the whole series.
    """
    ratio = close / close.shift(1)
    is_bad_bar = (ratio > MAX_PLAUSIBLE_BAR_RATIO) | (ratio < 1 / MAX_PLAUSIBLE_BAR_RATIO)
    tainted = is_bad_bar.astype(float).rolling(lookback, min_periods=1).max().astype(bool)
    n_bad_bars = int(is_bad_bar.sum())
    if n_bad_bars:
        logger.warning(
            "%s: %d single-session move(s) beyond %.0fx -- suspected scale "
            "discontinuity, %d value(s) NaN'd as a result",
            indicator,
            n_bad_bars,
            MAX_PLAUSIBLE_BAR_RATIO,
            int(tainted.sum()),
        )
    return tainted


def _guard_nonfinite(raw: pd.Series, indicator: str, reason: str) -> pd.Series:
    """Replace inf/-inf (from a zero or near-zero denominator) with NaN, logged.

    A degenerate denominator producing inf must never reach a caller as if it
    were a genuinely extreme reading -- an inf flowing into a z-score or a
    composite would dominate it silently.
    """
    bad = np.isinf(raw)
    if bad.any():
        logger.warning("%s: %d non-finite value(s) from %s -- set to NaN", indicator, int(bad.sum()), reason)
    return raw.where(~bad)


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------


def relative_volume(df: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series:
    """Volume vs. its own RELVOL_WINDOW-day trailing average.

    Not discontinuity-checked: this indicator never touches price, so a
    price-unit discontinuity (agorot vs ILS) cannot affect it.
    """
    window = _trim(df, as_of)
    if not _require_columns(window, ("Volume",), "relative_volume"):
        return _nan_series(window)
    if len(window) < RELVOL_WINDOW:
        logger.info("relative_volume: %d row(s) available, need >= %d", len(window), RELVOL_WINDOW)
        return _nan_series(window)
    if _has_excessive_gap(window.tail(RELVOL_WINDOW), "relative_volume"):
        return _nan_series(window)
    _check_input_nans(window.tail(RELVOL_WINDOW), ("Volume",), "relative_volume")

    volume = window["Volume"]
    baseline = volume.rolling(RELVOL_WINDOW).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = volume / baseline
    return _guard_nonfinite(raw, "relative_volume", "a zero/degenerate volume baseline")


def bollinger_percent_b(df: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series:
    """Where Close sits within its BOLLINGER_WINDOW-day bands: 0=lower band, 1=upper band."""
    window = _trim(df, as_of)
    if not _require_columns(window, ("Close",), "bollinger_percent_b"):
        return _nan_series(window)
    if len(window) < BOLLINGER_WINDOW:
        logger.info("bollinger_percent_b: %d row(s) available, need >= %d", len(window), BOLLINGER_WINDOW)
        return _nan_series(window)
    if _has_excessive_gap(window.tail(BOLLINGER_WINDOW), "bollinger_percent_b"):
        return _nan_series(window)
    _check_input_nans(window.tail(BOLLINGER_WINDOW), ("Close",), "bollinger_percent_b")

    close = window["Close"]
    tainted = _discontinuity_mask(close, BOLLINGER_WINDOW, "bollinger_percent_b")

    sma = close.rolling(BOLLINGER_WINDOW).mean()
    std = close.rolling(BOLLINGER_WINDOW).std()
    upper = sma + BOLLINGER_STD * std
    lower = sma - BOLLINGER_STD * std
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = (close - lower) / (upper - lower)
    raw = _guard_nonfinite(raw, "bollinger_percent_b", "a flat (zero-width) band")
    return raw.where(~tainted)


def atr_expansion(df: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series:
    """Current ATR(ATR_WINDOW) vs. its own ATR_BASELINE_WINDOW-day baseline.

    ATR itself is an absolute price-range measure, denominated in whatever
    unit Close is quoted in -- it is NOT unit-free. Only this ratio (current
    ATR over its own trailing baseline, both in the same unit) is, and only
    as long as that unit is consistent across the whole window feeding it.
    This is the indicator with the longest raw chain (True Range needs the
    previous bar's close, then ATR_WINDOW, then ATR_BASELINE_WINDOW), so it
    is also the one where a discontinuity buried in the baseline produces a
    plausible-looking-but-wrong ratio rather than an obviously insane one --
    averaging a single huge outlier into 50 samples smooths it into
    something that still looks like a real number.
    """
    window = _trim(df, as_of)
    if not _require_columns(window, ("High", "Low", "Close"), "atr_expansion"):
        return _nan_series(window)

    raw_chain = ATR_WINDOW + ATR_BASELINE_WINDOW  # True Range's own +1 is covered by .shift's NaN
    if len(window) < raw_chain:
        logger.info("atr_expansion: %d row(s) available, need >= %d", len(window), raw_chain)
        return _nan_series(window)
    if _has_excessive_gap(window.tail(raw_chain), "atr_expansion"):
        return _nan_series(window)
    _check_input_nans(window.tail(raw_chain), ("High", "Low", "Close"), "atr_expansion")

    close = window["Close"]
    tainted = _discontinuity_mask(close, raw_chain, "atr_expansion")

    prev_close = close.shift(1)
    # skipna=False is load-bearing, not a style choice: DataFrame.max(axis=1)
    # defaults to skipna=True, and High-Low never touches Close at all -- so
    # if Close (hence prevClose) is NaN, the DEFAULT behaviour silently falls
    # back to plain High-Low as if that were the whole story, instead of
    # propagating the NaN. That is exactly backwards: True Range's entire
    # purpose is capturing a gap beyond the day's own High-Low range, and a
    # day where prevClose is unavailable is precisely a day that fallback
    # cannot be trusted to have gotten right. Confirmed by fault injection:
    # without skipna=False, an injected NaN in Close silently produced a
    # normal-looking (understated) ATR-expansion value instead of NaN.
    true_range = pd.concat(
        [
            window["High"] - window["Low"],
            (window["High"] - prev_close).abs(),
            (window["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1, skipna=False)

    atr = true_range.rolling(ATR_WINDOW).mean()
    baseline = atr.rolling(ATR_BASELINE_WINDOW).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = atr / baseline
    raw = _guard_nonfinite(raw, "atr_expansion", "a zero ATR baseline (a frozen/flat price series)")
    return raw.where(~tainted)


def momentum(df: pd.DataFrame, as_of: pd.Timestamp) -> pd.Series:
    """MOMENTUM_WINDOW-day rate of change: (Close_t / Close_{t-N}) - 1."""
    window = _trim(df, as_of)
    if not _require_columns(window, ("Close",), "momentum"):
        return _nan_series(window)

    raw_chain = MOMENTUM_WINDOW + 1  # pct_change(N) needs N+1 bars, not N -- see config.py
    if len(window) < raw_chain:
        logger.info("momentum: %d row(s) available, need >= %d", len(window), raw_chain)
        return _nan_series(window)
    if _has_excessive_gap(window.tail(raw_chain), "momentum"):
        return _nan_series(window)
    _check_input_nans(window.tail(raw_chain), ("Close",), "momentum")

    close = window["Close"]
    tainted = _discontinuity_mask(close, raw_chain, "momentum")

    non_positive = close <= 0
    if non_positive.any():
        logger.warning(
            "momentum: %d non-positive Close value(s) -- invalid price data", int(non_positive.sum())
        )

    # The explicit ratio, NOT `close.pct_change(MOMENTUM_WINDOW)`.
    #
    # pandas 2's `pct_change` defaults to `fill_method="pad"`: it
    # forward-fills a missing Close before differencing, so a NaN endpoint
    # silently becomes the previous bar's price and this function returns a
    # NUMBER where it should return NaN. pandas 3 removed that default, so the
    # same call means two different things depending on which major version is
    # installed -- and the CI matrix installs both (3.10 resolves pandas 2.x,
    # 3.12 resolves 3.x), which is how this surfaced.
    #
    # `close / close.shift(N) - 1` has no fill behaviour to depend on. It is
    # also literally what the docstring above says, which `pct_change` only
    # happened to match while its default was benign. Missing data must not
    # become a number: CONTRIBUTING.md gotchas 4 and 5, and
    # `test_momentum_only_cares_about_its_two_endpoint_bars` is the test.
    with np.errstate(divide="ignore", invalid="ignore"):
        raw = close / close.shift(MOMENTUM_WINDOW) - 1
    raw = _guard_nonfinite(raw, "momentum", "a zero or negative historical Close")
    return raw.where(~tainted)


# ---------------------------------------------------------------------------
# Liquidity
# ---------------------------------------------------------------------------


def average_turnover(
    df: pd.DataFrame,
    as_of: pd.Timestamp,
    window: int = LIQUIDITY_LOOKBACK_DAYS,
) -> float:
    """Mean daily turnover (Close * Volume) over the trailing `window` sessions.

    Returned in the price series' OWN native currency unit -- USD for US
    tickers, agorot for TASE (yfinance quotes TASE in agorot; see config.py).
    No conversion is applied here, deliberately: the caller compares against
    `config.min_avg_turnover_for(market)`, which is denominated in the same
    native unit, so no cross-currency comparison ever happens.

    Point-in-time by the same rule as every indicator above: the frame is
    trimmed via `_trim` before the trailing window is taken, so this can no
    more see a future bar than an indicator can. That matters because the
    backtest applies the same floor at each replayed date -- a floor computed
    from future volume would let a name that only became liquid later pass a
    historical scan.

    Returns NaN (never 0.0) when it cannot be computed. Zero would read as
    "no turnover", i.e. maximally illiquid, and would silently exclude a
    ticker whose liquidity is simply unknown -- a different claim entirely.
    """
    window_frame = _trim(df, as_of)

    missing = [c for c in ("Close", "Volume") if c not in window_frame.columns]
    if missing:
        logger.warning("average_turnover: missing column(s) %s", missing)
        return float("nan")

    if len(window_frame) < window:
        logger.info("average_turnover: %d row(s) available, need >= %d", len(window_frame), window)
        return float("nan")

    recent = window_frame.tail(window)
    turnover = recent["Close"] * recent["Volume"]

    n_nan = int(turnover.isna().sum())
    if n_nan:
        logger.warning(
            "average_turnover: %d/%d session(s) in the window have no Close/Volume",
            n_nan,
            window,
        )
        return float("nan")

    return float(turnover.mean())
