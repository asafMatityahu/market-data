"""Daily: the analysis card for every searchable name -> data/lookup.json.

For each name in pipeline.universe.searchable():
  - daily history through the scanner's own fetcher (same 2-year window, same
    retries, same completed-session rule as the scan itself)
  - lookup.stockcard.card(): close and changes, 52-week range, MA50/MA200 and the
    streaks above/below them, RSI(14), volatility, support/resistance, MACD, and
    the old Deep-Dive engine's 11 conditions -- the old single-stock page
  - the scanner's composite for the name's last session, through
    scanner.scoring.score_ticker -- the exact function the scan uses
  - valuation computed from the cached fundamentals (data/fundamentals.json) and
    today's close, with the agorot and USD/ILS conversions

A name that fails to fetch keeps yesterday's card, marked with the day it is from,
so one bad response never blanks a search result.

    python -m pipeline.lookup [--limit N]      # --limit for a quick test run
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

log = logging.getLogger("lookup")
WORKERS = 4
COMPONENTS = ("rel_volume", "bollinger", "atr_expansion", "momentum")


def usd_ils_rate(data: Path) -> float | None:
    """Last completed USD/ILS close, from the daily scan's index file."""
    import pandas as pd

    path = data / "prices_indices.csv"
    if not path.exists():
        return None
    frame = pd.read_csv(path)
    fx = frame[frame["ticker"] == "ILS=X"].sort_values("date")["close"].dropna()
    return float(fx.iloc[-1]) if len(fx) else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data = Path(args.data)

    from lookup import stockcard
    from pipeline.universe import searchable
    from scanner import data_fetcher, scoring
    from scanner.config import market_of
    from scanner.formula import formula_version

    names = searchable(data)
    tickers = list(names)[: args.limit] if args.limit else list(names)
    previous = {}
    out_path = data / "lookup.json"
    if out_path.exists():
        try:
            previous = json.loads(out_path.read_text(encoding="utf-8")).get("stocks", {})
        except ValueError:
            previous = {}
    fundamentals = {}
    fpath = data / "fundamentals.json"
    if fpath.exists():
        fundamentals = json.loads(fpath.read_text(encoding="utf-8")).get("tickers", {})
    fx = usd_ils_rate(data)

    def one(ticker: str):
        result = data_fetcher.fetch_history(ticker)
        if not result.ok:
            return ticker, None, result.message or "no data"
        frame = result.frame
        entry = stockcard.card(frame)
        if entry is None:
            return ticker, None, "no usable close"
        market = market_of(ticker)
        try:
            score = scoring.score_ticker(ticker, market, frame)
            entry["sc"] = {
                "c": stockcard._num(score.composite, 3),
                "z": [stockcard._num(score.components[c].zscore, 2) if c in score.components else None for c in COMPONENTS],
                "u": score.components_used,
                "note": score.note or None,
            }
        except Exception as exc:
            entry["sc"] = {"error": str(exc)[:120]}
        info = fundamentals.get(ticker)
        if info:
            entry["v"] = stockcard.valuation(info, entry.get("c"), fx)
            nxt = info.get("earningsTimestampStart") or info.get("earningsTimestamp")
            if nxt:
                entry["earn"] = datetime.fromtimestamp(int(nxt), timezone.utc).strftime("%Y-%m-%d")
        meta = names[ticker]
        entry["m"] = market
        entry["nm"] = (info or {}).get("shortName") or meta.get("name") or ticker
        if meta.get("he"):
            entry["he"] = meta["he"]
        entry["sec"] = (info or {}).get("sector") or meta.get("sector")
        entry["src"] = meta.get("sources")
        return ticker, entry, None

    started = time.time()
    stocks, failures = {}, {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for ticker, entry, error in pool.map(one, tickers):
            if entry is not None:
                stocks[ticker] = entry
            else:
                failures[ticker] = error
                if ticker in previous:
                    kept = dict(previous[ticker])
                    kept["stale_from"] = kept.get("d")
                    stocks[ticker] = kept
    doc = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "formula_version": formula_version(),
        "usd_ils": fx,
        "count": len(stocks),
        "failures": failures,
        "signal_order": stockcard.SIGNAL_ORDER,
        "components": list(COMPONENTS),
        "stocks": stocks,
    }
    out_path.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    log.info(
        "lookup: %d cards (%d fetch failures) in %.0fs -> %s (%s bytes)",
        len(stocks), len(failures), time.time() - started, out_path, f"{out_path.stat().st_size:,}",
    )
    return 0 if stocks else 2


if __name__ == "__main__":
    raise SystemExit(main())
