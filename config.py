"""Application-wide configuration and static reference data."""

from __future__ import annotations

# Default watchlists shown in dropdowns and scanned by the screener.
# Edit these lists to change the app's coverage without touching any other file.
US_TICKERS = [
    "AAPL",
    "MSFT",
    "GOOGL",
    "AMZN",
    "NVDA",
    "META",
    "TSLA",
    "AMD",
    "NFLX",
    "AVGO",
    "CRM",
    "ADBE",
    "JPM",
    "V",
    "MA",
    "COST",
    "PEP",
    "KO",
    "XOM",
    "CVX",
    "PFE",
    "JNJ",
    "UNH",
    "HD",
    "WMT",
    "DIS",
    "INTC",
    "CSCO",
    "ORCL",
    "QCOM",
]

# Expanded TASE (Tel Aviv Stock Exchange) coverage across banks, insurance,
# real estate, tech/semis, telecom, energy and consumer. Every ticker below
# was checked live against yfinance (valid price history + fundamentals)
# before being added here -- see the ticker->name/sector mapping is fetched
# dynamically at runtime (info["longName"], info["sector"]) rather than
# hardcoded, so it always reflects Yahoo Finance's current data.
IL_TICKERS = [
    # Banks
    "POLI.TA",
    "LUMI.TA",
    "MZTF.TA",
    "DSCT.TA",
    "FIBI.TA",
    # Insurance & financial services
    "PHOE.TA",
    "MGDL.TA",
    "HARL.TA",
    "MMHD.TA",
    "CLIS.TA",
    "ISCD.TA",
    # Real estate
    "AZRG.TA",
    "MLSR.TA",
    "BIG.TA",
    "AMOT.TA",
    "ALHE.TA",
    "PTBL.TA",
    "RIT1.TA",
    "ARPT.TA",
    # Tech & semiconductors
    "NICE.TA",
    "TSEM.TA",
    "NVMI.TA",
    "CAMT.TA",
    "FORTY.TA",
    "MTRX.TA",
    "PRTC.TA",
    "ONE.TA",
    # Telecom
    "BEZQ.TA",
    "PTNR.TA",
    "CEL.TA",
    # Energy & utilities
    "DLEKG.TA",
    "OPCE.TA",
    "ENRG.TA",
    "ORA.TA",
    # Consumer & retail
    "SAE.TA",
    "STRS.TA",
    "DELG.TA",
    # Healthcare, industrials & other large caps
    "TEVA.TA",
    "ICL.TA",
    "ESLT.TA",
    "ELAL.TA",
    "SPEN.TA",
    # TA-35 constituents + names sourced from stockpilot_dashboard.html,
    # each re-verified live against yfinance on 2026-07-28 before inclusion
    # (one candidate from that source, DMRI.TA, did not resolve and was
    # deliberately left out rather than guessed at).
    "ENLT.TA",
    "TASE.TA",
    "MGOR.TA",
    "MNRT.TA",
    "NVPT.TA",
    "NWMD.TA",
    "NXSN.TA",
    "KEN.TA",
    "DORL.TA",
    "THES.TA",
]

# Best-effort, hand-verified mapping of TASE numerical security IDs to Yahoo
# tickers, so users can search by the ID printed on TASE/broker statements
# instead of only by ticker. Each entry here was confirmed against TASE's own
# security lookup (https://market.tase.co.il/en/market_data/security/<ID>) on
# 2026-07-28. Deliberately kept small: only add an entry after verifying it
# yourself on that page -- a wrong ID->ticker mapping is worse than a search
# that falls back to "not found".
IL_SECURITY_IDS: dict[str, str] = {
    "629014": "TEVA.TA",  # Teva Pharmaceutical Industries
    "604611": "LUMI.TA",  # Bank Leumi le-Israel
    "662577": "POLI.TA",  # Bank Hapoalim
    "1081124": "ESLT.TA",  # Elbit Systems
    "230011": "BEZQ.TA",  # Bezeq
    "397018": "THES.TA",  # Thirdeye Systems (עין שלישית) -- ISIN IL0003970188
}

