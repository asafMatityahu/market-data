"""Build the dashboard's data file from the repo's data/ folder.

Runs in Claude's daily task. It reads data/scan_history.csv with the scanner's
own reader (live + gap_fill rows, invalid sessions excluded, exactly as the PC
dashboard read it), runs the ORIGINAL Market Read logic on it, adds index
levels from data/prices_indices.csv when that file exists, and writes:

  out/latest.json   everything the dashboard draws
  out/summary.md    a short, already-formatted digest for the analyst to read

Every number is computed here, by code. The analyst reads summary.md and writes
prose about it; it never retypes a table, so a figure on the dashboard cannot
be a transcription of a figure.

    python brief/build_brief.py --data data --out out
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))  # config.py and market_read.py (the dashboard's, verbatim)
sys.path.insert(0, str(ROOT))  # the scanner package (verbatim)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import market_read as mr  # noqa: E402
from config import SCANNER_BREADTH_BASELINES  # noqa: E402
from scanner import storage  # noqa: E402
from scanner.config import UNIVERSE, WEIGHTS  # noqa: E402
from scanner.formula import formula_version  # noqa: E402

COMPONENTS = ("rel_volume", "bollinger", "atr_expansion", "momentum")
MARKETS = ("US", "IL")
HISTORY_SESSIONS = 60
INDEX_SERIES_SESSIONS = 260

INDEX_NAMES = {
    "^GSPC": ("S&P 500", "S&P 500", "US"),
    "^NDX": ("Nasdaq-100", 'נאסד"ק 100', "US"),
    "^DJI": ("Dow Jones", "דאו ג'ונס", "US"),
    "^RUT": ("Russell 2000", "ראסל 2000", "US"),
    "^SOX": ("Semiconductors", "מוליכים למחצה", "US"),
    "^VIX": ("VIX", "מדד הפחד VIX", "US"),
    "TA35.TA": ("TA-35", 'ת"א 35', "IL"),
    "TA90.TA": ("TA-90", 'ת"א 90', "IL"),
    "^TA125.TA": ("TA-125", 'ת"א 125', "IL"),
}


# --- JSON hygiene ------------------------------------------------------------


def clean(value):
    """Make anything the scanner or pandas hands back safe for json.dump."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.strftime("%Y-%m-%d")
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return None if math.isnan(f) or math.isinf(f) else round(f, 4)
    if isinstance(value, np.bool_):
        return bool(value)
    if value is pd.NaT:
        return None
    return value


def day(ts) -> str | None:
    return None if ts is None or pd.isna(ts) else pd.Timestamp(ts).strftime("%Y-%m-%d")


# --- scanner layer -------------------------------------------------------------


def load_names() -> dict[str, dict]:
    path = HERE / "names.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def latest_table(history: pd.DataFrame, names: dict) -> tuple[list[dict], dict[str, str]]:
    """One row per ticker at its market's latest session, with the session before it."""
    scored = history[history["composite"].notna() & history["as_of"].notna()]
    rows: list[dict] = []
    sessions: dict[str, str] = {}
    for market in MARKETS:
        m = scored[scored["market"] == market]
        if m.empty:
            continue
        dates = sorted(m["as_of"].unique())
        latest = dates[-1]
        previous = dates[-2] if len(dates) > 1 else None
        sessions[market] = day(latest)
        now = m[m["as_of"] == latest].sort_values("composite", ascending=False)
        before = m[m["as_of"] == previous].set_index("ticker") if previous is not None else None
        for rank, (_, r) in enumerate(now.iterrows(), start=1):
            comps = {}
            for c in COMPONENTS:
                z = r.get(f"{c}_z")
                w = r.get(f"{c}_weight")
                comps[c] = {
                    "z": z,
                    "raw": r.get(f"{c}_raw"),
                    "weight": w,
                    "contribution": (z * w) if pd.notna(z) and pd.notna(w) else None,
                }
            prev = None
            if before is not None and r["ticker"] in before.index:
                p = before.loc[r["ticker"]]
                same_formula = str(p.get("formula_version") or "") == str(r.get("formula_version") or "")
                prev = p["composite"] if same_formula and str(r.get("formula_version") or "") else None
            info = names.get(r["ticker"], {})
            rows.append(
                {
                    "ticker": r["ticker"],
                    "market": market,
                    "name": info.get("name") or r["ticker"],
                    "he": info.get("he"),
                    "session": day(latest),
                    "rank": rank,
                    "of": len(now),
                    "composite": r["composite"],
                    "previous": prev,
                    "delta": (r["composite"] - prev) if prev is not None else None,
                    "previous_session": day(previous),
                    "components": comps,
                    "components_used": r.get("components_used"),
                    "close": r.get("close"),
                    "volume": r.get("volume"),
                    "provenance": r.get("provenance"),
                    "note": r.get("note") if isinstance(r.get("note"), str) else "",
                }
            )
    return rows, sessions


