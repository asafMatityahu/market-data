"""The searchable universe: every name the dashboard's search can open.

Union of:
  - the scanner's own 57 names (scanner/config.py)
  - the names the old PC dashboard offered (lookup/seed_universe.json)
  - the S&P 500 and the Nasdaq-100, read from Wikipedia at most once a week and
    cached in data/lookup_universe.json (a failed read keeps the cached list)
  - anything listed in data/lookup_extra.txt, one Yahoo symbol per line
    (e.g. "TSM" or "ELAL.TA"); lines starting with # are ignored

    python -m pipeline.universe        # refresh the cache if older than a week, print the count
"""

from __future__ import annotations

import io
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

log = logging.getLogger("universe")

SOURCES = {
    "sp500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", ("Symbol",), ("Security",), ("GICS Sector",)),
    "ndx": ("https://en.wikipedia.org/wiki/Nasdaq-100", ("Ticker", "Symbol"), ("Company", "Security"), ("GICS Sector", "ICB Industry[14]", "ICB Industry")),
}
USER_AGENT = "market-data/1.0 (https://github.com/asafMatityahu/market-data; daily public-data job)"
REFRESH_DAYS = 7


def _yahoo(symbol: str) -> str:
    """Wikipedia writes share classes with a dot (BRK.B); Yahoo uses a dash (BRK-B)."""
    return str(symbol).strip().upper().replace(".", "-")


def _read_index(url: str, sym_cols, name_cols, sector_cols) -> dict[str, dict]:
    import pandas as pd
    import requests

    html = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30).text
    for table in pd.read_html(io.StringIO(html)):
        cols = {str(c).strip(): c for c in table.columns}
        sym = next((cols[c] for c in sym_cols if c in cols), None)
        name = next((cols[c] for c in name_cols if c in cols), None)
        if sym is None or name is None or len(table) < 90:
            continue
        sector = next((cols[c] for c in sector_cols if c in cols), None)
        out = {}
        for _, row in table.iterrows():
            s = row[sym]
            if not isinstance(s, str) or not s.strip():
                continue
            out[_yahoo(s)] = {"name": str(row[name]).strip(), "sector": str(row[sector]).strip() if sector is not None else None}
        if out:
            return out
    raise ValueError(f"no constituents table found at {url}")


def refresh_cache(data: Path, force: bool = False) -> dict:
    path = data / "lookup_universe.json"
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    now = datetime.now(timezone.utc)
    for key, (url, sym_cols, name_cols, sector_cols) in SOURCES.items():
        entry = cache.get(key) or {}
        fetched = entry.get("fetched_at")
        fresh = fetched and now - datetime.fromisoformat(fetched) < timedelta(days=REFRESH_DAYS)
        if fresh and not force:
            continue
        try:
            members = _read_index(url, sym_cols, name_cols, sector_cols)
            cache[key] = {"fetched_at": now.isoformat(timespec="seconds"), "source": url, "members": members}
            log.info("%s: %d members from Wikipedia", key, len(members))
        except Exception as exc:  # keep the cached list; the search keeps working
            log.warning("%s: refresh failed (%s); keeping %d cached members", key, exc, len(entry.get("members", {})))
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    return cache


def searchable(data: Path, refresh: bool = True) -> dict[str, dict]:
    """ticker -> {name, sector, he, sources[]} for every searchable name."""
    from scanner.config import UNIVERSE

    seed = json.loads((ROOT / "lookup" / "seed_universe.json").read_text(encoding="utf-8"))
    cache = refresh_cache(data) if refresh else (
        json.loads((data / "lookup_universe.json").read_text(encoding="utf-8")) if (data / "lookup_universe.json").exists() else {}
    )
    out: dict[str, dict] = {}

    def add(t, source, name=None, sector=None):
        e = out.setdefault(t, {"name": None, "sector": None, "he": seed["hebrew"].get(t), "sources": []})
        e["name"] = e["name"] or name or seed["names"].get(t)
        e["sector"] = e["sector"] or sector
        if source not in e["sources"]:
            e["sources"].append(source)

    for t in UNIVERSE:
        add(t, "scanner")
    for market in ("US", "IL"):
        for t in seed[market]:
            add(t, "old_dashboard")
    for key in SOURCES:
        for t, v in (cache.get(key) or {}).get("members", {}).items():
            add(t, key, v.get("name"), v.get("sector"))
    extra = data / "lookup_extra.txt"
    if extra.exists():
        for line in extra.read_text(encoding="utf-8").splitlines():
            t = line.split("#", 1)[0].strip().upper()
            if t:
                add(t, "extra")
    return dict(sorted(out.items()))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    names = searchable(ROOT / "data")
    il = sum(1 for t in names if t.endswith(".TA"))
    print(f"{len(names)} searchable names ({len(names) - il} US, {il} IL)")