# Hebrew company-name -> ticker, for searching TASE stocks by their local
# name instead of the Yahoo ticker. Sourced from stockpilot_dashboard.html's
# TA-35 constituent list and default watchlist, cross-checked against each
# ticker's actual yfinance longName before inclusion -- one entry from that
# source ("מנורה מבטחים החזקות" tagged to MNRT.TA) didn't match its real
# company and was corrected to point at MMHD.TA instead.
IL_HEBREW_NAMES: dict[str, str] = {
    "או.פי.סי אנרגיה": "OPCE.TA",
    "אורמת טכנולוגיות": "ORA.TA",
    "איי.סי.אל": "ICL.TA",
    "אלביט מערכות": "ESLT.TA",
    "אנלייט אנרגיה": "ENLT.TA",
    "בזק": "BEZQ.TA",
    "ביג": "BIG.TA",
    "הבינלאומי": "FIBI.TA",
    "דיסקונט": "DSCT.TA",
    "דלק קבוצה": "DLEKG.TA",
    'הבורסה לני"ע בת"א': "TASE.TA",
    "הפניקס": "PHOE.TA",
    "הראל השקעות": "HARL.TA",
    "טאואר סמיקונדקטור": "TSEM.TA",
    "טאוואר סמיקונדקטור": "TSEM.TA",
    "טבע": "TEVA.TA",
    "כלל עסקי ביטוח": "CLIS.TA",
    "בנק לאומי": "LUMI.TA",
    "מגדל ביטוח": "MGDL.TA",
    "מגה אור": "MGOR.TA",
    "מזרחי טפחות": "MZTF.TA",
    "מליסרון": "MLSR.TA",
    "מנורה מבטחים החזקות": "MMHD.TA",
    "נאוויטס פטרוליום": "NVPT.TA",
    "נובה": "NVMI.TA",
    "ניו-מד אנרגי": "NWMD.TA",
    "נייס": "NICE.TA",
    "נקסט ויז'ן": "NXSN.TA",
    "עזריאלי קבוצה": "AZRG.TA",
    "בנק הפועלים": "POLI.TA",
    "קמטק": "CAMT.TA",
    "קנון": "KEN.TA",
    "שופרסל": "SAE.TA",
    "שטראוס": "STRS.TA",
    "שפיר הנדסה": "SPEN.TA",
    "דוראל אנרגיה": "DORL.TA",
    "עין שלישית מערכות": "THES.TA",
    "עין שלישית": "THES.TA",
}

# TA-35 index constituents (per stockpilot_dashboard.html's ~May 2026
# composition), used by the Deep-Dive Analytics scanner. Every ticker here
# was re-verified live against yfinance on 2026-07-28; the source list's
# 35th member, DMRI.TA, did not resolve and was left out.
TA35_TICKERS = [
    "OPCE.TA",
    "ORA.TA",
    "ICL.TA",
    "ESLT.TA",
    "ENLT.TA",
    "BEZQ.TA",
    "BIG.TA",
    "FIBI.TA",
    "DSCT.TA",
    "DLEKG.TA",
    "TASE.TA",
    "PHOE.TA",
    "HARL.TA",
    "TSEM.TA",
    "TEVA.TA",
    "CLIS.TA",
    "LUMI.TA",
    "MGDL.TA",
    "MGOR.TA",
    "MZTF.TA",
    "MLSR.TA",
    "MNRT.TA",
    "NVPT.TA",
    "NVMI.TA",
    "NWMD.TA",
    "NICE.TA",
    "NXSN.TA",
    "AZRG.TA",
    "POLI.TA",
    "CAMT.TA",
    "KEN.TA",
    "SAE.TA",
    "STRS.TA",
    "SPEN.TA",
]

