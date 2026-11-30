"""Intraday snapshot: where prices stand right now, during the trading day.

Runs in GitHub Actions on weekdays around midday and evening Israel time, a
little before Claude's midday and evening editions. It writes ONE file,
data/intraday.json, and touches nothing the scanner owns: scan_history.csv
stays append-only and is written only by the daily scan, after a session is
complete (the completeness rule in scanner/session.py).

What is in the file, per symbol:
  price        the latest price Yahoo has for today's bar (delayed ~15-20 min)
  prev_close   the close of the previous session
  chg_pct      price vs prev_close, in percent
  bar_date     the date of the bar the price comes from
  today_bar    True when that bar is today's (the market is trading or has
               traded today); False means no bar yet today, so chg_pct is the
               previous session's change and must not be read as today's
  vol_frac     volume so far today / average full-day volume of the previous
               20 sessions (0.45 = 45% of a normal day's volume so far)

and per market (the scanned names only, today's bars only): how many are up,
down and flat, and the median change. None of this is a scanner score: the
composite is never computed on an unfinished session.

    python -m pipeline.intraday_snapshot
"""

from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATA = ROOT / "data"
OUT = DATA / "intraday.json"

# Indices and futures shown on the dashboard's "now" card. Futures trade almost
# around the clock, so before the US open they are the only live US read.
MARKET_SYMBOLS = [
    "ES=F", "NQ=F", "^GSPC", "^NDX", "^DJI", "^RUT", "^SOX", "^VIX", "^TNX",
    "TA35.TA", "TA90.TA", "^TA125.TA", "ILS=X",
]
PAUSE_SECONDS = 0.25
ATTEMPTS = 3

log = logging.getLogger("intraday")


def fetch(symbol: str):
    import yfinance as yf

    last_error = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            frame = yf.Ticker(symbol).history(period="1mo", interval="1d", auto_adjust=False, timeout=20)
            if frame is None or frame.empty or "Close" not in frame:
                raise ValueError("empty response")
            return frame[frame["Close"].notna()]
        except Exception as exc:  # yfinance raises many types for the same "try again"
            last_error = exc
            time.sleep(1.5 * attempt)
    raise last_error


def describe(symbol: str, frame) -> dict:
    import pandas as pd

    tz = frame.index.tz
    today = pd.Timestamp.now(tz=tz).normalize() if tz is not None else pd.Timestamp.now().normalize()
    last = frame.iloc[-1]
    bar_day = frame.index[-1].normalize()
    today_bar = bool(bar_day == today)
    prev = frame.iloc[-2] if len(frame) > 1 else None
    out = {
        "price": float(last["Close"]),
        "prev_close": float(prev["Close"]) if prev is not None else None,
        "bar_date": bar_day.strftime("%Y-%m-%d"),
        "today_bar": today_bar,
        "tz": str(tz) if tz is not None else None,
    }
    out["chg_pct"] = (out["price"] / out["prev_close"] - 1.0) * 100.0 if out["prev_close"] else None
    if "Volume" in frame and today_bar and len(frame) > 2:
        history = frame["Volume"].iloc[:-1].tail(20)
        avg = float(history.mean()) if len(history) else 0.0
        vol = float(last["Volume"]) if pd.notna(last["Volume"]) else None
        out["volume"] = vol
        out["vol_frac"] = (vol / avg) if vol is not None and avg > 0 else None
    return out


def summarize(symbols: dict, universe: list[str]) -> dict:
    import statistics

    out = {}
    for market in ("US", "IL"):
        names = [t for t in universe if t.endswith(".TA") == (market == "IL")]
        today = [symbols[t]["chg_pct"] for t in names if t in symbols and symbols[t].get("today_bar") and symbols[t].get("chg_pct") is not None]
        out[market] = {
            "names": len(names),
            "trading_today": len(today),
            "up": sum(1 for c in today if c > 0.05),
            "down": sum(1 for c in today if c < -0.05),
            "flat": sum(1 for c in today if -0.05 <= c <= 0.05),
            "median_chg": statistics.median(today) if today else None,
        }
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from scanner.config import UNIVERSE

    symbols, failures = {}, {}
    for symbol in MARKET_SYMBOLS + list(UNIVERSE):
        try:
            symbols[symbol] = describe(symbol, fetch(symbol))
        except Exception as exc:
            failures[symbol] = str(exc)[:200]
            log.warning("failed %s: %s", symbol, exc)
        time.sleep(PAUSE_SECONDS)

    if not symbols:
        log.error("every fetch failed; leaving the previous intraday.json as it was")
        return 2

    doc = {
        "run_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": "Intraday prices from Yahoo (delayed ~15-20 min). Not a completed session; no scanner score is computed on it.",
        "symbols": symbols,
        "markets": summarize(symbols, list(UNIVERSE)),
        "failures": failures,
    }
    DATA.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    log.info("wrote %s: %d symbols, %d failures", OUT, len(symbols), len(failures))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
