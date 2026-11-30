# Copied from the PC project investment_monitor/deep_dive_analytics.py
# (sha256 21d29ac87b2a...), unchanged except: the two imports of the app's own
# fetch helpers removed, and _scan_one/scan_universe (which fetch) cut off.
# Every signal, weight and threshold below is the original code.
"""Deep-Dive Analytics: a real, data-driven port of the StockPilot signal engine.

`stockpilot_dashboard.html` (a standalone prototype elsewhere in this
project) sketches an 11-indicator weighted scoring system for buy/sell
timing, plus ATR-based risk levels. Its own "live data" path calls a local
proxy server (`stockpilot_proxy.py`) that was never built -- without it,
every score/price/level in that file is a deterministic per-symbol
pseudo-random placeholder, not real technical analysis.

This module keeps the same methodology (the same 11 signals, the same
weights, the same ATR risk/reward formulas) but computes every one of them
for real from actual OHLCV data, so the "Deep-Dive Analytics" tab reflects
genuine market conditions.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from ta.momentum import RSIIndicator
from ta.trend import MACD, ADXIndicator, EMAIndicator
from ta.volatility import AverageTrueRange
from ta.volume import OnBalanceVolumeIndicator


MIN_HISTORY_ROWS = 60

# Where price has to sit inside its trailing 20-session range for the
# support/resistance signal to pass, as a fraction from low (0.0) to high (1.0).
#
# UNVALIDATED, and deliberately *below* the midpoint: 0.4 passes a stock that is
# slightly closer to support than to resistance. Inherited from
# stockpilot_dashboard.html along with the rest of this engine's parameters,
# where it carried no justification either.
#
# It is not obviously wrong -- "not sitting on its lows" is a defensible thing to
# test, and it is what the labels now say. But no measurement supports 0.4 over
# 0.5 or 0.35, and there is nothing in this repo that could produce one yet:
# `forecast_monitor` scores price forecasts, not individual signals, and the
# advisory backtest does not replay this engine at all. Re-examine once a
# measurement layer exists that can attribute outcomes per signal. Until then,
# changing it would be substituting one unjustified number for another.
SR_POSITION_THRESHOLD = 0.4

# ATR period, and the baseline the volatility signal z-scores against.
ATR_WINDOW = 14
ATR_BASELINE_BARS = 60

# How many leading ATR values are not measurements.
#
# `ta.volatility.AverageTrueRange` allocates its output with
# `np.zeros(len(close))` and writes the first real value at index
# `window - 1`, so everything before that is an exact 0.0 rather than NaN.
# Derived from ATR_WINDOW rather than written as 13, so changing the period
# cannot leave this behind.
#
# The distinction matters because 0.0 is a legal ATR value: pandas' skipna
# cannot tell these apart from a genuinely motionless session, so any
# statistic taken over them is silently wrong rather than NaN. See
# `_atr_baseline`.
ATR_WARMUP_BARS = ATR_WINDOW - 1

# Weight of each signal in the composite 0-100 score -- mirrors the
# `INDICATORS` weights in stockpilot_dashboard.html exactly (they sum to 100).
SIGNAL_WEIGHTS: dict[str, int] = {
    "macd": 10,
    "rsi": 8,
    "adx": 8,
    "ema": 12,
    "atr": 6,
    "volume": 10,
    "vwap": 8,
    "obv": 8,
    "supertrend": 10,
    "breakout": 12,
    "support_resistance": 8,
}

SIGNAL_LABELS: dict[str, str] = {
    "macd": "MACD histogram rising",
    "rsi": "RSI above 50 and rising",
    "adx": "ADX shows a strong trend (25+)",
    "ema": "Price above EMA20 & EMA50",
    "atr": "ATR (volatility) in a normal range",
    "volume": "Volume above its 20-day average",
    "vwap": "Price above rolling VWAP",
    "obv": "On-Balance Volume rising",
    "supertrend": "SuperTrend in buy mode",
    "breakout": "Price breaking above prior resistance",
    "support_resistance": "Holding clear of its recent range lows",
}

# The 11 signals grouped by what they measure, for a ranked table that cannot
# carry 11 columns.
#
# A score of 62 built from trend is a different thing from a 62 built from
# volume and structure, and the bare number hides that. Five family sub-scores
# restore the traceability the scanner's CLI table gets from printing every
# component's z-score next to the composite.
#
# The partition is exact -- every signal appears once and the weights sum to
# 100 -- so a family column can be read as "earned / available" and the five
# add up to the score. Asserted below rather than trusted.
SIGNAL_FAMILIES: dict[str, tuple[str, ...]] = {
    "trend": ("macd", "ema", "supertrend", "adx"),
    "structure": ("breakout", "support_resistance"),
    "volume": ("volume", "vwap"),
    "momentum": ("rsi", "obv"),
    "volatility": ("atr",),
}

_FAMILY_MEMBERS = [signal for members in SIGNAL_FAMILIES.values() for signal in members]
assert sorted(_FAMILY_MEMBERS) == sorted(SIGNAL_WEIGHTS), (
    f"SIGNAL_FAMILIES must partition SIGNAL_WEIGHTS exactly; "
    f"families cover {sorted(_FAMILY_MEMBERS)}, weights are {sorted(SIGNAL_WEIGHTS)}"
)
assert len(_FAMILY_MEMBERS) == len(set(_FAMILY_MEMBERS)), "a signal appears in two families"


def family_weight(family: str) -> int:
    """Total weight available to one family. Sums to 100 across all five."""
    return sum(SIGNAL_WEIGHTS[signal] for signal in SIGNAL_FAMILIES[family])


def family_scores(passed_by_key: dict[str, bool]) -> dict[str, int]:
    """Weight each family actually earned, from a signal -> passed mapping."""
    return {
        family: sum(SIGNAL_WEIGHTS[signal] for signal in members if passed_by_key.get(signal))
        for family, members in SIGNAL_FAMILIES.items()
    }


RECOMMENDATION_BANDS = [(80, "Strong Buy"), (65, "Buy"), (50, "Hold")]
RECOMMENDATION_FALLBACK = "Avoid"

# Every verdict `_recommendation` can return, derived from the bands rather
# than restated. Note this vocabulary is NOT the same as the advisory
# engine's: it has "Avoid" where that one has "Reduce / Take Profit" and
# "Sell". `cross_check.py` reconciles the two and depends on both being
# enumerable rather than guessed at.
RECOMMENDATION_VALUES: tuple[str, ...] = (
    *(label for _, label in RECOMMENDATION_BANDS),
    RECOMMENDATION_FALLBACK,
)


@dataclass
class SignalResult:
    key: str
    label: str
    passed: bool
    weight: int


@dataclass
class DeepDiveResult:
    score: float  # 0-100
    recommendation: str
    signals: list[SignalResult] = field(default_factory=list)
    entry_low: float = 0.0
    entry_high: float = 0.0
    stop_loss: float = 0.0
    target1: float = 0.0
    target2: float = 0.0
    risk_reward: float | None = None
    atr: float = 0.0


def _supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> pd.Series:
    """Standard SuperTrend indicator. Returns a bool Series: True = buy-mode."""
    high, low, close = df["High"], df["Low"], df["Close"]
    atr = AverageTrueRange(high, low, close, window=period).average_true_range()
    hl2 = (high + low) / 2
    upper = (hl2 + multiplier * atr).to_numpy().copy()
    lower = (hl2 - multiplier * atr).to_numpy().copy()
    close_vals = close.to_numpy()

    in_uptrend = np.ones(len(df), dtype=bool)
    for i in range(1, len(df)):
        if close_vals[i] > upper[i - 1]:
            in_uptrend[i] = True
        elif close_vals[i] < lower[i - 1]:
            in_uptrend[i] = False
        else:
            in_uptrend[i] = in_uptrend[i - 1]
            if in_uptrend[i] and lower[i] < lower[i - 1]:
                lower[i] = lower[i - 1]
            if not in_uptrend[i] and upper[i] > upper[i - 1]:
                upper[i] = upper[i - 1]
    return pd.Series(in_uptrend, index=df.index)


def _atr_baseline(atr_series: pd.Series) -> pd.Series:
    """The window the ATR z-score is measured against, warm-up excluded.

    The slice is the whole point. `atr_series.tail(ATR_BASELINE_BARS)` on its
    own reaches back into `ta`'s zero-filled warm-up whenever the frame is
    shorter than `ATR_WARMUP_BARS + ATR_BASELINE_BARS` (~74 bars), and those
    zeros are indistinguishable from real readings to `.mean()`/`.std()`.

    Measured on a constant-volatility 60-bar series, where true ATR is 2.0 with
    zero dispersion: the contaminated baseline reported mean 1.5667 and std
    0.8309. Since the signal tests `abs(z) <= 1.5`, an inflated std made it
    markedly more permissive -- it awarded its 6 points in conditions a longer
    frame would have denied. `analyze` accepts any frame with
    MIN_HISTORY_ROWS (60) clean rows, so a thinly-traded or recently-listed
    ticker landing in the 60-73 row range hit this.

    Slicing here rather than NaN-ing the warm-up at the source on purpose:
    `_supertrend` *depends* on those zeros (they collapse its bands onto hl2
    during warm-up), and rewriting the shared series would change its output
    as a side effect. Correcting the statistic where the statistic is taken
    keeps the blast radius to this one signal.
    """
    return atr_series.iloc[ATR_WARMUP_BARS:].tail(ATR_BASELINE_BARS)


def _rolling_vwap(df: pd.DataFrame, window: int = 14) -> pd.Series:
    typical_price = (df["High"] + df["Low"] + df["Close"]) / 3
    price_volume = typical_price * df["Volume"]
    return price_volume.rolling(window).sum() / df["Volume"].rolling(window).sum()


def compute_signals(df: pd.DataFrame) -> list[SignalResult]:
    """Evaluate all 11 signals on the most recent bar of `df`."""
    close, high, low, volume = df["Close"], df["High"], df["Low"], df["Volume"]

    macd_hist = MACD(close).macd_diff()
    macd_pass = bool(macd_hist.iloc[-1] > 0 and macd_hist.iloc[-1] > macd_hist.iloc[-2])

    rsi = RSIIndicator(close, window=14).rsi()
    rsi_pass = bool(rsi.iloc[-1] > 50 and rsi.iloc[-1] >= rsi.iloc[-2])

    adx = ADXIndicator(high, low, close, window=14).adx()
    adx_pass = bool(adx.iloc[-1] >= 25)

    ema20 = EMAIndicator(close, window=20).ema_indicator()
    ema50 = EMAIndicator(close, window=50).ema_indicator()
    ema_pass = bool(close.iloc[-1] > ema20.iloc[-1] and close.iloc[-1] > ema50.iloc[-1])

    atr_series = AverageTrueRange(high, low, close, window=ATR_WINDOW).average_true_range()
    atr_baseline = _atr_baseline(atr_series)
    atr_mean, atr_std = atr_baseline.mean(), atr_baseline.std()
    atr_z = (atr_series.iloc[-1] - atr_mean) / atr_std if atr_std else 0.0
    atr_pass = bool(abs(atr_z) <= 1.5) if pd.notna(atr_z) else True

    vol_avg = volume.rolling(20).mean()
    volume_pass = bool(volume.iloc[-1] > vol_avg.iloc[-1]) if pd.notna(vol_avg.iloc[-1]) else False

    vwap = _rolling_vwap(df)
    vwap_pass = bool(close.iloc[-1] > vwap.iloc[-1]) if pd.notna(vwap.iloc[-1]) else False

    obv = OnBalanceVolumeIndicator(close, volume).on_balance_volume()
    obv_pass = bool(obv.iloc[-1] > obv.iloc[-10]) if len(obv) > 10 else False

    supertrend_pass = bool(_supertrend(df).iloc[-1])

    lookback = min(20, len(df) - 1)
    prior_high = high.iloc[-(lookback + 1) : -1].max() if lookback > 0 else np.nan
    breakout_pass = bool(close.iloc[-1] > prior_high) if pd.notna(prior_high) else False

    recent = df.tail(20)
    support, resistance = float(recent["Low"].min()), float(recent["High"].max())
    span = resistance - support
    position = (close.iloc[-1] - support) / span if span > 0 else 0.5
    sr_pass = bool(position >= SR_POSITION_THRESHOLD)

    passed_by_key = {
        "macd": macd_pass,
        "rsi": rsi_pass,
        "adx": adx_pass,
        "ema": ema_pass,
        "atr": atr_pass,
        "volume": volume_pass,
        "vwap": vwap_pass,
        "obv": obv_pass,
        "supertrend": supertrend_pass,
        "breakout": breakout_pass,
        "support_resistance": sr_pass,
    }
    return [
        SignalResult(key=key, label=SIGNAL_LABELS[key], passed=passed, weight=SIGNAL_WEIGHTS[key])
        for key, passed in passed_by_key.items()
    ]


def _recommendation(score: float) -> str:
    for threshold, label in RECOMMENDATION_BANDS:
        if score >= threshold:
            return label
    return RECOMMENDATION_FALLBACK


def analyze(df: pd.DataFrame) -> DeepDiveResult:
    """Run the full signal-scoring engine on OHLCV data.

    Raises ValueError if there isn't enough clean history to compute the
    signals meaningfully (mirrors the same illiquid-ticker NaN guard used
    in forecasting.py).
    """
    clean = df.dropna(subset=["Close", "High", "Low", "Volume"])
    if len(clean) < MIN_HISTORY_ROWS:
        raise ValueError(
            f"Not enough clean price history ({len(clean)} rows) to run Deep-Dive "
            f"Analytics -- needs at least {MIN_HISTORY_ROWS}."
        )

    signals = compute_signals(clean)
    score = sum(s.weight for s in signals if s.passed)

    close = float(clean["Close"].iloc[-1])
    # A point read of the final bar, which is always past the warm-up given the
    # MIN_HISTORY_ROWS floor -- so this one needs no baseline correction.
    atr = float(
        AverageTrueRange(clean["High"], clean["Low"], clean["Close"], window=ATR_WINDOW)
        .average_true_range()
        .iloc[-1]
    )

    stop_loss = close - 1.5 * atr
    target1 = close + 2 * atr
    target2 = close + 3.5 * atr
    risk = close - stop_loss
    risk_reward = round((target1 - close) / risk, 2) if risk > 0 else None

    return DeepDiveResult(
        score=score,
        recommendation=_recommendation(score),
        signals=signals,
        entry_low=close * 0.995,
        entry_high=close * 1.01,
        stop_loss=stop_loss,
        target1=target1,
        target2=target2,
        risk_reward=risk_reward,
        atr=atr,
    )
