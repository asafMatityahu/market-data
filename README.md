# market-data

The data pipe for Asaf's daily market brief. Public on purpose: it holds market
prices and the scanner's output, **no personal data** (no watchlist, no notes,
no accounts).

## What runs where

| where | what |
|---|---|
| GitHub Actions, every morning (04:20 and 05:20 UTC) | `pipeline/daily_scan.py`: fetches 57 tickers and 9 indices from Yahoo Finance, runs the original `investment_monitor` scanner unchanged (`formula_version` 2338e5a0), appends to `data/scan_history.csv`, and commits the data |
| Claude, every morning | reads this repo, runs `brief/build_brief.py` (the original Market Read logic), writes the analysis and updates the dashboard |

## Files

| path | what it is |
|---|---|
| `scanner/` | the scanner package from `investment_monitor`, copied verbatim |
| `brief/config.py`, `brief/market_read.py` | the dashboard's measured baselines and Market Read logic, verbatim |
| `brief/build_brief.py` | turns `data/` into the dashboard's `latest.json` |
| `pipeline/daily_scan.py` | the nightly scan |
| `data/scan_history.csv` | append-only scan history. Rows up to 2026-11-09 were written by the PC (sha256 a5951fb3…f357 when copied); later rows by this workflow |
| `data/prices_universe.csv`, `data/prices_indices.csv` | the prices the scan fetched, for charts |
| `data/meta.json` | what the last run did, including any fetch failures |

## Rules carried over from investment_monitor

- `scan_history.csv` is append-only. Rows are never edited or deleted.
- A score describes how unusual a stock is relative to its own recent past. It
  is not a forecast and not advice. Whether a high score predicts anything has
  not been measured.
