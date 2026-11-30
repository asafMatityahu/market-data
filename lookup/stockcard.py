"""One stock's analysis card: the old single-stock page, minus what was measured useless.

The PC dashboard's "Single Stock Deep-Dive" page showed, for any ticker: the last
close and its change, RSI(14), support/resistance (20-bar low/high), annualized
volatility, the moving averages, the 11-signal Deep-Dive checklist, and the
fundamentals. This module computes the same figures from a daily OHLCV frame,
with the same libraries and the same formulas (indicators.py and
deep_dive_analytics.py of the PC project), so a card means the same thing it
meant there.

Left out on purpose, because the project measured them and they failed:
the 30-day forecast (0 of 30 checks beat the naive baseline) and the advisory's
buy/sell action and conviction (IC +0.007). The Deep-Dive engine's own
"Strong Buy / Avoid" label and its entry/stop/target levels are not emitted
either: the 11 conditions are facts about the chart; the label on top of them
was never validated.

    card(frame) -> dict   # frame: Open/High/Low/Close/Volume, ascending, completed sessions only
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from ta.momentum import RSIIndicator
from ta.trend import MACD

from lookup import deep_dive

SERIES_SESSIONS = 130  # ~6 months of closes for the card's chart
HORIZONS = {"1d": 1, "1w": 5, "1m": 21, "3m": 63, "6m": 126, "1y": 252}
SIGNAL_ORDER = list(deep_dive.SIGNAL_WEIGHTS)  # fixed order for the compact bit list


def _num(x, digits=4):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, digits)


def _price(x):
    """Five significant digits: enough for cents on $300 and for agorot on 15,230."""
    f = _num(x, 10)
    if f is None or f == 0:
        return f
    return float(f"{f:.5g}")


def _pct(a, b):
    if a is None or b is None or b == 0 or pd.isna(a) or pd.isna(b):
        return None
    return (float(a) / float(b) - 1.0) * 100.0


def _streak(values: pd.Series, reference: pd.Series) -> int | None:
    """Sessions in a row on the current side of `reference`: +N above, -N below."""
    above = (values > reference).where(reference.notna()).dropna()
    if above.empty:
        return None
    last = bool(above.iloc[-1])
    run = 0
    for v in reversed(above.tolist()):
        if bool(v) != last:
            break
        run += 1
    return run if last else -run


def card(frame: pd.DataFrame) -> dict | None:
    """The stock card for the frame's last bar. None when there is no usable close."""
    if frame is None or frame.empty or "Close" not in frame:
        return None
    df = frame.dropna(subset=["Close"]).sort_index()
    if df.empty:
        return None
    close = df["Close"].astype(float)
    last = float(close.iloc[-1])
    idx = df.index

    def back(n):
        return float(close.iloc[-1 - n]) if len(close) > n else None

    out: dict = {
        "d": pd.Timestamp(idx[-1]).strftime("%Y-%m-%d"),
        "c": _price(last),
        "chg": {k: _num(_pct(last, back(n)), 2) for k, n in HORIZONS.items()},
        "n": int(len(close)),
    }

    year = close.tail(252)
    hi, lo = float(year.max()), float(year.min())
    out.update(
        {
            "h52": _price(hi),
            "l52": _price(lo),
            "rp52": _num((last - lo) / (hi - lo) * 100.0, 1) if hi > lo else None,
            "fh52": _num(_pct(last, hi), 2),
            "y52_full": len(close) >= 252,
        }
    )

    ma50 = close.rolling(50).mean()
    ma200 = close.rolling(200).mean()
    out.update(
        {
            "ma50": _price(ma50.iloc[-1]) if len(close) >= 50 else None,
            "ma200": _price(ma200.iloc[-1]) if len(close) >= 200 else None,
            "vs50": _num(_pct(last, ma50.iloc[-1]), 2) if len(close) >= 50 else None,
            "vs200": _num(_pct(last, ma200.iloc[-1]), 2) if len(close) >= 200 else None,
            "st50": _streak(close, ma50) if len(close) >= 50 else None,
            "st200": _streak(close, ma200) if len(close) >= 200 else None,
        }
    )

    # indicators.py of the PC project: RSI(14) via `ta`, volatility = 20-day stdev of
    # daily returns x sqrt(252) x 100, support/resistance = last 20 bars' low/high.
    if len(close) >= 15:
        out["rsi"] = _num(RSIIndicator(close, window=14).rsi().iloc[-1], 1)
    if len(close) >= 21:
        vol = close.pct_change(fill_method=None).rolling(20).std() * (252 ** 0.5) * 100
        out["vol20"] = _num(vol.iloc[-1], 1)
        # Where today's volatility sits in this stock's own last year (percent of days at or below it).
        vy = vol.tail(252).dropna()
        out["vol20_pct"] = _num((vy <= vol.iloc[-1]).mean() * 100.0, 0) if len(vy) >= 60 else None
    if {"High", "Low"} <= set(df.columns):
        recent = df.tail(20)
        out["sup"] = _price(recent["Low"].min())
        out["res"] = _price(recent["High"].max())
    if len(close) >= 35:
        m = MACD(close)
        out["macd"] = _num(m.macd().iloc[-1], 4)
        out["macd_sig"] = _num(m.macd_signal().iloc[-1], 4)
        out["macd_hist"] = _num(m.macd_diff().iloc[-1], 4)

    # Deep-Dive: the 11 conditions, exactly as the old engine evaluates them.
    if {"High", "Low", "Volume"} <= set(df.columns):
        clean = df.dropna(subset=["Close", "High", "Low", "Volume"])
        if len(clean) >= deep_dive.MIN_HISTORY_ROWS:
            try:
                signals = deep_dive.compute_signals(clean)
                passed = {s.key: s.passed for s in signals}
                out["dd"] = {
                    "sig": [1 if passed[k] else 0 for k in SIGNAL_ORDER],
                    "score": int(sum(s.weight for s in signals if s.passed)),
                    "fam": deep_dive.family_scores(passed),
                }
            except Exception as exc:  # a degenerate series must not take the card down
                out["dd_error"] = str(exc)[:120]

    series = close.tail(SERIES_SESSIONS)
    out["s0"] = pd.Timestamp(series.index[0]).strftime("%Y-%m-%d")
    out["s"] = [_price(x) for x in series]
    if len(close) >= 50:
        out["s50"] = [_price(x) if pd.notna(x) else None for x in ma50.tail(SERIES_SESSIONS)]
    if len(close) >= 200:
        out["s200"] = [_price(x) if pd.notna(x) else None for x in ma200.tail(SERIES_SESSIONS)]
    return out


