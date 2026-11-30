"""Build the dashboard's data file from the repo's data/ folder.

Runs in Claude's scheduled tasks (morning, midday, evening). It reads
data/scan_history.csv with the scanner's own reader (live + gap_fill rows,
invalid sessions excluded, exactly as the PC dashboard read it), runs the
ORIGINAL Market Read logic on it, and adds what the newer files hold:

  data/prices_indices.csv   index levels -> changes, moving averages, trend stats
  data/prices_universe.csv  the scanned names' prices -> 1w/1m/3m changes
  data/intraday.json        today's live snapshot, when the intraday job ran
  data/fundamentals.json    P/E, forward P/E, one-year PEG, sector

It writes:

  out/latest.json   everything the dashboard draws
  out/summary.md    a short, already-formatted digest for the analyst to read

Every number is computed here, by code. The analyst reads summary.md and writes
prose about it; it never retypes a table, so a figure on the dashboard cannot
be a transcription of a figure. A file that is missing makes its section
absent, never invented.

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

try:  # the stock-card module (lookup/), present once the repo update is in
    from lookup import stockcard  # noqa: E402
except ImportError:  # pragma: no cover - older checkout
    stockcard = None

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
    "^TNX": ("US 10Y yield", 'תשואת אג"ח 10 שנים', "US"),
    "TA35.TA": ("TA-35", 'ת"א 35', "IL"),
    "TA90.TA": ("TA-90", 'ת"א 90', "IL"),
    "^TA125.TA": ("TA-125", 'ת"א 125', "IL"),
    "ILS=X": ("USD/ILS", "דולר-שקל", "IL"),
    "ES=F": ("S&P 500 futures", "חוזים על S&P 500", "US"),
    "NQ=F": ("Nasdaq-100 futures", 'חוזים על נאסד"ק 100', "US"),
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


def pct(a, b):
    if a is None or b is None or pd.isna(a) or pd.isna(b) or b == 0:
        return None
    return (a / b - 1.0) * 100.0


def side_streak(values: pd.Series, reference: pd.Series) -> int | None:
    """Sessions in a row on the current side of `reference`: +N above, -N below."""
    above = (values > reference).where(reference.notna())
    above = above.dropna()
    if above.empty:
        return None
    last = bool(above.iloc[-1])
    run = 0
    for v in reversed(above.tolist()):
        if bool(v) != last:
            break
        run += 1
    return run if last else -run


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
        recent = m[m["as_of"].isin(dates[-20:])]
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
            mine = recent[recent["ticker"] == r["ticker"]].sort_values("as_of")["composite"]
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
                    "composite_mean5": mine.tail(5).mean() if len(mine) else None,
                    "composite_mean20": mine.tail(20).mean() if len(mine) else None,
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
                    "band": placement.band,
                    "above_1": int((comp > 1.0).sum()),
                    "median": float(comp.median()),
                }
            )
        out[market] = series[-HISTORY_SESSIONS:]
    return out


def breadth_trend(series: dict[str, list[dict]]) -> dict[str, dict]:
    """Recent breadth against its own recent past and against the measured median. Numbers only."""
    out = {}
    for market, rows in series.items():
        if not rows:
            continue
        share = pd.Series([r["share"] for r in rows])
        base = SCANNER_BREADTH_BASELINES[market]["share_positive_p50"]
        last20 = share.tail(20)
        out[market] = {
            "last": share.iloc[-1],
            "mean5": share.tail(5).mean(),
            "mean20": last20.mean(),
            "mean60": share.mean(),
            "sessions": len(share),
            "above_median_last20": int((last20 > base).sum()),
            "of_last20": int(len(last20)),
            "baseline_median": base,
        }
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


# --- prices: indices and names ------------------------------------------------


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

        returns = close.pct_change(fill_method=None)
        vol20 = returns.rolling(20).std() * math.sqrt(252) * 100.0
        vol_year = vol20.tail(252).dropna()
        vol_pct = float((vol_year <= vol20.iloc[-1]).mean() * 100.0) if len(vol_year) and pd.notna(vol20.iloc[-1]) else None
        year = close.tail(252)
        lo, hi = float(year.min()), float(year.max())
        en, he, market = INDEX_NAMES.get(symbol, (symbol, symbol, ""))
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
                "chg_126d": pct(last, back(126)),
                "chg_252d": pct(last, back(252)),
                "ma50": ma50.iloc[-1],
                "ma200": ma200.iloc[-1],
                "vs_ma50": pct(last, ma50.iloc[-1]),
                "vs_ma200": pct(last, ma200.iloc[-1]),
                "streak_ma50": side_streak(close, ma50),
                "streak_ma200": side_streak(close, ma200),
                "vol20": vol20.iloc[-1],
                "vol20_pct_1y": vol_pct,
                "high_52w": hi,
                "low_52w": lo,
                "from_high_52w": pct(last, hi),
                "range_pos_52w": ((last - lo) / (hi - lo) * 100.0) if hi > lo else None,
                "series": [
                    [day(dates.iloc[i]), float(close.iloc[i]),
                     None if pd.isna(ma50.iloc[i]) else float(ma50.iloc[i]),
                     None if pd.isna(ma200.iloc[i]) else float(ma200.iloc[i])]
                    for i in range(max(0, len(close) - INDEX_SERIES_SESSIONS), len(close))
                ],
            }
        )
    order = list(INDEX_NAMES)
    out.sort(key=lambda r: order.index(r["symbol"]) if r["symbol"] in order else 99)
    return out


def name_cards(data: Path) -> dict[str, dict]:
    """The stock card of every scanned name, from data/prices_universe.csv.

    The same card the search shows for any other name (lookup/stockcard.py): price
    changes, 52-week range, MA50/MA200, RSI, volatility, support/resistance and the
    old Deep-Dive engine's 11 conditions. MA200 and the one-year change need 200+
    sessions; the price file keeps what the daily scan writes, so they are absent
    until it holds that many.
    """
    path = data / "prices_universe.csv"
    if not path.exists() or stockcard is None:
        return {}
    frame = pd.read_csv(path, parse_dates=["date"])
    out = {}
    for ticker, g in frame.groupby("ticker"):
        g = g.sort_values("date").set_index("date")
        ohlcv = g.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
        card = stockcard.card(ohlcv[["Open", "High", "Low", "Close", "Volume"]])
        if card:
            out[ticker] = card
    return out


def usd_ils(data: Path) -> float | None:
    path = data / "prices_indices.csv"
    if not path.exists():
        return None
    frame = pd.read_csv(path)
    fx = frame[frame["ticker"] == "ILS=X"].sort_values("date")["close"].dropna()
    return float(fx.iloc[-1]) if len(fx) else None


# --- optional files: intraday snapshot, fundamentals ---------------------------


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    except (OSError, ValueError):
        return None


def intraday_block(data: Path, now: datetime) -> dict | None:
    snap = load_json(data / "intraday.json")
    if not snap or not snap.get("run_at"):
        return None
    run_at = datetime.fromisoformat(snap["run_at"].replace("Z", "+00:00"))
    snap["age_hours"] = round((now - run_at).total_seconds() / 3600.0, 2)
    return snap


def fundamentals_block(data: Path, rows: list[dict]) -> dict | None:
    """P/E, forward P/E, one-year PEG and P/S per scanned name, and each sector's median P/E.

    Computed by lookup.stockcard.valuation from data/fundamentals.json (earnings, shares,
    revenue) and the name's last close, after converting agorot to shekels and, where
    the company reports in dollars, shekels to dollars.
    """
    f = load_json(data / "fundamentals.json")
    if not f or stockcard is None:
        return None
    per = f.get("tickers", {})
    fx = usd_ils(data)
    for r in rows:
        info = per.get(r["ticker"])
        close = (r.get("card") or {}).get("c") or r.get("close")
        if info and close:
            r["valuation"] = stockcard.valuation(info, close, fx)
    by_sector: dict[str, list[float]] = {}
    for r in rows:
        v = r.get("valuation") or {}
        if v.get("sector") and v.get("pe"):
            by_sector.setdefault(v["sector"], []).append(v["pe"])
    medians = {s: float(np.median(v)) for s, v in by_sector.items() if len(v) >= 2}
    for r in rows:
        v = r.get("valuation")
        if v and v.get("sector") in medians:
            v["sector_median_pe"] = round(medians[v["sector"]], 2)
            v["sector_peers"] = len(by_sector[v["sector"]])
    return {"updated_at": f.get("updated_at"), "usd_ils": fx, "sector_median_pe": medians}


# --- digest for the analyst ----------------------------------------------------


def f2(x, digits=2):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:+.{digits}f}"


def u(x, digits=1):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{digits}f}"


def summary_md(doc: dict) -> str:
    lines = [f"# Scan digest — generated {doc['generated_at']}", ""]
    lines.append(f"formula_version {doc['formula_version']}; sessions: " + ", ".join(f"{m} {d}" for m, d in doc["sessions"].items()))
    for m, f in doc.get("freshness", {}).items():
        lines.append(f"- {m}: latest completed session {f.get('latest')} ({f.get('age_days')} calendar days old){' — STALE' if f.get('stale') else ''}")
    p = doc.get("pipeline") or {}
    if p:
        lines.append(f"- last GitHub scan: {p.get('run_at')}; fetch failures: {list((p.get('fetch_failures') or {}).keys()) or 'none'}")
    lines.append("")
    lines.append("## Market Read observations (rule-based, from the original dashboard)")
    for o in doc["observations"]:
        if o["section"] in ("status", "framing"):
            continue
        v = {k: v for k, v in o["values"].items() if k not in ("examples",)}
        lines.append(f"- [{o['market'] or 'ALL'}] {o['key']}: {json.dumps(clean(v), ensure_ascii=False)}")
        if "examples" in o["values"]:
            ex = ", ".join(f"{e['ticker']} ({e['composite']:+.2f})" for e in o["values"]["examples"])
            lines.append(f"    examples: {ex}")
    lines.append("")
    bt = doc.get("breadth_trend") or {}
    if bt:
        lines.append("## Breadth trend (share of names with a positive composite)")
        for m, b in bt.items():
            lines.append(
                f"- {m}: last {b['last']:.0%}, 5-session mean {b['mean5']:.0%}, 20-session mean {b['mean20']:.0%}, "
                f"{b['sessions']}-session mean {b['mean60']:.0%}; above the measured median ({b['baseline_median']:.0%}) "
                f"in {b['above_median_last20']} of the last {b['of_last20']} sessions"
            )
        lines.append("")
    for market in MARKETS:
        rows = [r for r in doc["tickers"] if r["market"] == market]
        if not rows:
            continue
        lines.append(f"## {market} — top 8 by composite ({rows[0]['session']})")
        for r in rows[:8]:
            z = " ".join(f"{c[:3]}={f2(r['components'][c]['z'])}" for c in COMPONENTS)
            k = r.get("card") or {}
            ch = k.get("chg") or {}
            dd = (k.get("dd") or {}).get("score")
            lines.append(
                f"- #{r['rank']} {r['ticker']} {r['he'] or r['name']}: {f2(r['composite'])} (Δ {f2(r['delta'])}, 20-session mean {f2(r.get('composite_mean20'))}) {z}; "
                f"price 1w {f2(ch.get('1w'),1)}% 1m {f2(ch.get('1m'),1)}%; vs MA50 {f2(k.get('vs50'),1)}%; RSI {u(k.get('rsi'))}; Deep-Dive conditions {dd if dd is not None else 'n/a'}/100"
            )
        lines.append(f"## {market} — bottom 3")
        for r in rows[-3:]:
            lines.append(f"- #{r['rank']} {r['ticker']}: {f2(r['composite'])} (Δ {f2(r['delta'])})")
        movers = sorted([r for r in rows if ((r.get("card") or {}).get("chg") or {}).get("1m") is not None], key=lambda r: r["card"]["chg"]["1m"])
        if movers:
            lines.append(f"## {market} — 1-month price change, best and worst")
            for r in movers[-3:][::-1] + movers[:3]:
                ch = r["card"]["chg"]
                span = "52-week" if r["card"].get("y52_full") else f"{r['card'].get('n')}-session"
                lines.append(f"- {r['ticker']}: {f2(ch['1m'],1)}% (3m {f2(ch.get('3m'),1)}%; RSI {u(r['card'].get('rsi'))}; from {span} high {f2(r['card'].get('fh52'),1)}%)")
        hot = [r for r in rows if (r.get("card") or {}).get("rsi") is not None and (r["card"]["rsi"] >= 70 or r["card"]["rsi"] <= 30)]
        if hot:
            lines.append(f"- RSI at an extreme (>=70 or <=30): " + ", ".join(f"{r['ticker']} {r['card']['rsi']:.0f}" for r in hot))
        lines.append("")
    if doc["indices"]:
        lines.append("## Indices: level, change, trend (completed sessions)")
        for i in doc["indices"]:
            lines.append(
                f"- {i['name']} ({i['date']}): {i['last']:.2f}; 1d {f2(i['chg_1d'])}%, 1w {f2(i['chg_5d'])}%, "
                f"1m {f2(i['chg_21d'])}%, 3m {f2(i['chg_63d'])}%, 1y {f2(i['chg_252d'])}%; "
                f"vs MA50 {f2(i['vs_ma50'])}% (streak {i['streak_ma50']}), vs MA200 {f2(i['vs_ma200'])}% (streak {i['streak_ma200']}); "
                f"20d volatility {u(i['vol20'])}% annualized (percentile {u(i['vol20_pct_1y'],0)} of the last year); "
                f"from 52w high {f2(i['from_high_52w'])}%"
            )
        lines.append("  (streak: sessions in a row above (+) or below (-) the average)")
    else:
        lines.append("## Indices: no index prices in this run")
    lines.append("")
    snap = doc.get("intraday")
    if snap:
        lines.append(f"## Intraday snapshot (NOT a completed session) — taken {snap.get('run_at')}, {snap.get('age_hours')} hours ago")
        for sym, v in (snap.get("symbols") or {}).items():
            if sym in INDEX_NAMES:
                lines.append(f"- {INDEX_NAMES[sym][0]}: {u(v.get('price'), 2)} ({f2(v.get('chg_pct'))}% vs previous close; bar {v.get('bar_date')}, " + ("today's bar)" if v.get("today_bar") else "NO bar today yet: the change shown is the previous session's)"))
        mk = snap.get("markets") or {}
        for m, v in mk.items():
            lines.append(f"- {m} scanned names trading today: {v.get('trading_today')}/{v.get('names')}; up {v.get('up')}, down {v.get('down')}, flat {v.get('flat')}; median change {f2(v.get('median_chg'))}%")
        names = [(s, v) for s, v in (snap.get("symbols") or {}).items() if s not in INDEX_NAMES and v.get("chg_pct") is not None and v.get("today_bar")]
        names.sort(key=lambda sv: sv[1]["chg_pct"])
        if names:
            lines.append("- biggest moves today among the scanned names: " + ", ".join(f"{s} {f2(v['chg_pct'],1)}%" for s, v in names[-4:][::-1] + names[:4]))
    else:
        lines.append("## Intraday snapshot: none available")
    lines.append("")
    fund = doc.get("fundamentals")
    if fund:
        lines.append(f"## Valuation (company figures updated {fund.get('updated_at')}; ratios computed from the last close; TASE agorot converted; one-year PEG = P/E ÷ expected EPS growth %)")
        flagged = [r for r in doc["tickers"] if (r.get("valuation") or {}).get("fpe") and (r.get("valuation") or {}).get("pe") and r["valuation"]["fpe"] > r["valuation"]["pe"]]
        if flagged:
            lines.append("- forward P/E above trailing P/E (analysts expect lower earnings): " + ", ".join(f"{r['ticker']} ({r['valuation']['pe']:.1f}→{r['valuation']['fpe']:.1f})" for r in flagged))
        missing = [r["ticker"] for r in doc["tickers"] if r.get("valuation") and r["valuation"].get("fpe") is None]
        if missing:
            lines.append(f"- no forward estimate: {', '.join(missing)}")
    else:
        lines.append("## Valuation: not available yet (the fundamentals job has not run)")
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
    cards = name_cards(data)
    for r in table:
        if r["ticker"] in cards:
            r["card"] = cards[r["ticker"]]

    now_dt = datetime.now(timezone.utc)
    now = pd.Timestamp(args.now) if args.now else pd.Timestamp(now_dt.date())
    freshness = {}
    for m, d in sessions.items():
        age = (now.normalize() - pd.Timestamp(d)).days
        # A weekend or a one-day holiday leaves a gap of up to 4 calendar days
        # between the last session and a morning run; more than that is a run
        # that did not happen, not a calendar.
        freshness[m] = {"latest": d, "age_days": age, "stale": age > 4}

    bh = breadth_history(history)
    doc = {
        "generated_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "formula_version": formula_version(),
        "weights": WEIGHTS,
        "universe": {"US": sum(1 for t in UNIVERSE if not t.endswith(".TA")), "IL": sum(1 for t in UNIVERSE if t.endswith(".TA"))},
        "sessions": sessions,
        "freshness": freshness,
        "baselines": {m: {k: v for k, v in SCANNER_BREADTH_BASELINES[m].items()} for m in MARKETS},
        "observations": observations(history),
        "tickers": table,
        "breadth_history": bh,
        "breadth_trend": breadth_trend(bh),
        "composite_history": composite_history(history),
        "indices": index_levels(data),
        "intraday": intraday_block(data, now_dt),
        "fundamentals": fundamentals_block(data, table),
        "lookup_available": (data / "lookup.json").exists(),
        "pipeline": load_json(data / "meta.json"),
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