# Indices/macro instruments tracked on the Macro Overview tab.
MACRO_TICKERS = {
    "S&P 500": "^GSPC",
    "Nasdaq 100": "^NDX",
    "Dow Jones": "^DJI",
    "TA-125 (Israel)": "^TA125.TA",
    # NOTE: no caret on this one. "^TA35.TA" returns a 404 from Yahoo, which
    # made the TA-35 tile vanish from the Macro tab with no visible error.
    # "TA35.TA" resolves correctly (quoteType=INDEX, shortName "TA-35",
    # exchange TLV). The TA-125 symbol *does* take the caret -- Yahoo is
    # simply inconsistent here, so verify before changing either.
    "TA-35 (Israel)": "TA35.TA",
    "USD/ILS": "ILS=X",
    "Crude Oil WTI": "CL=F",
    "US 10Y Yield": "^TNX",
}

# Yahoo's headline RSS endpoint requires an `s=` symbol parameter -- called
# without one it answers HTTP 429 and an empty feed, which is why the Macro
# tab's sentiment section was rendering "No market news available right now".
# Querying a basket of the three major index ETFs gets broad market coverage
# from the same feed infrastructure the per-ticker news already uses.
GENERAL_NEWS_RSS = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=SPY,QQQ,DIA&region=US&lang=en-US"


def yahoo_rss_url(ticker: str) -> str:
    """Build the Yahoo Finance per-ticker headline RSS feed URL."""
    return f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"


# Screener thresholds and scoring parameters.
RSI_OVERSOLD = 30
RSI_OVERBOUGHT = 70
MOMENTUM_WINDOW_DAYS = 20
PE_CHEAP_THRESHOLD = 15
PE_RICH_THRESHOLD = 40
PEG_CHEAP_THRESHOLD = 1.0
PEG_RICH_THRESHOLD = 2.0
DEBT_TO_EQUITY_HIGH_THRESHOLD = 150.0

# Forecasting horizon (trading days).
FORECAST_HORIZON_DAYS = 30

# yfinance/RSS responses are cached for this many seconds to keep the UI snappy
# and avoid hammering Yahoo Finance with repeat requests.
CACHE_TTL_SECONDS = 60 * 15

# --- Scanner integration -------------------------------------------------
# The dashboard's own settings for talking to the `scanner/` package. Kept
# here, separate from `scanner/config.py`, because the two configs are
# deliberately NOT merged -- this file says how the dashboard uses the scanner,
# that one says how the scanner behaves.

# Run a scan automatically when the dashboard starts and no scan exists for the
# latest completed bar.
#
# Normally True: a history that only fills when someone remembers to press a
# button has holes, and a hole is indistinguishable from a day the scanner did
# not run. The cost is a blocking first render of roughly a minute, at most
# once per market per completed bar.
#
# On by default: a history that only fills when someone remembers to press a
# button has holes, and a hole is indistinguishable from a day the scanner did
# not run. The cost is a blocking first render of roughly a minute, at most
# once per market per completed bar. Set False to make the sidebar button the
# only way a scan happens.
#
# This was OFF for three commits while the guards it depends on were built, and
# what makes it safe again is that all three ends now agree on what a completed
# session is, using one predicate rather than three opinions:
#
#   * `scanner.session` holds back any bar dated today in the exchange's own
#     timezone, so a scan at any hour cannot record an unfinished session.
#   * `scanner.scanner.trading_days` drops a date on which every name in the
#     market printed zero, so the scan scores the latest TRADED session rather
#     than the latest bar.
#   * `scanner.storage` refuses to write such a session even if asked, because
#     a phantom row would squat on its `(ticker, as_of)` key and block the real
#     row forever.
#
# The middle one is what made the autorun worth restoring rather than merely
# harmless. Without it the scan scored a phantom, the write was correctly
# refused, nothing was recorded, and `is_current` could never become true --
# so the autorun would have been a minute-long no-op on every page load.
SCANNER_AUTORUN = True