def breadth_history(history: pd.DataFrame) -> dict[str, list[dict]]:
    """Share of scanned names with a positive composite, per session, placed on the measured ladder."""
    out: dict[str, list[dict]] = {}
    scored = history[history["composite"].notna() & history["as_of"].notna()]
    for market in MARKETS:
        m = scored[scored["market"] == market]
        series = []
        for as_of, g in m.groupby("as_of"):
            comp = g["composite"]
            share = float((comp > 0).mean())
            placement = mr.place_against(share, SCANNER_BREADTH_BASELINES[market], "share_positive")
            series.append(
                {
                    "date": day(as_of),
                    "n": int(len(comp)),
                    "positive": int((comp > 0).sum()),
                    "share": share,
                    "percentile": placement.percentile,
                    "above_1": int((comp > 1.0).sum()),
                    "median": float(comp.median()),
                }
            )
        out[market] = series[-HISTORY_SESSIONS:]
    return out


def composite_history(history: pd.DataFrame) -> dict[str, list]:
    scored = history[history["composite"].notna() & history["as_of"].notna()]
    out: dict[str, list] = {}
    for ticker, g in scored.groupby("ticker"):
        g = g.sort_values("as_of").tail(HISTORY_SESSIONS)
        out[ticker] = [[day(d), c] for d, c in zip(g["as_of"], g["composite"])]
    return out


def observations(history: pd.DataFrame) -> list[dict]:
    """The PC's Market Read, unchanged: build_market_read + movement_read."""
    obs = mr.build_market_read(history) + mr.movement_read(history)
    return [{"section": o.section.value, "market": o.market, "key": o.key, "values": o.values} for o in obs]


# --- index layer -------------------------------------------------------------


def pct(a, b):
    return (a / b - 1.0) * 100.0 if a is not None and b not in (None, 0) and not pd.isna(b) else None


def index_levels(data: Path) -> list[dict]:
    path = data / "prices_indices.csv"
    if not path.exists():
        return []
    frame = pd.read_csv(path, parse_dates=["date"])
    out = []
    for symbol, g in frame.groupby("ticker"):
        g = g.sort_values("date").dropna(subset=["close"])
        if g.empty:
            continue
        close = g["close"].reset_index(drop=True)
        dates = g["date"].reset_index(drop=True)
        ma50 = close.rolling(50).mean()
        ma200 = close.rolling(200).mean()
        last = float(close.iloc[-1])

        def back(n):
            return float(close.iloc[-1 - n]) if len(close) > n else None

        year = close.tail(252)
        en, he, market = INDEX_NAMES.get(symbol, (symbol, symbol, ""))
        tail = g.tail(INDEX_SERIES_SESSIONS).index
        out.append(
            {
                "symbol": symbol,
                "name": en,
                "he": he,
                "market": market,
                "date": day(dates.iloc[-1]),
                "last": last,
                "chg_1d": pct(last, back(1)),
                "chg_5d": pct(last, back(5)),
                "chg_21d": pct(last, back(21)),
                "chg_63d": pct(last, back(63)),
                "ma50": ma50.iloc[-1],
                "ma200": ma200.iloc[-1],
                "vs_ma50": pct(last, ma50.iloc[-1]),
                "vs_ma200": pct(last, ma200.iloc[-1]),
                "high_52w": float(year.max()),
                "low_52w": float(year.min()),
                "from_high_52w": pct(last, float(year.max())),
                "series": [
                    [day(dates.iloc[i]), float(close.iloc[i]),
                     None if pd.isna(ma50.iloc[i]) else float(ma50.iloc[i]),
                     None if pd.isna(ma200.iloc[i]) else float(ma200.iloc[i])]
                    for i in range(max(0, len(close) - INDEX_SERIES_SESSIONS), len(close))
                ],
            }
        )
        del tail
    order = list(INDEX_NAMES)
    out.sort(key=lambda r: order.index(r["symbol"]) if r["symbol"] in order else 99)
    return out


# --- digest for the analyst ----------------------------------------------------


