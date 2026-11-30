"""Company figures for the searchable names -> data/fundamentals.json (a rolling cache).

Earnings per share, share count, revenue, debt/equity and sector change a few
times a year, so each name is re-read about once a week, oldest first, at most
--limit names per run. P/E and the other ratios are NOT stored here: the lookup
job computes them every day from today's close and these figures
(lookup.stockcard.valuation), with the agorot and USD/ILS conversions Yahoo's own
ratios lack for TASE names.

    python -m pipeline.fundamentals [--limit 120] [--max-age-days 6]
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

log = logging.getLogger("fundamentals")

FIELDS = (
    "shortName", "longName", "currency", "financialCurrency", "exchange", "quoteType",
    "sector", "industry", "trailingEps", "forwardEps", "trailingPE", "forwardPE",
    "pegRatio", "trailingPegRatio", "priceToSalesTrailing12Months", "debtToEquity",
    "sharesOutstanding", "totalRevenue", "marketCap", "dividendYield",
    "earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd",
    "numberOfAnalystOpinions",
)


def fetch_info(ticker: str, attempts: int = 3) -> dict | None:
    import yfinance as yf

    for attempt in range(1, attempts + 1):
        try:
            info = yf.Ticker(ticker).info or {}
            if info.get("quoteType") or info.get("shortName"):
                return {k: info.get(k) for k in FIELDS if info.get(k) is not None}
            raise ValueError("empty info")
        except Exception as exc:
            if attempt == attempts:
                log.warning("%s: info failed (%s)", ticker, exc)
                return None
            time.sleep(1.5 * attempt + random.uniform(0, 1))
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--limit", type=int, default=120)
    ap.add_argument("--max-age-days", type=float, default=6.0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data = Path(args.data)

    from pipeline.universe import searchable

    path = data / "fundamentals.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cache = doc.get("tickers", {})
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=args.max_age_days)

    def age_key(t):
        fetched = (cache.get(t) or {}).get("fetched")
        return fetched or ""  # never fetched sorts first, then oldest

    due = [t for t in searchable(data, refresh=False) if not (cache.get(t) or {}).get("fetched") or datetime.fromisoformat(cache[t]["fetched"]) < cutoff]
    due.sort(key=age_key)
    batch = due[: args.limit]
    ok = failed = 0
    for t in batch:
        info = fetch_info(t)
        if info is None:
            failed += 1
            continue  # keep whatever was cached
        info["fetched"] = now.isoformat(timespec="seconds")
        cache[t] = info
        ok += 1
        time.sleep(0.3)
    doc = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "method": "Yahoo Finance quote summary via yfinance; refreshed weekly per name; ratios computed in lookup.stockcard.valuation",
        "due_before_run": len(due),
        "tickers": dict(sorted(cache.items())),
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=0, sort_keys=False), encoding="utf-8")
    log.info("fundamentals: refreshed %d, failed %d, still due %d, cached %d", ok, failed, len(due) - ok, len(cache))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
