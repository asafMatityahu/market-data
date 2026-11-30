# market-data

The data pipe for Asaf's daily market brief. Public on purpose: it holds market
prices and the scanner's output, **no personal data** (no watchlist, no notes,
no accounts).

## What runs where

| where | what |
|---|---|
| GitHub Actions, every morning (04:20, 05:20 and 05:50 UTC) | `pipeline/daily_scan.py`: fetches 57 tickers and 11 indices from Yahoo Finance, runs the original `investment_monitor` scanner unchanged (`formula_version` 2338e5a0) and appends to `data/scan_history.csv`; then `pipeline/fundamentals.py` (company figures, rolling weekly) and `pipeline/lookup.py` (a stock card for every searchable name) |
| GitHub Actions, weekdays 10:10, 11:10, 17:10, 18:10 UTC | `pipeline/catch_up.py` (runs the daily scan if GitHub skipped it), `pipeline/intraday_snapshot.py` (prices during the trading day; never scored) and the next slice of `pipeline/fundamentals.py` |
| Claude, 08:40 daily and 13:40 / 20:40 on weekdays (Israel time) | reads this repo, runs `brief/build_brief.py` (the original Market Read logic plus trend statistics and stock cards), writes an edition, keeps 7 days of editions (`brief/editions.py`) and republishes the dashboard |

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
| `lookup/stockcard.py` | one stock's analysis card: the old single-stock page (RSI, moving averages, volatility, support/resistance, valuation) minus what was measured useless |
| `lookup/deep_dive.py` | the old Deep-Dive engine's 11 conditions, copied from `investment_monitor` |
| `pipeline/universe.py`, `lookup/seed_universe.json`, `data/lookup_extra.txt` | the searchable names: the scanner's 57, the old dashboard's lists, the S&P 500 and Nasdaq-100 (Wikipedia, weekly), and any symbol added to `data/lookup_extra.txt` |
| `data/lookup.json` | the search data the dashboard opens |
| `data/fundamentals.json` | company figures (EPS, shares, revenue, sector); ratios are computed from them with TASE agorot converted |
| `data/intraday.json` | the latest intraday snapshot |
| `brief/editions.py` | the dashboard's edition history: adds an edition, keeps today and the previous 7 days |

## Rules carried over from investment_monitor

- `scan_history.csv` is append-only. Rows are never edited or deleted.
- A score describes how unusual a stock is relative to its own recent past. It
  is not a forecast and not advice. Whether a high score predicts anything has
  not been measured.
