"""The nightly scan, run by GitHub Actions — the one place in this setup that can reach Yahoo.

It runs the ORIGINAL investment_monitor scanner package, unchanged
(formula_version 2338e5a0), exactly as the PC dashboard's autorun did:
`scanner.scanner.run_scan` fetches the universe, scores the latest completed
session per market, appends to data/scan_history.csv (append-only, idempotent
on ticker + as_of) and gap-fills up to GAP_FILL_MAX_DAYS recently missed
sessions. Nothing about scoring, storage or provenance is reimplemented here.

On top of that it saves the prices it already fetched, so the daily brief can
draw charts without a second trip to Yahoo:

  data/scan_history.csv     append-only scanner history (the scanner writes it)
  data/prices_universe.csv  last 150 completed sessions of OHLCV, 57 tickers
  data/prices_indices.csv   last 520 completed sessions of Close, index list
  data/meta.json            what this run did

Exit codes: 0 ran; 1 the scoring digest differs (refuses to write rows that
would be comparable to nothing on file); 2 every fetch failed.

    INVESTMENT_MONITOR_SCANNER_DATA=data python -m pipeline.daily_scan
"""

from __future__ import annotations

import json
import logging
import os
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path

EXPECTED_FORMULA_VERSION = "2338e5a0"

INDICES = ["^GSPC", "^NDX", "^DJI", "^RUT", "^SOX", "^VIX", "^TNX", "TA35.TA", "TA90.TA", "^TA125.TA", "ILS=X"]
UNIVERSE_SESSIONS = 260  # a year and a bit: MA200 and the one-year change on every stock card
INDEX_SESSIONS = 520

log = logging.getLogger("daily_scan")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    data = Path(os.environ.get("INVESTMENT_MONITOR_SCANNER_DATA", "data")).resolve()
    data.mkdir(parents=True, exist_ok=True)

    import numpy as np
    import pandas as pd
    import yfinance as yf

    import scanner.scanner as sc
    from scanner import data_fetcher
    from scanner.config import UNIVERSE
    from scanner.formula import formula_version
    from scanner.session import calendar_index

    digest = formula_version()
    if digest != EXPECTED_FORMULA_VERSION:
        log.error("formula_version is %s, expected %s: refusing to write", digest, EXPECTED_FORMULA_VERSION)
        return 1

    # Capture the scanner's own fetch, so every ticker is fetched exactly once.
    captured: dict = {}
    original_fetch_universe = sc._fetch_universe

    def capturing_fetch_universe(market, period):
        results = original_fetch_universe(market, period)
        captured.update(results)
        return results

    sc._fetch_universe = capturing_fetch_universe

    writes: list[dict] = []

    def on_write(outcome) -> None:
        writes.append(
            {
                "provenance": outcome.provenance,
                "written": outcome.written,
                "deduped": outcome.deduped,
                "blocked": outcome.blocked,
                "by_market": outcome.by_market,
            }
        )

    scores = sc.run_scan(market="both", on_write=on_write)

    failures = {t: (r.message or "no data") for t, r in captured.items() if not r.ok}
    if captured and len(failures) == len(captured):
        log.error("every fetch failed; nothing scored")

    # Prices the scan already fetched (post-processing identical to the scanner's:
    # rows with no Close dropped, unfinished sessions held back).
    rows = []
    for ticker, result in captured.items():
        if not result.ok:
            continue
        frame = result.frame.tail(UNIVERSE_SESSIONS)
        dates = calendar_index(frame.index)
        for d, (_, bar) in zip(dates, frame.iterrows()):
            rows.append(
                [ticker, d.strftime("%Y-%m-%d"), bar.get("Open"), bar.get("High"), bar.get("Low"), bar.get("Close"), bar.get("Volume")]
            )
    write_prices(
        pd.DataFrame(rows, columns=["ticker", "date", "open", "high", "low", "close", "volume"]),
        data / "prices_universe.csv",
        keep=set(failures),
    )

    # Index levels, through the scanner's own fetcher (same retry and the same
    # completed-session rule as the universe).
    index_rows = []
    index_status = {}
    for symbol in INDICES:
        result = data_fetcher.fetch_history(symbol)
        if not result.ok:
            index_status[symbol] = f"failed: {result.message}"
            continue
        frame = result.frame.tail(INDEX_SESSIONS)
        dates = calendar_index(frame.index)
        for d, (_, bar) in zip(dates, frame.iterrows()):
            index_rows.append([symbol, d.strftime("%Y-%m-%d"), bar.get("Close"), bar.get("Volume")])
        index_status[symbol] = f"ok: {len(frame)} sessions to {dates[-1]:%Y-%m-%d}"
    write_prices(
        pd.DataFrame(index_rows, columns=["ticker", "date", "close", "volume"]),
        data / "prices_indices.csv",
        keep={s for s, status in index_status.items() if status.startswith("failed")},
    )

    latest = {}
    for market in ("US", "IL"):
        days = sc.trading_days(captured, market)
        latest[market] = days[-1].strftime("%Y-%m-%d") if days else None

    meta = {
        "run_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "formula_version": digest,
        "versions": {
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "yfinance": yf.__version__,
        },
        "universe": len(UNIVERSE),
        "fetched_ok": len(captured) - len(failures),
        "fetch_failures": failures,
        "scored": len(scores),
        "latest_session": latest,
        "writes": writes,
        "indices": index_status,
        "github_run": os.environ.get("GITHUB_RUN_ID"),
    }
    (data / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    log.info("meta: %s", json.dumps(meta, default=str))

    if captured and len(failures) == len(captured):
        return 2
    return 0


def write_prices(fresh, path: Path, keep: set[str]) -> None:
    """Write this run's prices, keeping the previous rows of any ticker that failed today.

    A failed fetch must never erase yesterday's good data: the brief would then
    draw an empty chart and call it a market. Tickers in `keep` carry over from
    the file on disk, unchanged, and meta.json records that they failed.
    """
    import pandas as pd

    frames = [fresh]
    if keep and path.exists():
        previous = pd.read_csv(path)
        frames.append(previous[previous["ticker"].isin(keep)])
    out = pd.concat(frames, ignore_index=True) if len(frames) > 1 else fresh
    if out.empty and path.exists():
        return  # nothing fetched at all: leave the old file exactly as it was
    out.sort_values(["ticker", "date"]).to_csv(path, index=False, float_format="%.10g")


if __name__ == "__main__":
    sys.exit(main())
