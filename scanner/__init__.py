"""Stock scanning agent: relative-volume / Bollinger / ATR-expansion / momentum composite.

Runs standalone from the CLI (`python -m scanner.scanner scan`) and is also
consumed by the parent `investment_monitor` dashboard.

The dependency is one-way and stays that way
--------------------------------------------
**Nothing in this package imports from the dashboard.** Not its `config.py`,
not its `data_fetcher.py`, not `i18n`. The scanner must remain runnable with
the dashboard deleted.

In the other direction, the dashboard reaches this package through exactly one
module: **`scanner_bridge.py`** at the repo root. No other dashboard file
imports `scanner.*`. That is enforceable rather than aspirational --

    grep -rnE "^[[:space:]]*(from|import) scanner([. ]|$)" --include="*.py" . \\
        | grep -v "^./scanner/" | grep -v scanner_bridge.py \\
        | grep -v test_scanner_bridge

should stay empty, and `tests/test_scanner_bridge.py` asserts it. Drop the
`scanner_bridge.py` exclusion to see the four lines that are allowed to exist.

The `([. ]|$)` matters: without it the pattern also matches
`import scanner_bridge` and reports a false violation on every run. One import site means the scanner's
vocabulary cannot leak into eight UI modules, and anyone changing this package
has one file to check rather than a search to run.

Public surface
--------------
| Module            | Exposed                                                   |
|-------------------|-----------------------------------------------------------|
| `scanner.scanner` | `run_scan`, `scan_outcomes`, `scan_one`, `ScanOutcome`,   |
|                   | `passes_liquidity_floor`, `liquidity_check`,              |
|                   | `LiquidityCheck`, `format_table`                          |
| `scanner.storage` | `read_history`, `record_scan`, `duplicate_keys`,          |
|                   | `ScanStatus`, `Exclusion`, `history_path`                 |
| `scanner.scoring` | `score_ticker`, `TickerScore`, `ComponentScore`           |
| `scanner.config`  | read-only: `market_of`, `min_avg_turnover_for`,           |
|                   | `MIN_BARS_REQUIRED`, `WEIGHTS`, `UNIVERSE`, `STORAGE_DIR` |

**Private, and deliberately so: `scanner.data_fetcher` and
`scanner.indicators`.** Neither is needed from outside. A universe scan uses
the fetcher internally via `run_scan`; a one-off score of an arbitrary ticker
takes a frame the *caller* already has --
`score_ticker(ticker, market, frame, as_of)` accepts one, so the dashboard
passes its own rather than reaching in here for a second fetch path.

Keeping the fetcher private is what makes "a paid data source can replace
`fetch_history`'s internals" still true now that a second consumer exists.

Note on the two fetchers: both use `auto_adjust=True` daily bars from
yfinance, so the frames are equivalent today. The dashboard's has a provider
failover chain this one does not, so a frame served by a fallback provider
would be data the CLI would never have produced. `scanner_bridge` surfaces a
degraded source rather than scoring it silently.

Known wart, deferred on purpose
-------------------------------
`passes_liquidity_floor`, `liquidity_check` and `LiquidityCheck` are domain
rules living in `scanner/scanner.py`, whose docstring calls itself a CLI entry
point -- so the dashboard imports the CLI module to reach them. A
`scanner/liquidity.py` is the right home. Not done during the integration
because it changes 12 test imports and deserves its own commit.
"""

from __future__ import annotations