def valuation(info: dict | None, close: float | None, usd_ils: float | None) -> dict | None:
    """P/E, forward P/E, one-year PEG and P/S, computed here rather than taken from Yahoo.

    Yahoo quotes TASE prices in agorot (currency "ILA") but reports earnings in the
    company's financial currency (ILS, or USD for many dual-listed names), so its own
    trailingPE for a .TA ticker is typically 100x off. The price is converted to the
    currency the earnings are reported in before dividing, and Yahoo's figure is kept
    beside ours as a cross-check.
    """
    if not info or close is None:
        return None
    price_ccy = info.get("currency")
    fin_ccy = info.get("financialCurrency") or price_ccy
    price = float(close)
    note = []
    if price_ccy == "ILA":
        price, price_ccy = price / 100.0, "ILS"
        note.append("agorot→ILS")
    if price_ccy != fin_ccy:
        if {price_ccy, fin_ccy} == {"ILS", "USD"} and usd_ils:
            price = price / usd_ils if price_ccy == "ILS" else price * usd_ils
            note.append(f"{price_ccy}→{fin_ccy} at {usd_ils:.4f}")
        else:
            return {"note": f"price in {price_ccy}, earnings in {fin_ccy}: not converted", "sector": info.get("sector")}

    def ratio(eps):
        try:
            eps = float(eps)
        except (TypeError, ValueError):
            return None
        return price / eps if eps > 0 else None

    t_eps, f_eps = info.get("trailingEps"), info.get("forwardEps")
    pe, fpe = ratio(t_eps), ratio(f_eps)
    growth = None
    try:
        if t_eps is not None and f_eps is not None and float(t_eps) > 0:
            growth = (float(f_eps) / float(t_eps) - 1.0) * 100.0
    except (TypeError, ValueError):
        growth = None
    peg = pe / growth if pe is not None and growth is not None and growth > 0 else None
    ps = None
    try:
        shares, revenue = info.get("sharesOutstanding"), info.get("totalRevenue")
        if shares and revenue and float(revenue) > 0:
            ps = price * float(shares) / float(revenue)
    except (TypeError, ValueError):
        ps = None
    return {
        "pe": _num(pe, 2),
        "fpe": _num(fpe, 2),
        "g": _num(growth, 1),
        "peg": _num(peg, 2),
        "ps": _num(ps, 2),
        "de": _num(info.get("debtToEquity"), 1),
        "yahoo_pe": _num(info.get("trailingPE"), 2),
        "fin_ccy": fin_ccy,
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "note": "; ".join(note),
    }