# TWO liquid names per market, used only to ask "what is the latest completed
# bar?" before deciding whether a scan is needed.
#
# Asking the data rather than computing from a calendar is exact by
# construction: "the last bar the provider returns" is the scanner's own
# definition of as_of, not an approximation of it. A hand-rolled calendar would
# have to track two exchanges' holidays and their trading weeks, and would rot
# silently.
#
# WHY TWO, AND NOT ONE
# --------------------
# A probe must answer "did this market trade on date D?", and one ticker cannot:
# a zero-volume bar is ambiguous between "the exchange was shut" and "this name
# was halted". Reading it as a halt makes the scanner miss real sessions;
# reading it as a closure makes it re-scan a day it can never record. With two
# independent probes the ambiguity is resolved structurally rather than by
# guesswork -- one halted name is covered by the other, and BOTH at zero on the
# same date is itself the evidence that the exchange was shut. That is the
# group rule `scanner.storage.phantom_group_keys` applies to a whole market,
# in miniature, at the one place a single-ticker test would be wrong.
#
# Chosen on measured 6-month average turnover, not by reputation:
#   US  AAPL  14.1bn USD/day   +  NVDA  29.5bn USD/day  (the most liquid name
#         in the universe, 2x AAPL; different enough businesses that a
#         single-name halt cannot plausibly take both)
#   IL  TEVA.TA 10.5bn agorot  +  LUMI.TA 17.9bn agorot (the most liquid TASE
#         name; pharma and a bank, so no shared sector halt)
#
# The IL pair also demonstrates the mechanism working: over the last 6 months
# every one of the 24 TASE names printed zero volume on exactly the SAME 7
# days, while no US name printed zero at all. TASE zero-volume days are
# exchange-wide, which is what makes "both probes zero" a reliable signal.
#
# Per-market because the calendars genuinely differ, and because a market
# specific holiday puts the two on different dates.
SCANNER_PROBE_TICKERS: dict[str, list[str]] = {
    "US": ["AAPL", "NVDA"],
    "IL": ["TEVA.TA", "LUMI.TA"],
}

# How many missed trading days the auto-run will fill in passing.
#
# Gap-fill rides on the auto-run's EXISTING fetches rather than making a second
# pass: the scan already pulls every ticker's full frame to score the latest
# bar, and scoring one more date from that frame costs ~4.7ms against ~966ms
# for a fetch. Ten days across 57 tickers is roughly 3 seconds on top of a
# minute, which is why filling them automatically is worth it.
#
# Beyond this the gap is REPORTED, not filled. A month away would otherwise
# turn a one-minute startup into several, and the auto-run is only tolerable
# because its cost is bounded and predictable.
SCANNER_GAP_FILL_MAX_DAYS = 10

