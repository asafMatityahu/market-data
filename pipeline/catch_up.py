"""Run the daily scan (and the search data) now if the scheduled run did not happen.

GitHub skips or delays scheduled runs at times; on 2026-11-30 neither the 04:20
nor the 05:20 UTC run fired. The intraday job calls this first: when
data/meta.json says the last daily scan is more than --max-age-hours old, it
runs pipeline.daily_scan (idempotent: a session already recorded is not
recorded twice) and refreshes data/lookup.json the same way the daily job does.

    python -m pipeline.catch_up [--max-age-hours 20]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def hours_since_scan(data: Path) -> float | None:
    try:
        meta = json.loads((data / "meta.json").read_text(encoding="utf-8"))
        run_at = datetime.fromisoformat(meta["run_at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError):
        return None
    return (datetime.now(timezone.utc) - run_at).total_seconds() / 3600.0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-age-hours", type=float, default=20.0)
    args = ap.parse_args(argv)
    data = ROOT / "data"
    age = hours_since_scan(data)
    if age is not None and age <= args.max_age_hours:
        print(f"daily scan ran {age:.1f} hours ago; nothing to catch up")
        return 0
    print(f"daily scan last ran {'never' if age is None else f'{age:.1f} hours ago'}; running it now")
    from pipeline import daily_scan, lookup

    code = daily_scan.main()
    try:
        lookup.main([])
    except Exception as exc:  # search data is a bonus; the scan is what matters here
        print(f"lookup refresh failed: {exc}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