def f2(x, digits=2):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:+.{digits}f}"


def summary_md(doc: dict) -> str:
    lines = [f"# Scan digest — generated {doc['generated_at']}", ""]
    lines.append(f"formula_version {doc['formula_version']}; sessions: " + ", ".join(f"{m} {d}" for m, d in doc["sessions"].items()))
    fresh = doc.get("freshness", {})
    for m, f in fresh.items():
        lines.append(f"- {m}: latest session {f.get('latest')} ({f.get('age_days')} calendar days old){' — STALE' if f.get('stale') else ''}")
    lines.append("")
    for o in doc["observations"]:
        if o["section"] in ("status", "framing"):
            continue
        v = {k: v for k, v in o["values"].items() if k not in ("examples",)}
        lines.append(f"- [{o['market'] or 'ALL'}] {o['key']}: {json.dumps(clean(v), ensure_ascii=False)}")
        if "examples" in o["values"]:
            ex = ", ".join(f"{e['ticker']} ({e['composite']:+.2f})" for e in o["values"]["examples"])
            lines.append(f"    examples: {ex}")
    lines.append("")
    for market in MARKETS:
        rows = [r for r in doc["tickers"] if r["market"] == market]
        if not rows:
            continue
        lines.append(f"## {market} — top 8 by composite ({rows[0]['session']})")
        for r in rows[:8]:
            z = " ".join(f"{c[:3]}={f2(r['components'][c]['z'])}" for c in COMPONENTS)
            lines.append(f"- #{r['rank']} {r['ticker']} {r['he'] or r['name']}: {f2(r['composite'])} (Δ {f2(r['delta'])}) {z}")
        lines.append(f"## {market} — bottom 3")
        for r in rows[-3:]:
            lines.append(f"- #{r['rank']} {r['ticker']}: {f2(r['composite'])} (Δ {f2(r['delta'])})")
        lines.append("")
    if doc["indices"]:
        lines.append("## Indices")
        for i in doc["indices"]:
            lines.append(
                f"- {i['name']} ({i['date']}): {i['last']:.2f}; 1d {f2(i['chg_1d'])}%, 5d {f2(i['chg_5d'])}%, "
                f"1m {f2(i['chg_21d'])}%; vs MA50 {f2(i['vs_ma50'])}%, vs MA200 {f2(i['vs_ma200'])}%; "
                f"from 52w high {f2(i['from_high_52w'])}%"
            )
    else:
        lines.append("## Indices: no index prices in this run")
    return "\n".join(lines) + "\n"


# --- main ----------------------------------------------------------------------


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--out", default=str(ROOT / "out"))
    ap.add_argument("--now", default=None, help="override 'now' (ISO date) for tests")
    args = ap.parse_args(argv)
    data, out = Path(args.data), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    history = storage.read_history(data / "scan_history.csv")
    if history.empty:
        print("scan history is empty or missing", file=sys.stderr)
        return 2

    names = load_names()
    table, sessions = latest_table(history, names)
    now = pd.Timestamp(args.now) if args.now else pd.Timestamp(datetime.now(timezone.utc).date())
    freshness = {}
    for m, d in sessions.items():
        age = (now.normalize() - pd.Timestamp(d)).days
        # A weekend or a one-day holiday leaves a gap of up to 4 calendar days
        # between the last session and a morning run; more than that is a run
        # that did not happen, not a calendar.
        freshness[m] = {"latest": d, "age_days": age, "stale": age > 4}

    meta_path = data / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None

    doc = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "formula_version": formula_version(),
        "weights": WEIGHTS,
        "universe": {"US": sum(1 for t in UNIVERSE if not t.endswith(".TA")), "IL": sum(1 for t in UNIVERSE if t.endswith(".TA"))},
        "sessions": sessions,
        "freshness": freshness,
        "baselines": {m: {k: v for k, v in SCANNER_BREADTH_BASELINES[m].items()} for m in MARKETS},
        "observations": observations(history),
        "tickers": table,
        "breadth_history": breadth_history(history),
        "composite_history": composite_history(history),
        "indices": index_levels(data),
        "pipeline": meta,
        "history_rows": int(len(history)),
    }
    doc = clean(doc)
    (out / "latest.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out / "summary.md").write_text(summary_md(doc), encoding="utf-8")
    print(f"wrote {out / 'latest.json'} ({(out / 'latest.json').stat().st_size:,} bytes) and summary.md")
    print("sessions:", sessions, "freshness:", freshness)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