# --- Measured cross-sectional breadth baselines ---------------------------
# Produced by `python -m scanner.tools.measure_breadth`, run 2026-09-22 over
# the real 2-year history of all 57 universe tickers. Committed as evidence.
# Every figure below is pasted from that run, not hand-adjusted.
#
# PHANTOM SESSIONS ARE NOW EXCLUDED. The tool reuses
# `scanner.storage.phantom_group_keys` -- the same predicate that refuses the
# write and filters the read -- so a day on which every name in a market
# printed zero volume no longer enters the distribution. It used to: the
# previous run pooled 9 such days into the IL series, 5 of them with
# share_positive = 0.000, sitting exactly where p5 is estimated.
#
# The correction is small. Measured before committing it, only two IL
# constants moved at all, each by exactly one ticker (1/24 = 0.0417), and both
# landed inside the pooled estimate's own 95% block-bootstrap CI -- i.e. within
# the estimate's own noise. THAT IS NOT WHY IT WAS FIXED. A date the exchange
# did not open is not a trading day, so it does not belong in a distribution of
# trading-day breadth whatever its effect. Correctness, not materiality; the
# smallness only means the fix could not move live behaviour.
# See docs/baselines-2026-09.md §A.
#
# WHAT THESE ARE, AND WHY THEY ARE NOT PLAYBOOK §2's PERCENTILES
# ---------------------------------------------------------------
# PLAYBOOK §2 reports percentiles pooled across every (ticker, day)
# observation. It answers "how unusual is one reading?".
#
# These answer "how unusual is TODAY'S SHARE of positive names?" -- a different
# question, because the names are NOT independent within a day. A market-wide
# move pushes most composites the same way at once.
#
# Measured, not argued:
#   US  day-to-day sd of share-positive = 18.4%, versus 8.7% if the 33 names
#       were independent -- 2.1x wider.
#   IL  21.5% versus 10.1% at n=24 -- 2.1x wider.
#
# So a "quiet market" rule built on a binomial standard error would have been
# roughly half as wide as it should be and would have fired on ordinary days.
# Every breadth threshold must come from the percentiles below.
#
# What the pooled figures DID get right: the long-run means. Measured daily
# mean share above +1.0 is 6.9% (US) against the pooled ~1-in-15, and above
# +2.0 is 1.0% against the pooled ~1-in-118. The pooled distribution was right
# about the centre and silent about the spread.
#
# PER MARKET, NEVER POOLED -- and note this is the OPPOSITE of what
# SCANNER_COMPONENT_Z_P99 does, deliberately. A breadth figure is a
# CROSS-SECTIONAL SHARE, so its resolution is 1/n and n differs (33 vs 24):
# the two distributions differ in shape by construction, before any market
# behaviour is considered. A component z is computed PER TICKER against that
# ticker's own history and does not depend on n at all, which is why pooling
# THAT across markets is defensible. Same codebase, two different quantities,
# two different answers -- see the note on SCANNER_COMPONENT_Z_P99 below.
#
# The calendars also differ. TASE moved from a Sunday-Thursday week to
# Monday-Friday on 2026-01-05, so the two markets now share most weekdays, but
# they keep separate holiday calendars and TASE runs a shortened Friday. The
# series are still sampled on overlapping-but-different dates. The weekly
# mismatch is gone; the reason to keep the markets apart is not.
#
# SAMPLE SUPPORT: 431 US days (2024-12-31..2026-09-21) and 352 IL days
# (2025-01-30..2026-09-17). Both clear the script's 200-day bar for quoting p5
# and p95. The series start ~128 bars into the 2y window because that is the
# z-score warm-up (MIN_BARS_REQUIRED).
#
# PRECISION, AND WHY IT IS STORED HERE. `support_verdict` counts days; it never
# asks how WIDE the resulting interval is, and the two come apart. Both markets
# clear the 200-day bar and the US p5 is still known only to within about five
# tickers. So the p5/p95 CI bounds are stored beside the point estimates and the
# view states that width rather than quoting a bare percentile as if it were
# exact. See docs/baselines-2026-09.md §A.5 and §D.4.
#
# CI METHOD -- recorded so the stored bounds can be RECOMPUTED rather than taken
# on trust. A stored interval nobody can reproduce is a claim, not a measurement:
#
#   block bootstrap, 2000 rounds, seed 20260922, block length 9 for both markets.
#
#   The block length is DERIVED, not chosen: the smallest lag at which the daily
#   share-positive autocorrelation falls inside the white-noise band
#   +/-1.96/sqrt(n) and stays inside it for three consecutive lags. US n=431,
#   band +/-0.094; IL n=352, band +/-0.104; both settle at lag 9. The rule lives
#   in scanner/tools/_bootstrap.py and is fixed in the source ahead of any
#   measurement, because a block length picked after seeing which one gives a
#   comfortable interval is not a measurement either.
#
#   The previous round used block=5 -- "a trading week" -- which was reasonable
#   and was picked rather than derived. Measured both ways: it agrees on three of
#   the four stored bounds and understates the US p5 width by a full ticker (4.0
#   against 5.0). Too short a block narrows the interval, so the derived value is
#   the one stored.
#
#   Reproduce:  python -m scanner.tools.measure_breadth       (run 2026-09-22)
#
# ONLY share_positive CARRIES STORED BOUNDS. The tool prints a CI beside every p5
# and p95 it computes, components included, but only these two tails are quoted
# in the UI. Storing the other forty would double the hand-transcribed surface
# that tests/test_breadth_baselines.py exists to guard, for numbers nothing reads.
#
# METHOD NOTE: 13.2% of scored rows early in each series are "thin" composites
# formed from fewer than all four components, because the live scan renormalises
# over whatever is usable. They are INCLUDED here deliberately -- the baseline
# must describe the same quantity the live scan produces. Restricting to 4/4
# composites moves US p50 by 0.0000 and IL p50 by 0.0417, which at n=24 is
# exactly one ticker, i.e. below the resolution of the universe itself.
SCANNER_BREADTH_BASELINES: dict[str, dict[str, float]] = {
    "US": {
        "n_tickers": 33,
        "days_measured": 431,
        # Share of names with a positive composite, per day.
        "share_positive_mean": 0.456,
        "share_positive_sd": 0.184,
        "share_positive_p5": 0.152,
        "share_positive_p25": 0.333,
        "share_positive_p50": 0.455,
        "share_positive_p75": 0.576,
        "share_positive_p95": 0.788,
        # 95% block-bootstrap CI for the two tails the view quotes -- see the
        # CI METHOD note above. 5.0 and 3.0 tickers wide respectively.
        "share_positive_p5_ci_low": 0.091,
        "share_positive_p5_ci_high": 0.242,
        "share_positive_p95_ci_low": 0.727,
        "share_positive_p95_ci_high": 0.818,
        # Share of names clearing the notable composite bands, per day.
        "share_above_1_mean": 0.069,
        "share_above_1_p95": 0.182,
        "share_above_2_mean": 0.010,
        "share_above_2_p95": 0.061,
        # Share of each component's z that is negative, per day.
        "rel_volume_negative_p5": 0.152,
        "rel_volume_negative_p25": 0.455,
        "rel_volume_negative_p50": 0.636,
        "rel_volume_negative_p75": 0.788,
        "rel_volume_negative_p95": 0.939,
        "bollinger_negative_p5": 0.212,
        "bollinger_negative_p25": 0.333,
        "bollinger_negative_p50": 0.485,
        "bollinger_negative_p75": 0.606,
        "bollinger_negative_p95": 0.788,
        "atr_expansion_negative_p5": 0.061,
        "atr_expansion_negative_p25": 0.333,
        "atr_expansion_negative_p50": 0.515,
        "atr_expansion_negative_p75": 0.788,
        "atr_expansion_negative_p95": 0.970,
        "momentum_negative_p5": 0.182,
        "momentum_negative_p25": 0.394,
        "momentum_negative_p50": 0.515,
        "momentum_negative_p75": 0.636,
        "momentum_negative_p95": 0.788,
    },
    "IL": {
        "n_tickers": 24,
        "days_measured": 352,
        "share_positive_mean": 0.447,
        "share_positive_sd": 0.215,
        "share_positive_p5": 0.125,
        "share_positive_p25": 0.292,
        "share_positive_p50": 0.417,
        "share_positive_p75": 0.583,
        "share_positive_p95": 0.810,
        # 2.0 and 1.0 tickers wide. Narrower than the US in ticker terms
        # despite the smaller universe, because 1/24 is a coarser step than
        # 1/33 -- fewer distinct values for the resample to land on.
        "share_positive_p5_ci_low": 0.083,
        "share_positive_p5_ci_high": 0.167,
        "share_positive_p95_ci_low": 0.792,
        "share_positive_p95_ci_high": 0.833,
        "share_above_1_mean": 0.063,
        "share_above_1_p95": 0.208,
        "share_above_2_mean": 0.005,
        "share_above_2_p95": 0.042,
        "rel_volume_negative_p5": 0.125,
        "rel_volume_negative_p25": 0.458,
        "rel_volume_negative_p50": 0.667,
        "rel_volume_negative_p75": 0.792,
        "rel_volume_negative_p95": 1.000,
        "bollinger_negative_p5": 0.167,
        "bollinger_negative_p25": 0.312,
        "bollinger_negative_p50": 0.458,
        "bollinger_negative_p75": 0.708,
        "bollinger_negative_p95": 0.875,
        "atr_expansion_negative_p5": 0.167,
        "atr_expansion_negative_p25": 0.354,
        "atr_expansion_negative_p50": 0.583,
        "atr_expansion_negative_p75": 0.750,
        "atr_expansion_negative_p95": 0.917,
        "momentum_negative_p5": 0.167,
        "momentum_negative_p25": 0.333,
        "momentum_negative_p50": 0.500,
        "momentum_negative_p75": 0.708,
        "momentum_negative_p95": 0.875,
    },
}

