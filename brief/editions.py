"""The dashboard's edition history: three editions a day, kept for 7 days back.

Every run of Claude's scheduled task (morning, midday, evening) adds one
edition: the analysis it wrote plus a compact snapshot of the numbers it was
written from, so an old edition can be read later with the figures it saw.
The file lives in the dashboard (data/editions.json), not in the repo.

Retention: editions dated today and on the previous 7 days (Israel time) are
kept; anything from the 8th day back is dropped on the next merge, and only
that. A re-run of the same edition (same id) replaces it instead of adding a
second copy.

    python3 brief/editions.py merge --editions old.json --analysis out/analysis.json \
        --latest out/latest.json --out site/data/editions.json
    python3 brief/editions.py context --editions old.json      # recent editions, for the analyst
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KEEP_DAYS = 7
SLOTS = {"morning": "בוקר", "midday": "צהריים", "evening": "ערב"}
INDEX_KEYS = ["^GSPC", "^NDX", "^SOX", "^VIX", "^TNX", "TA35.TA", "^TA125.TA", "ILS=X"]

try:
    from zoneinfo import ZoneInfo

    IL = ZoneInfo("Asia/Jerusalem")
except Exception:  # no tz database: Israel standard time is close enough for a date
    IL = timezone(timedelta(hours=2))


def il_date(iso: str) -> date:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IL).date()


def load(path: Path | None) -> list[dict]:
    if not path or not path.exists():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(f"warning: {path} is not valid JSON; starting a new history", file=sys.stderr)
        return []
    eds = doc.get("editions") if isinstance(doc, dict) else doc
    return [e for e in (eds or []) if isinstance(e, dict) and e.get("id") and e.get("generated_at")]


def snapshot(latest: dict) -> dict:
    """The few numbers an old edition needs to be read on its own. Computed, never typed."""
    snap = {"sessions": latest.get("sessions"), "breadth": {}, "top": {}, "indices": [], "intraday": None}
    for market, rows in (latest.get("breadth_history") or {}).items():
        if rows:
            b = rows[-1]
            snap["breadth"][market] = {k: b.get(k) for k in ("date", "n", "positive", "share", "percentile", "above_1")}
    for market in ("US", "IL"):
        rows = [r for r in latest.get("tickers", []) if r.get("market") == market]
        snap["top"][market] = [{"t": r["ticker"], "he": r.get("he"), "c": r.get("composite"), "d": r.get("delta")} for r in rows[:5]]
    for i in latest.get("indices") or []:
        if i.get("symbol") in INDEX_KEYS:
            snap["indices"].append({k: i.get(k) for k in ("symbol", "he", "date", "last", "chg_1d", "chg_5d", "chg_21d", "vs_ma50", "vs_ma200")})
    intra = latest.get("intraday")
    if intra:
        snap["intraday"] = {
            "run_at": intra.get("run_at"),
            "markets": intra.get("markets"),
            "symbols": {s: {"chg_pct": v.get("chg_pct"), "today_bar": v.get("today_bar")}
                        for s, v in (intra.get("symbols") or {}).items() if s in INDEX_KEYS or s in ("ES=F", "NQ=F")},
        }
    return snap


def edition(analysis: dict, latest: dict) -> dict:
    generated = analysis.get("generated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    slot = analysis.get("slot") if analysis.get("slot") in SLOTS else "morning"
    day = il_date(generated).isoformat()
    keep = ("headline", "tldr", "summary", "points", "markets", "trend", "now", "changes", "news", "views", "watch", "sessions", "sample")
    return {
        "id": analysis.get("id") or f"{day}-{slot}",
        "slot": slot,
        "date": day,
        "generated_at": generated,
        "analysis": {k: analysis[k] for k in keep if k in analysis},
        "snapshot": snapshot(latest) if latest else None,
    }


def prune(eds: list[dict], today: date, keep_days: int) -> tuple[list[dict], list[str]]:
    first = today - timedelta(days=keep_days)
    kept, dropped = [], []
    for e in eds:
        (kept if il_date(e["generated_at"]) >= first else dropped).append(e)
    return kept, [e["id"] for e in dropped]


def merge(args) -> int:
    eds = load(Path(args.editions) if args.editions else None)
    analysis = json.loads(Path(args.analysis).read_text(encoding="utf-8"))
    latest = json.loads(Path(args.latest).read_text(encoding="utf-8")) if args.latest else {}
    new = edition(analysis, latest)
    eds = [e for e in eds if e["id"] != new["id"]] + [new]
    eds.sort(key=lambda e: e["generated_at"], reverse=True)
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00")) if args.now else datetime.now(timezone.utc)
    eds, dropped = prune(eds, now.astimezone(IL).date(), args.keep_days)
    if not any(e["id"] == new["id"] for e in eds):  # the edition being added always stays
        eds.insert(0, new)
        dropped = [d for d in dropped if d != new["id"]]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = {"updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "keep_days": args.keep_days, "editions": eds}
    out.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"editions: {len(eds)} kept (newest {eds[0]['id']}), dropped {dropped or 'none'}; wrote {out} ({out.stat().st_size:,} bytes)")
    return 0


def fmt_breadth(b: dict | None) -> str:
    if not b or b.get("positive") is None:
        return "n/a"
    pct = b.get("percentile")
    return f"{b['positive']}/{b['n']}" + (f" (p{pct:.0f})" if pct is not None else "")


def context(args) -> int:
    """Recent editions, newest first, short enough to read before writing the next one."""
    eds = sorted(load(Path(args.editions)), key=lambda e: e["generated_at"], reverse=True)
    if not eds:
        print("No earlier editions yet.")
        return 0
    print(f"# Earlier editions ({len(eds)} kept, {eds[-1]['date']} to {eds[0]['date']}), newest first\n")
    for e in eds[: args.n]:
        a, s = e.get("analysis") or {}, e.get("snapshot") or {}
        b = s.get("breadth") or {}
        top = s.get("top") or {}
        print(f"## {e['id']} ({SLOTS.get(e['slot'], e['slot'])}, generated {e['generated_at']})")
        print(f"- headline: {a.get('headline', '')}")
        for t in a.get("tldr") or []:
            print(f"- tldr: {t}")
        print(f"- breadth US {fmt_breadth(b.get('US'))}, IL {fmt_breadth(b.get('IL'))}; sessions {s.get('sessions')}")
        for m in ("US", "IL"):
            if top.get(m):
                print(f"- top {m}: " + ", ".join(f"{x['t']} {x['c']:+.2f}" for x in top[m] if x.get("c") is not None))
        intra = s.get("intraday")
        if intra and intra.get("markets"):
            mk = intra["markets"]
            print(f"- intraday at {intra.get('run_at')}: " + "; ".join(
                f"{m} up {v.get('up')}/down {v.get('down')} of {v.get('trading_today')}" for m, v in mk.items()))
        for p in (a.get("points") or [])[:7]:
            print(f"- [{p.get('kind')}] {p.get('title')}")
        for w in a.get("watch") or []:
            print(f"- watch: {w.get('when', '')} {w.get('what', '')}")
        print()
    same_slot = [e for e in eds if e["slot"] == eds[0]["slot"]]
    if len(same_slot) > 1:
        old = same_slot[-1]
        print(f"Oldest kept edition of this slot: {old['id']} — headline: {(old.get('analysis') or {}).get('headline', '')}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("merge")
    m.add_argument("--editions", help="the current data/editions.json (may be missing)")
    m.add_argument("--analysis", required=True)
    m.add_argument("--latest", help="out/latest.json, for the snapshot")
    m.add_argument("--out", required=True)
    m.add_argument("--keep-days", type=int, default=KEEP_DAYS)
    m.add_argument("--now", help="override now (ISO) for tests")
    c = sub.add_parser("context")
    c.add_argument("--editions", required=True)
    c.add_argument("--n", type=int, default=4)
    args = ap.parse_args(argv)
    return merge(args) if args.cmd == "merge" else context(args)


if __name__ == "__main__":
    raise SystemExit(main())