# Per-component |z| tails, measured across 25,779 observations by
# `scanner/tools/measure_component_scales.py`. Recorded in `scanner/config.py`
# as a comment block only, so they are promoted to constants here for the
# market-read view rather than retyped inline at a call site.
#
# POOLED ACROSS MARKETS, which is the OPPOSITE of what
# SCANNER_BREADTH_BASELINES above does -- and the two are consistent, not
# contradictory. A component z is computed PER TICKER against that ticker's
# own trailing history, so it does not depend on the universe size at all: a
# z of +3 means the same thing whether the market has 24 names or 33. A
# breadth figure is a CROSS-SECTIONAL SHARE, so its resolution is 1/n and n
# differs between the markets, which makes those two distributions differently
# shaped by construction. Different quantities, therefore different answers to
# "may this be pooled?". See the matching note above.
#
# The quirk worth knowing (PLAYBOOK §2): rel_volume has the SMALLEST typical
# magnitude and by far the LARGEST tail -- its p90->p99 ratio is 2.9x versus
# ~1.6x for the others. Volume is usually boring and occasionally explosive, so
# a rel_volume z of +4 is far more exceptional than a +4 on any other
# component, and the view says so where it occurs.
SCANNER_COMPONENT_Z_P90: dict[str, float] = {
    "rel_volume": 1.316,
    "bollinger": 1.755,
    "atr_expansion": 1.987,
    "momentum": 1.822,
}
SCANNER_COMPONENT_Z_P99: dict[str, float] = {
    "rel_volume": 3.804,
    "bollinger": 2.765,
    "atr_expansion": 3.090,
    "momentum": 2.902,
}

# `rel_volume`'s p99 above is ONE NUMBER OVER TWO POPULATIONS, and the view says
# so rather than quoting it as a flat 1-in-100.
#
# Measured in docs/baselines-2026-09.md §C: on US quarterly expiry sessions 21.2%
# of names clear the committed p99, against 0.8% on an ordinary session -- a 26x
# gap in a figure presented as 1-in-100. On those 8 days a year it is a 1-in-5
# reading; on the other ~420 it is 1-in-125. TASE has its own recurring
# high-volume sessions, found FROM THE DATA rather than from a calendar (the
# 4th-Thursday slot before 2026-01-05, the 4th-Friday slot since), but the
# contrast there is 3.1% against 0.8% -- 4x, elevated and not transformative.
#
# Only `rel_volume` is a mixture: the three price-derived components shift by
# <= 0.009 when the same sessions are removed. Expiries are a volume event.
#
# THE SYSTEM DOES NOT KNOW WHETHER TODAY IS ONE. No expiry calendar is built or
# planned here, so the disclosure states the general fact per market and never
# claims anything about the session in front of the reader. Deciding today's
# status would need the calendar this deliberately avoids.
SCANNER_VOLUME_TAIL_MIXTURE: dict[str, dict[str, float]] = {
    "US": {"structural_share": 0.212, "ordinary_share": 0.008, "ratio": 26.0},
    "IL": {"structural_share": 0.031, "ordinary_share": 0.008, "ratio": 4.0},
}

# The TASE Friday effect, measured in docs/rel-volume-2026-09.md §1.
#
# TASE moved to a Monday-Friday week on 2026-01-05 with a SHORTENED Friday
# session. `relative_volume` divides each session's volume by a flat 20-session
# trailing mean, most of which are full-length, so a structurally shorter
# session scores as low participation -- on the most heavily weighted component
# (0.35). IL Friday market-wide median z is -0.500 against -0.074 for
# Monday-Thursday, and 75.8% of Fridays come out negative.
#
# NO CORRECTION IS APPLIED, and the reason is the drift rather than difficulty.
# The Friday session is not a stable fraction of a normal one: Friday volume as
# a share of that month's Monday-Thursday average has fallen monotonically from
# 0.743 in 2026-01 to 0.531 in 2026-09. A shortened session explains a level,
# not a nine-month slide. So a static factor is wrong within months, and a
# trailing factor chases a moving target -- measured directly, the residual gap
# WIDENS as the estimation window lengthens. With 33 Fridays in existence there
# is no window that is both responsive and stable, and both candidate fixes
# were built and failed their stated criteria (one of them by moving the US,
# which has no Friday effect to correct).
#
# So the view DISCLOSES it instead, and only on a Friday -- unlike the expiry
# mixture above, the weekday of a scan's as_of is something the system actually
# knows. The re-entry condition for revisiting the fix is printed by
# `python -m scanner.tools.measure_breadth` on every run, so it cannot be
# forgotten in a document.
#
# Measured 2026-09-22 over 2026-01-05..2026-09-17, 33 Friday sessions, 24
# tickers. Reproduce: python -m scanner.tools.measure_breadth (IL FRIDAY EFFECT).
# How complete the Screener's fundamental inputs actually are, per market.
# Measured in docs/screener-2026-09.md §1.5.
#
# WHY THIS IS IN THE UI AT ALL. `screener.score_fundamentals` gives a missing
# input nothing and leaves the score at its running value, so an absent field
# drifts a name toward the 50 baseline. With "Both" as the default market, two
# markets scored on materially different evidence are sorted into one ranked
# table -- and `pegRatio` is present for every US name and almost no Israeli
# one, which is the whole asymmetry in one field.
#
# AND WHY THE SECOND HALF MATTERS AS MUCH AS THE FIRST. I expected the gap to
# push Israeli names down the ranking, and measured it rather than asserting
# it. IT DOES NOT: mean Upside 61.1 IL against 59.1 US, and 25.0% of Israeli
# names reach the pooled top 20 against 23.3% of US ones. `pegRatio` is
# asymmetric -- +8 when cheap, -5 when rich -- and most US values sit in the
# rich band, so an absent PEG dodges a penalty about as often as it forgoes a
# bonus. Stating the coverage gap WITHOUT this would imply a directional bias
# the data does not show, which would be its own false claim.
#
# Measured 2026-09-22 over the full 82-name screener universe via
# yfinance `.info`. Re-measure by counting non-None values of trailingPE,
# pegRatio, debtToEquity and revenueGrowth across US_TICKERS and IL_TICKERS.
SCREENER_FUNDAMENTAL_COVERAGE: dict[str, dict[str, float]] = {
    "US": {
        "n_tickers": 30,
        "all_four_present": 0.933,
        "peg_present": 1.000,
        "mean_inputs_present": 2.93,
        "top20_share": 0.233,
        "mean_upside": 59.06,
    },
    "IL": {
        "n_tickers": 52,
        "all_four_present": 0.096,
        "peg_present": 0.096,
        "mean_inputs_present": 1.94,
        "top20_share": 0.250,
        "mean_upside": 61.14,
    },
}

SCANNER_IL_FRIDAY_EFFECT: dict[str, float] = {
    "sessions": 33,
    "median_z": -0.500,
    "share_negative": 0.758,
    "ratio_first_month": 0.743,
    "ratio_latest_month": 0.531,
    "months_measured": 9,
}

# Thread-pool width for bulk multi-ticker scans (screener, TA-35 scanner).
# That work is entirely network-bound -- roughly 760ms per ticker, split
# between price history and fundamentals -- so a sequential pass over ~80
# tickers took just over a minute. A small pool cuts it to about a fifth.
# Deliberately modest: Yahoo Finance is an unofficial endpoint with no SLA,
# and pushing concurrency higher risks rate-limit failures that would
# silently drop tickers from the results rather than erroring loudly.
MAX_FETCH_WORKERS = 6
