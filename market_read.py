"""Rule-based reading of a whole scan: the picture across the rows, not down them.

A ranked table answers "which name is most unusual?". This answers "what does
the day look like?" -- breadth, per-market regime, whether a top name is driven
by one component or four, and where the score is being misread.

STILL NOT A TABLE TO RANK, including the drill-down
----------------------------------------------------
`ticker_read` describes up to three names the reader chose. It does not sort
them, does not select them, and has no default selection -- a pre-selected set
of "interesting" names would be a ranking arrived at by another route, which is
the one thing this view is not. It reuses the market-wide judgements
(`name_structure`, `_il_friday`, the `scan_stale` comparison) rather than
restating them, so a name's description here cannot disagree with the same
name's description in the section above.

It lives here rather than on Deep-Dive Analytics for a structural reason. That
tab runs a different engine: its ranked table and its lower panel are both
`deep_dive_analytics`, scoring 0-100 from 11 technical signals, and its framing
warning is written about that score. A scanner-composite panel there would be a
third unreconciled number for the same ticker on one screen, under a caveat
describing one of the others. Here the engine, the baselines and the framing are
already the right ones. See docs/u3-2026-10.md.

No model and no API. Every sentence is produced by the same branch that
computed its condition, exactly as `advisory._build_thesis` and the
per-component sentence generation in `advisory.py` do, so the prose and the
numbers cannot disagree. If a sentence says "most of the market", the code
counted.

THE SHARED OBSERVATION CONTRACT
-------------------------------
`Observation` is deliberately the shared shape for every rule-based narrative
view over scanner data, not a private detail of this module. U3 imports it
from here rather than defining a parallel one.

The split it enforces: a detector computes numbers and names a template; it
never builds a sentence. Rendering maps `key` to a translated template and
interpolates `values`. So English and Hebrew interpolate the *same computed
figures* and cannot drift into describing different thresholds -- the failure
mode that two independently-worded string tables invite. The precedent here is
`cross_check.Reconciliation`, which is the same key-to-message map one enum
wide.

MOVEMENT IS A SECOND KIND OF READING, AND IT HAS ITS OWN RULE
--------------------------------------------------------------
`movement_read` compares two sessions rather than describing one, so it is the
one function here that must NOT be handed `latest_per_market`'s output. Its
rule is the `formula_version` cohort: a movement is computed only between rows
carrying the same non-empty digest, the join key is `(ticker,
formula_version)` so a boundary cannot be crossed by forgetting a check, and
the boundary is *displayed* rather than skipped -- silence there would be
indistinguishable from "nothing moved". It reports the composite change as the
headline and rank only beside it, because rank was measured to be the least
stable of the three candidate readings. `docs/u5-movement-2026-10.md` is the
measurement.

CALIBRATION
-----------
Every threshold comes from `config.SCANNER_BREADTH_BASELINES`, measured per
market by `scanner/tools/measure_breadth.py`. Nothing here invents a cutoff.
`movement_read` has **no** threshold at all: 138 paired observations written by
two scan runs cannot support one, and the section says so with the count rather
than going quiet.

Placement is reported as a percentile, not only a label: "33% positive, around
the 25th percentile" is calibratable, "quiet" is a word someone chose.

Banding is by RANGE, never by equality against a stored constant. The stored
p25 for the US is 0.333 while a real 11-of-33 day is 0.3333..., so
`share <= p25` is False by rounding and the day lands in the wrong bucket.
`place_against` is the single helper every detector uses, so no detector
writes that comparison itself.

RE-RUN THESE DETECTORS AGAINST A LIVE SCAN AFTER ANY CHANGE
------------------------------------------------------------
Not a nicety. The characteristic failure here is not a crash or a wrong
number -- it is a detector that is silently **looking in the wrong place**,
and that is invisible to a test derived from the specification, because such a
test constructs exactly the input the detector was written to find.

Both defects found in the first build were of that shape, and both survived a
full spec-derived suite:

* `_direction_mismatches` originally examined only the top `TOP_N` names. The
  clearest real case in the live scan -- ADBE, positive composite on a
  decline -- sat at rank 6 and was invisible. Every unit test passed, because
  each one placed its mismatch inside the top 5. A warning that fires only for
  names that happen to rank highly is not a warning.
* `_top_names` described negative-composite names under a heading about the
  names at the top. On a day when an entire market was below its own baseline
  it reported two TASE names at -0.343 and -0.528 as though they were
  notable, inverting the section's meaning. No constructed test noticed,
  because none of them built an all-negative market.

So after touching anything in this module, render it against a real scan and
read the output as a person would -- the tests confirm the arithmetic, not
that the detector is pointed at the right rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from itertools import pairwise

import pandas as pd

from config import (
    SCANNER_BREADTH_BASELINES,
    SCANNER_COMPONENT_Z_P99,
    SCANNER_IL_FRIDAY_EFFECT,
    SCANNER_VOLUME_TAIL_MIXTURE,
)

COMPONENTS: tuple[str, ...] = ("rel_volume", "bollinger", "atr_expansion", "momentum")
MARKETS: tuple[str, ...] = ("US", "IL")

# How many top-ranked names get the per-name treatment. Small on purpose: this
# view is a read of the market, and a per-name paragraph for all 57 would bury
# the market-wide observations that only this view provides.
TOP_N = 5

# A component contributing at least this share of the total absolute weighted
# contribution counts as "driving" the composite.
#
# The one threshold here that needs no measurement: "one component is more than
# half the total contribution" is a fact about the row's own arithmetic, not a
# claim about the market.
CONCENTRATION_SHARE = 0.5

# The percentile ladder every breadth placement is measured against.
_LADDER: tuple[tuple[int, str], ...] = ((5, "p5"), (25, "p25"), (50, "p50"), (75, "p75"), (95, "p95"))


class Section(str, Enum):
    """Rendering group. Order here is the order on screen."""

    STATUS = "status"
    BREADTH = "breadth"
    CONTRAST = "contrast"
    COMPONENTS = "components"
    NAMES = "names"
    DRILLDOWN = "drilldown"
    MOVEMENT = "movement"
    FRAMING = "framing"


@dataclass(frozen=True)
class Observation:
    """One computed statement: a template key plus the numbers behind it.

    THE SHARED CONTRACT -- see the module docstring. U3 imports this rather
    than defining its own.

    `key` selects a translated template. `values` carries every number the
    template interpolates. A detector never formats a sentence, so the two
    languages cannot describe different thresholds.
    """

    key: str
    section: Section
    values: dict[str, object] = field(default_factory=dict)
    market: str = ""


@dataclass(frozen=True)
class Placement:
    """Where a measured value sits in its measured baseline distribution."""

    value: float
    percentile: float  # interpolated, clamped to [0, 100]
    band: str  # "below p5", "p25-p50", "above p95", ...

    @property
    def is_low_extreme(self) -> bool:
        return self.percentile < 5.0

    @property
    def is_high_extreme(self) -> bool:
        return self.percentile > 95.0


def place_against(value: float, stats: dict[str, float], prefix: str) -> Placement:
    """Locate `value` on a measured percentile ladder. Range comparisons only.

    The single helper every detector uses, so the rounded-constant boundary bug
    is fixed in one place rather than re-risked at each call site: a stored p25
    of 0.333 must not exclude a real 0.3333... day from the p25-p50 band.

    The percentile is linearly interpolated between the two bracketing rungs --
    an estimate, but a computed one, and far more useful than a bare label.
    Outside the measured ladder it is clamped, because the measurement cannot
    resolve beyond p5/p95.
    """
    # (percentile, label, measured value) for each rung, ascending.
    rungs = [(pct, label, stats[f"{prefix}_{label}"]) for pct, label in _LADDER]

    first_pct, first_label, first_value = rungs[0]
    if value < first_value:
        return Placement(value=value, percentile=max(0.0, first_pct - 1.0), band=f"below {first_label}")

    last_pct, last_label, last_value = rungs[-1]
    if value >= last_value:
        return Placement(value=value, percentile=min(100.0, last_pct + 1.0), band=f"above {last_label}")

    for lower, upper in pairwise(rungs):
        lower_pct, lower_label, lower_value = lower
        upper_pct, upper_label, upper_value = upper
        # `lower <= value < upper`: a half-open range, which is what stops a
        # real 0.3333 from being excluded by a stored 0.333.
        if lower_value <= value < upper_value:
            span = upper_value - lower_value
            fraction = (value - lower_value) / span if span else 0.0
            return Placement(
                value=value,
                percentile=lower_pct + fraction * (upper_pct - lower_pct),
                band=f"{lower_label}-{upper_label}",
            )

    # Unreachable given the guards above; returned rather than raised so a
    # narrative view can never take down the page.
    return Placement(value=value, percentile=50.0, band="unknown")


def latest_per_market(history: pd.DataFrame) -> pd.DataFrame:
    """Each market's most recent `as_of` only -- one scan per market.

    Why this exists
    ---------------
    `build_market_read` is documented as taking one scan's scored rows, and its
    only caller handed it every row on file. Pooled across dates, every figure
    in this module is wrong in a way that reads as plausible: breadth counts a
    name once per date, the contrast compares multi-day aggregates, and the
    header reported 138 tickers against a 57-name universe.

    PER MARKET, NOT GLOBALLY, and that distinction is the whole design. A
    single global `max(as_of)` would empty the market that happens to be a day
    behind -- a market-specific holiday, since TASE moved to a Monday-Friday
    week on 2026-01-05 and the structural weekly mismatch is gone. An emptied
    market takes the `rows.empty` branch in `_status`, which skips the
    staleness check and reports `market_missing` instead: a scan that DID run,
    described as absent, and a warning made unreachable by a filter. Per-market
    narrowing cannot do that, because a market is only ever narrowed to rows it
    actually has.

    This needs no calendar and no holiday logic. It is "take the latest rows",
    applied once per market instead of once globally.

    Rows with no `as_of` cannot belong to a latest scan and are dropped. Under
    `storage.read_history` they arrive already free of phantom sessions, so
    each market's latest `as_of` is its latest REAL trading day rather than a
    carried-forward placeholder.
    """
    if history.empty or "as_of" not in history.columns:
        return history

    dated = history[history["as_of"].notna()]
    if dated.empty:
        return dated

    latest = dated.groupby("market", observed=True)["as_of"].transform("max")
    return dated[dated["as_of"] == latest]


def _market_dates(history: pd.DataFrame) -> dict[str, pd.Timestamp]:
    """Each market's `as_of`, for markets present. One entry per market."""
    if history.empty:
        return {}
    dates: dict[str, pd.Timestamp] = {}
    for market in MARKETS:
        rows = history[history["market"] == market]
        if not rows.empty and rows["as_of"].notna().any():
            dates[market] = rows["as_of"].max()
    return dates


def _weighted_contributions(row: pd.Series) -> dict[str, float]:
    """Each component's signed contribution to the composite, as scoring forms it."""
    return {
        name: float(row[f"{name}_z"]) * float(row[f"{name}_weight"])
        for name in COMPONENTS
        if pd.notna(row.get(f"{name}_z")) and pd.notna(row.get(f"{name}_weight"))
    }


# --- detectors -------------------------------------------------------------
# Each returns Observations for the condition it computed. None of them format
# text; all of them count.


def _status(history: pd.DataFrame, latest_bars: dict[str, pd.Timestamp] | None) -> list[Observation]:
    out: list[Observation] = []
    if history.empty:
        return [Observation("no_scan", Section.STATUS)]

    # `dates` carries one entry per market present, so the header can state
    # both when a holiday puts them a day apart and collapse to one when they
    # agree -- which is the ordinary case. `tickers` stays GLOBAL: it is the
    # number of names actually described below, not a per-market figure.
    dates = _market_dates(history)
    out.append(
        Observation(
            "scan_date",
            Section.STATUS,
            {
                "date": history["as_of"].max(),
                "dates": dates,
                "tickers": len(history),
                # Per market as well as in total. The line says "covering N
                # tickers" and a reader has no way to see how N splits -- nor
                # that this universe differs from the Screener's. Counted from
                # the frame, and stated without reference to that other one.
                "per_market": {m: int((history["market"] == m).sum()) for m in MARKETS},
            },
        )
    )

    for market in MARKETS:
        if history[history["market"] == market].empty:
            out.append(Observation("market_missing", Section.STATUS, market=market))

    for market, latest in (latest_bars or {}).items():
        rows = history[history["market"] == market]
        if latest is None or rows.empty:
            continue
        market_as_of = rows["as_of"].max()
        if pd.notna(market_as_of) and market_as_of < latest:
            out.append(
                Observation(
                    "scan_stale",
                    Section.STATUS,
                    {"scanned": market_as_of, "latest": latest},
                    market=market,
                )
            )
    return out


def tail_precision(stats: dict[str, float], tail: str) -> dict[str, float]:
    """How well a stored tail percentile is actually known, in tickers.

    `support_verdict` clears both markets at 200+ days and says nothing about
    interval width; the US p5 is known to within five names. A detector that
    reports "below the 5th percentile" without that width is stating a rank
    the measurement cannot resolve.

    Returned in TICKERS as well as in share, because a width of 0.151 is not a
    quantity anyone can picture and "five names out of 33" is the same number
    in the unit the universe is counted in. Computed here rather than in the
    UI: the Observation contract puts every number on the detector's side.
    """
    low = stats[f"share_positive_{tail}_ci_low"]
    high = stats[f"share_positive_{tail}_ci_high"]
    return {
        "ci_low": low,
        "ci_high": high,
        "ci_tickers": (high - low) * stats["n_tickers"],
    }


def _breadth(rows: pd.DataFrame, market: str) -> list[Observation]:
    stats = SCANNER_BREADTH_BASELINES[market]
    composites = rows["composite"].dropna()
    if composites.empty:
        return []

    total = len(composites)
    positive = int((composites > 0).sum())
    share = positive / total
    placement = place_against(share, stats, "share_positive")

    out = [
        Observation(
            "breadth",
            Section.BREADTH,
            {
                "positive": positive,
                "total": total,
                "share": share,
                "percentile": placement.percentile,
                "band": placement.band,
                "baseline_median": stats["share_positive_p50"],
            },
            market=market,
        )
    ]

    if placement.is_low_extreme:
        out.append(
            Observation(
                "breadth_extreme_low",
                Section.BREADTH,
                {
                    "share": share,
                    "p5": stats["share_positive_p5"],
                    "days": stats["days_measured"],
                    **tail_precision(stats, "p5"),
                },
                market=market,
            )
        )
    elif placement.is_high_extreme:
        out.append(
            Observation(
                "breadth_extreme_high",
                Section.BREADTH,
                {
                    "share": share,
                    "p95": stats["share_positive_p95"],
                    "days": stats["days_measured"],
                    **tail_precision(stats, "p95"),
                },
                market=market,
            )
        )

    above_1 = int((composites > 1.0).sum())
    out.append(
        Observation(
            "band_above_1",
            Section.BREADTH,
            {
                "count": above_1,
                "total": total,
                "expected": stats["share_above_1_mean"] * total,
            },
            market=market,
        )
    )

    above_2 = int((composites > 2.0).sum())
    if above_2:
        out.append(
            Observation(
                "band_above_2",
                Section.BREADTH,
                {"count": above_2, "total": total, "expected": stats["share_above_2_mean"] * total},
                market=market,
            )
        )
    return out


def _contrast(history: pd.DataFrame) -> list[Observation]:
    """US versus IL, stated only when the gap outruns day-to-day variation.

    Never blended. The two markets can sit in completely different regimes on
    the same day, and that is often the single most useful observation -- but
    with n=33 and n=24 the daily share is noisy, so a gap is only called a
    contrast when it exceeds the combined measured spread. Otherwise both
    placements are reported and no comparison is asserted.

    STILL EMITTED WHEN THE TWO DATES DIFFER, with both dates carried in the
    values so the renderer can say so. The markets now share a Monday-Friday
    week, so a difference means a market-specific holiday -- a handful of days
    a year, and often the very reason the two diverged.

    Going silent on those days was the alternative and is worse. This detector
    otherwise ALWAYS emits one of `markets_diverge` / `markets_similar`, so a
    third silent state would make "compared them, they are alike"
    indistinguishable from "declined to compare", and the reader could not tell
    which. The comparison is genuinely weaker across a one-day offset, so the
    renderer states that rather than hiding it.

    The threshold survives the offset on its own terms: `combined_sd` is built
    from the two measured DAY-TO-DAY spreads, so it already tolerates a full
    standard deviation of movement on each side and assumes nothing about the
    dates matching.
    """
    dates = _market_dates(history)
    shares: dict[str, tuple[float, Placement]] = {}
    for market in MARKETS:
        rows = history[history["market"] == market]
        composites = rows["composite"].dropna()
        if composites.empty:
            return []
        share = float((composites > 0).mean())
        shares[market] = (share, place_against(share, SCANNER_BREADTH_BASELINES[market], "share_positive"))

    us_share, us_place = shares["US"]
    il_share, il_place = shares["IL"]
    gap = abs(us_share - il_share)

    # Combined day-to-day spread of the two measured series. Both sds are the
    # real, correlated ones -- not a binomial estimate, which measurement
    # showed is roughly half the true width.
    combined_sd = (
        SCANNER_BREADTH_BASELINES["US"]["share_positive_sd"] ** 2
        + SCANNER_BREADTH_BASELINES["IL"]["share_positive_sd"] ** 2
    ) ** 0.5

    values = {
        "us_share": us_share,
        "il_share": il_share,
        "gap": gap,
        "threshold": combined_sd,
        "us_percentile": us_place.percentile,
        "il_percentile": il_place.percentile,
        "us_as_of": dates.get("US"),
        "il_as_of": dates.get("IL"),
    }
    key = "markets_diverge" if gap > combined_sd else "markets_similar"
    return [Observation(key, Section.CONTRAST, values)]


def _components(rows: pd.DataFrame, market: str) -> list[Observation]:
    """A component one-sided across a whole market, against its own baseline."""
    stats = SCANNER_BREADTH_BASELINES[market]
    out: list[Observation] = []

    for name in COMPONENTS:
        values = rows[f"{name}_z"].dropna()
        if values.empty:
            continue
        share_negative = float((values < 0).mean())
        placement = place_against(share_negative, stats, f"{name}_negative")

        if placement.is_high_extreme or placement.is_low_extreme:
            out.append(
                Observation(
                    "component_one_sided",
                    Section.COMPONENTS,
                    {
                        "component": name,
                        "share_negative": share_negative,
                        "count": int((values < 0).sum()),
                        "total": len(values),
                        "percentile": placement.percentile,
                        "median_z": float(values.median()),
                        "baseline_median": stats[f"{name}_negative_p50"],
                        "direction": "negative" if placement.is_high_extreme else "positive",
                    },
                    market=market,
                )
            )
    return out


def bearish_components(row: pd.Series) -> dict[str, float]:
    """The direction-carrying components that are negative on one row.

    Lifted verbatim out of `_direction_mismatches`' loop so the per-ticker
    drill-down can ask the same question of one name without a second
    implementation of the judgement. `_direction_mismatches` calls it in that
    same loop; its test class covers this code unchanged.

    Only `bollinger` and `momentum`: those two carry direction. `rel_volume`
    and `atr_expansion` are magnitudes -- heavy trading and a widening range
    are neither bullish nor bearish -- so a negative reading on them is not a
    mismatch with anything.

    NOTE the caller decides what to say about these numbers. The market-wide
    detector labels them, because it is compressing dozens of names into one
    sentence. The drill-down shows the values instead: measured, the label
    fires on 45.3% of positive-composite names and a third of those are below
    |z| 0.50, so on a single name it reads as a verdict the number does not
    support. See docs/u3-2026-10.md section 4.
    """
    return {
        name: float(row[f"{name}_z"])
        for name in ("bollinger", "momentum")
        if pd.notna(row.get(f"{name}_z")) and float(row[f"{name}_z"]) < 0
    }


def _direction_mismatches(rows: pd.DataFrame, market: str) -> list[Observation]:
    """Positive composites that are actually bearish behaviour.

    Scanned across EVERY positive-composite name, not just the top few. This is
    the single easiest misreading of the whole system -- the composite measures
    unusualness, never direction -- and the first version of this detector only
    looked at the top 5, which silently skipped the clearest real example in
    the current scan (ADBE at rank 6: rel_volume +3.25 against bollinger -1.66
    and momentum -1.48). A warning that only fires for names that happen to
    rank highly is not a warning.

    Reported as a market-wide count plus the largest few, so the section stays
    readable when many names qualify.
    """
    positive = rows[rows["composite"] > 0].sort_values("composite", ascending=False)
    if positive.empty:
        return []

    flagged: list[dict[str, object]] = []
    for _, row in positive.iterrows():
        bearish = bearish_components(row)
        if bearish:
            flagged.append(
                {
                    "ticker": row["ticker"],
                    "composite": float(row["composite"]),
                    "bearish": bearish,
                }
            )

    if not flagged:
        return []

    return [
        Observation(
            "direction_mismatch",
            Section.NAMES,
            {
                "count": len(flagged),
                "total_positive": len(positive),
                "examples": flagged[:3],
            },
            market=market,
        )
    ]


def name_structure(
    row: pd.Series, market: str, rank: int, section: Section = Section.NAMES
) -> list[Observation]:
    """What one scored row's composite is made of. The per-row core.

    Lifted verbatim out of `_top_names`' loop. Everything here is a property of
    a SINGLE row -- the weighted contributions, which component leads, whether
    one of them carries more than half the score, whether they all agree, and
    whether relative volume is past its own 99th percentile. None of it needs
    the rest of the market.

    `_top_names` keeps what genuinely is market-wide: dropping unscored rows,
    restricting to positive composites, sorting, emitting `no_positive_names`
    when there is no top to describe, slicing to `TOP_N`, and supplying `rank`.

    `rank` is required rather than optional on purpose. A rank-free variant
    would need its own templates in both languages -- a second wording of one
    judgement, which is the failure the Observation contract exists to prevent.
    Every caller has the market's rows for that `as_of` and can compute it with
    the same sort used here.

    `section` lets the drill-down place the same observations under its own
    heading without duplicating a key.
    """
    out: list[Observation] = []
    contributions = _weighted_contributions(row)
    if not contributions:
        return out
    composite = float(row["composite"])
    total_absolute = sum(abs(value) for value in contributions.values())
    if not total_absolute:
        return out

    leader, leader_value = max(contributions.items(), key=lambda item: abs(item[1]))
    leader_share = abs(leader_value) / total_absolute

    base = {
        "ticker": row["ticker"],
        "rank": rank,
        "composite": composite,
        "leader": leader,
        "leader_share": leader_share,
        "leader_z": float(row[f"{leader}_z"]),
    }

    if leader_share >= CONCENTRATION_SHARE:
        out.append(Observation("name_concentrated", section, dict(base), market=market))
    elif len({value > 0 for value in contributions.values()}) == 1:
        out.append(
            Observation(
                "name_broad_agreement",
                section,
                {**base, "components": len(contributions)},
                market=market,
            )
        )

    # Direction mismatch is NOT checked here -- see `_direction_mismatches`,
    # which scans every positive-composite name rather than only these few.
    rel_volume_z = row.get("rel_volume_z")
    if pd.notna(rel_volume_z) and abs(float(rel_volume_z)) > SCANNER_COMPONENT_Z_P99["rel_volume"]:
        # The p99 is pooled over two populations -- see
        # SCANNER_VOLUME_TAIL_MIXTURE. The rates travel with the
        # observation so the sentence can disclose the mixture without
        # claiming this session belongs to either one: the system has no
        # expiry calendar and cannot tell.
        mixture = SCANNER_VOLUME_TAIL_MIXTURE.get(market, {})
        out.append(
            Observation(
                "name_volume_tail",
                section,
                {
                    **base,
                    "z": float(rel_volume_z),
                    "p99": SCANNER_COMPONENT_Z_P99["rel_volume"],
                    "structural_share": mixture.get("structural_share"),
                    "ordinary_share": mixture.get("ordinary_share"),
                },
                market=market,
            )
        )
    return out


def _top_names(rows: pd.DataFrame, market: str) -> list[Observation]:
    """Per-name structure for the highest-scoring names in one market.

    Restricted to POSITIVE composites. In a market where every name is
    negative there is no "top": describing the least-negative names as though
    they were notable would invert the meaning of the section, and the first
    version of this did exactly that -- it reported two TASE names at -0.343
    and -0.528 under a heading about the names at the top, on a day when the
    whole market was below its own baseline.
    """
    out: list[Observation] = []
    scored = rows.dropna(subset=["composite"])
    ranked = scored[scored["composite"] > 0].sort_values("composite", ascending=False)

    if ranked.empty:
        return [
            Observation(
                "no_positive_names",
                Section.NAMES,
                {"total": len(scored), "best": float(scored["composite"].max())},
                market=market,
            )
        ]

    for rank, (_, row) in enumerate(ranked.head(TOP_N).iterrows(), start=1):
        out.extend(name_structure(row, market, rank))
    return out


FRIDAY = 4


def _il_friday(rows: pd.DataFrame, market: str) -> list[Observation]:
    """The TASE Friday caveat -- ONLY on a Friday, and only for IL.

    THE DIFFERENCE FROM THE EXPIRY DISCLOSURE, and the reason this one is
    conditional: the system cannot know whether a session was a quarterly
    expiry, so `name_volume_tail` has to state a standing fact on every day it
    fires. It CAN know the weekday of a scan's `as_of` -- that is a property of
    a date, not a claim about the market -- so this fires on exactly the
    sessions it describes and is silent on the other four days.

    A caveat that appears every day is one a reader learns to skip. A caveat
    that appears on the day it applies is information.

    Every number comes from `config.SCANNER_IL_FRIDAY_EFFECT`, measured. The
    detector supplies figures and a key; it does not decide wording.
    """
    if market != "IL" or rows.empty:
        return []

    as_of = rows["as_of"].max()
    if pd.isna(as_of) or pd.Timestamp(as_of).dayofweek != FRIDAY:
        return []

    stats = SCANNER_IL_FRIDAY_EFFECT
    return [
        Observation(
            "il_friday_session",
            Section.COMPONENTS,
            {
                "as_of": as_of,
                "median_z": stats["median_z"],
                "share_negative": stats["share_negative"],
                "sessions": stats["sessions"],
                "ratio_first": stats["ratio_first_month"],
                "ratio_latest": stats["ratio_latest_month"],
                "months": stats["months_measured"],
            },
            market=market,
        )
    ]


# How many names the drill-down will describe at once. Three fits in columns
# and keeps each block readable; more would turn a drill-down into a table.
DRILLDOWN_MAX = 3


def scanned_names(history: pd.DataFrame) -> dict[str, list[str]]:
    """Tickers present in the latest scan of each market, sorted.

    This is what the drill-down's picker offers, and it is the reason the
    out-of-universe problem does not exist here: a name absent from the scan is
    absent from the list, so there is nothing to explain and no reason to score
    anything on demand. `scanner_bridge.score_one` enforces no liquidity floor
    and takes `frame.index[-1]` without a completed-bar check, so a number from
    it would be one the scan would never have produced.
    """
    narrowed = latest_per_market(history)
    scored = narrowed[narrowed["composite"].notna()]
    return {market: sorted(scored[scored["market"] == market]["ticker"].astype(str)) for market in MARKETS}


def ticker_read(history: pd.DataFrame, ticker: str) -> list[Observation]:
    """Every observation one chosen name supports. The U3 drill-down.

    A DRILL-DOWN, NOT A RANKING. It describes names the reader picked; it does
    not sort them and does not choose them. That distinction is what keeps this
    module's "the market, not a table to rank" claim true -- see the docstring.

    Reuses the market-wide judgements rather than restating them:
    `name_structure` for the composite's make-up, `_il_friday` for the TASE
    Friday caveat, and the same `scan_stale` comparison `_status` makes. The
    only new keys are the three that carry information no market-wide detector
    produces: the row's own header, its four component values, and how often a
    composite this size occurs.

    Returns an empty list for a ticker absent from the latest scan, which the
    caller should not be able to ask for -- see `scanned_names`.
    """
    narrowed = latest_per_market(history)
    scored = narrowed[narrowed["composite"].notna()]
    rows = scored[scored["ticker"].astype(str) == ticker]
    if rows.empty:
        return []

    row = rows.iloc[-1]
    market = str(row["market"])
    peers = scored[scored["market"] == market].sort_values("composite", ascending=False)
    # The same sort `_top_names` uses, so a name's rank here and its rank in
    # the section above cannot disagree.
    rank = int(peers["ticker"].astype(str).tolist().index(ticker)) + 1

    stats = SCANNER_BREADTH_BASELINES.get(market, {})
    out: list[Observation] = [
        Observation(
            "ticker_header",
            Section.DRILLDOWN,
            {
                "ticker": ticker,
                "as_of": row["as_of"],
                "composite": float(row["composite"]),
                "rank": rank,
                "total": len(peers),
                "components_used": row.get("components_used"),
            },
            market=market,
        ),
        Observation(
            "ticker_components",
            Section.DRILLDOWN,
            {
                "ticker": ticker,
                # Values, not a label. See `bearish_components` for why the
                # market-wide label is wrong on a single name.
                "values": {name: _z_or_none(row, name) for name in COMPONENTS},
                "weights": {name: _weight_or_none(row, name) for name in COMPONENTS},
                "negative": bearish_components(row),
            },
            market=market,
        ),
    ]

    above_1 = stats.get("share_above_1_mean")
    if above_1 is not None and float(row["composite"]) > 1.0:
        out.append(
            Observation(
                "ticker_above_1",
                Section.DRILLDOWN,
                {
                    "ticker": ticker,
                    "composite": float(row["composite"]),
                    # The share of names above +1.0 on an average day. NOT a
                    # percentile: no composite-percentile baseline is measured
                    # or stored, and calling this one would invent a number.
                    "share": float(above_1),
                },
                market=market,
            )
        )

    out.extend(name_structure(row, market, rank, section=Section.DRILLDOWN))
    out.extend(_il_friday(rows, market))
    return [
        obs
        if obs.section is Section.DRILLDOWN
        else Observation(obs.key, Section.DRILLDOWN, obs.values, obs.market)
        for obs in out
    ]


def _z_or_none(row: pd.Series, name: str) -> float | None:
    value = row.get(f"{name}_z")
    return float(value) if pd.notna(value) else None


def _weight_or_none(row: pd.Series, name: str) -> float | None:
    value = row.get(f"{name}_weight")
    return float(value) if pd.notna(value) else None


# --- U5: what moved between two sessions -----------------------------------
#
# How many movers get a line per market: the same TOP_N the names section uses.
# Deliberately not a second constant -- "how many names is a readable list" was
# already answered there, and a second number would be a second thing to
# justify and to keep in step.


@dataclass(frozen=True)
class MovementPair:
    """The two sessions a movement is computed between, and what was left out.

    Returned rather than only rendered so a test can assert on the *choice* of
    pair, which is the part that can silently go wrong. The boundary fields are
    not decoration: §7.1 of `docs/u5-movement-2026-10.md` names "spanning a
    formula boundary without noticing" as the quietest failure available here,
    and a detector that merely skipped the incomparable rows would look
    identical to one that found no movement.
    """

    market: str
    formula_version: str
    previous: pd.Timestamp
    current: pd.Timestamp
    first_session: pd.Timestamp
    #: Sessions this `formula_version` has in this market -- 2 or more here.
    sessions: int
    #: Sessions after `current`, excluded because their formula_version differs.
    newer_excluded: int
    #: Sessions before `first_session`, outside this cohort entirely.
    older_excluded: int
    #: How many of `older_excluded` carry NO formula_version (pre-schema-v3).
    older_unlabelled: int


def _movement_rows(history: pd.DataFrame, market: str) -> pd.DataFrame:
    """Scored, dated rows of one market, with the version digest normalised.

    `formula_version` reads back as `None` on pre-v3 rows (`storage._typed_frame`
    maps empty text to None), so it is normalised to `""` once here rather than
    at four comparison sites.

    The `_fv` column is absent on the empty result, which is safe because every
    caller checks `.empty` before reading it -- and a frame with no rows cannot
    produce a pair, which is what the rest of the cluster keys off.
    """
    if history.empty or "formula_version" not in history.columns:
        return history.iloc[0:0]
    rows = history[(history["market"] == market) & history["composite"].notna() & history["as_of"].notna()]
    return rows.assign(_fv=rows["formula_version"].fillna("").astype(str).str.strip())


def _sessions_of(rows: pd.DataFrame) -> list[pd.Timestamp]:
    return [pd.Timestamp(value) for value in sorted(rows["as_of"].unique())]


def comparable_pair(history: pd.DataFrame, market: str) -> MovementPair | None:
    """The most recent pair of sessions a movement may legitimately span.

    THE RULE, from `docs/formula-version-2026-10.md` §5 and
    `docs/u5-movement-2026-10.md` §3: a movement is computed only between two
    rows carrying the **same non-empty** `formula_version`. An empty value is
    not a wildcard -- "unknown formula" cannot be assumed equal to a known one,
    so a v2 row and a v3 row are not comparable even though only one of them
    carries a value.

    WHICH COHORT, when more than one exists. This returns the cohort holding
    the most recent comparable *pair*, not the cohort holding the most recent
    *row*. The two differ, and the difference is about to become the normal
    case: the next scan writes `2338e5a0` rows, which is one session, while
    `4acb9610` has three or four. Keying on the newest row would blank the
    section for a week while four comparable sessions sat on disk; keying on
    the newest pair shows them, dated, and reports the newer sessions as a
    boundary instead of hiding them. Neither choice ever spans a boundary --
    that is fixed by the join key, below.

    Returns None when no cohort in this market has two sessions, which the
    caller must render as "not comparable" rather than as "no movement" (§7.4).
    """
    rows = _movement_rows(history, market)
    if rows.empty:
        return None

    labelled = rows[rows["_fv"] != ""]
    if labelled.empty:
        return None

    all_sessions = _sessions_of(rows)
    best: MovementPair | None = None

    for version, block in labelled.groupby("_fv"):
        sessions = _sessions_of(block)
        if len(sessions) < 2:
            continue
        previous, current = sessions[-2], sessions[-1]
        # The most recent pair wins; on a tie, the cohort with more sessions,
        # so a longer comparable run is preferred over a two-session one.
        if best is not None and (current, len(sessions)) <= (best.current, best.sessions):
            continue
        first = sessions[0]
        older = [session for session in all_sessions if session < first]
        unlabelled = [session for session in older if (rows.loc[rows["as_of"] == session, "_fv"] == "").any()]
        best = MovementPair(
            market=market,
            formula_version=str(version),
            previous=previous,
            current=current,
            first_session=first,
            sessions=len(sessions),
            newer_excluded=len([s for s in all_sessions if s > current]),
            older_excluded=len(older),
            older_unlabelled=len(unlabelled),
        )
    return best


def _ranks(rows: pd.DataFrame) -> tuple[dict[str, int], int]:
    """Rank by composite, descending -- the same sort `_top_names` uses.

    Identical call so a name's rank here cannot disagree with its rank in the
    section above. Rank is a position among the names scored in that market on
    that session; it moves when *other* names move, which is exactly why it is
    never reported without the composite change beside it.
    """
    order = rows.sort_values("composite", ascending=False)["ticker"].astype(str).tolist()
    return {ticker: index + 1 for index, ticker in enumerate(order)}, len(order)


def movement_read(history: pd.DataFrame) -> list[Observation]:
    """What moved between the two most recent comparable sessions, per market.

    THE HEADLINE IS THE COMPOSITE CHANGE, and rank is context beside it. That
    is a measured decision, not a preference: across the 138 cohort
    observations on file, 22% of names moved 10 or more rank places, and in the
    Israeli market the correlation between a name's rank move and its own score
    move is 0.09. "NVDA went from 7 to 21" sounds like a statement about NVDA
    and is substantially a statement about the other 32 names. See
    `docs/u5-movement-2026-10.md` §2.1.

    `history` is every date on file, as `scanner_bridge.history()` returns it --
    NOT narrowed by `latest_per_market`, which is why this is a separate
    function rather than part of `build_market_read`. It must be read with the
    DEFAULT provenance (live + gap_fill, invalid sessions excluded): backfilled
    rows carry a survivorship bias a movement series would be measuring instead
    of movement, so no caller here passes `provenance=`.

    NO THRESHOLD. The observations carry the change, its sign and its size
    ranking; nothing here says a move is "big". 138 observations from 3-4
    sessions, almost all written by one gap-fill, cannot support a cut-off, and
    the last observation says so with the sample size rather than going silent.

    Per market, never pooled: composites are z-scored within a market, so a
    cross-market comparison of movement sizes would not mean anything, and a
    pooled list would invite one.
    """
    blocks: list[Observation] = []
    pairs: list[MovementPair] = []

    for market in MARKETS:
        pair = comparable_pair(history, market)
        if pair is None:
            blocks.extend(_movement_absent(history, market))
            continue
        pairs.append(pair)
        blocks.extend(_movement_block(history, pair))

    if not pairs:
        return blocks
    scope = _movement_scope(history, pairs)
    return [*([scope] if scope else []), *blocks, _movement_sample(history, pairs)]


def _movement_absent(history: pd.DataFrame, market: str) -> list[Observation]:
    """The two states that are NOT a movement, told apart.

    §7.4: a detector that filtered the unlabelled rows out and then said "no
    movement" would convert a coverage gap into a factual claim. 801 of the 996
    scored rows on file carry no `formula_version` and always will -- appending
    cannot retro-label them -- so this is permanent furniture for the pre-v3
    era, not a message that disappears next week.
    """
    rows = _movement_rows(history, market)
    if rows.empty:
        return []

    labelled = rows[rows["_fv"] != ""]
    if labelled.empty:
        return [
            Observation(
                "movement_unlabelled_only",
                Section.MOVEMENT,
                {"sessions": len(_sessions_of(rows))},
                market=market,
            )
        ]

    sessions = _sessions_of(labelled)
    return [
        Observation(
            "movement_single_session",
            Section.MOVEMENT,
            {
                "as_of": sessions[-1],
                "formula_version": str(labelled["_fv"].iloc[-1]),
                "older": len(_sessions_of(rows)) - 1,
            },
            market=market,
        )
    ]


def _movement_block(history: pd.DataFrame, pair: MovementPair) -> list[Observation]:
    """One market's movement: the pair, its movers, and the boundary around it."""
    rows = _movement_rows(history, pair.market)
    # THE JOIN KEY IS (ticker, formula_version), not ticker. §7.1: a boundary
    # must be uncrossable by construction rather than by a check someone
    # remembers, and the output of a crossed boundary looks entirely normal --
    # a number, with a sign.
    cohort = rows[rows["_fv"] == pair.formula_version]
    before = cohort[cohort["as_of"] == pair.previous]
    after = cohort[cohort["as_of"] == pair.current]
    if before.empty or after.empty:
        return []

    before_rank, before_total = _ranks(before)
    after_rank, after_total = _ranks(after)
    before_composite = {
        str(row.ticker): float(row.composite) for row in before.itertuples() if pd.notna(row.composite)
    }
    after_composite = {
        str(row.ticker): float(row.composite) for row in after.itertuples() if pd.notna(row.composite)
    }
    shared = sorted(set(before_composite) & set(after_composite))
    if not shared:
        return []

    deltas = {ticker: after_composite[ticker] - before_composite[ticker] for ticker in shared}
    ordered = sorted(shared, key=lambda ticker: abs(deltas[ticker]), reverse=True)
    sizes = sorted(abs(value) for value in deltas.values())
    median = (
        sizes[len(sizes) // 2]
        if len(sizes) % 2
        else (sizes[len(sizes) // 2 - 1] + sizes[len(sizes) // 2]) / 2
    )

    out = [
        Observation(
            "movement_pair",
            Section.MOVEMENT,
            {
                "previous": pair.previous,
                "current": pair.current,
                "names": len(shared),
                "up": sum(1 for value in deltas.values() if value > 0),
                "down": sum(1 for value in deltas.values() if value < 0),
                "median_abs": median,
                "formula_version": pair.formula_version,
            },
            market=pair.market,
        )
    ]

    for ticker in ordered[:TOP_N]:
        out.append(
            Observation(
                "movement_name",
                Section.MOVEMENT,
                {
                    "ticker": ticker,
                    "previous": before_composite[ticker],
                    "current": after_composite[ticker],
                    "delta": deltas[ticker],
                    "previous_rank": before_rank[ticker],
                    "current_rank": after_rank[ticker],
                    "previous_total": before_total,
                    "current_total": after_total,
                    "previous_date": pair.previous,
                    "current_date": pair.current,
                },
                market=pair.market,
            )
        )

    if pair.older_excluded:
        out.append(
            Observation(
                "movement_boundary_older",
                Section.MOVEMENT,
                {
                    "first_session": pair.first_session,
                    "sessions": pair.older_excluded,
                    "unlabelled": pair.older_unlabelled,
                },
                market=pair.market,
            )
        )
    if pair.newer_excluded:
        out.append(
            Observation(
                "movement_boundary_newer",
                Section.MOVEMENT,
                {
                    "current": pair.current,
                    "sessions": pair.newer_excluded,
                    "formula_version": pair.formula_version,
                },
                market=pair.market,
            )
        )
    return out


def _movement_scope(history: pd.DataFrame, pairs: list[MovementPair]) -> Observation | None:
    """Which rows were allowed to take part, stated on the screen.

    The provenance rule is `read_history`'s default and is therefore invisible
    at the call site -- which is how it would be lost. Saying it out loud puts
    the claim where a reader can check it, and the counts are computed from the
    rows actually used rather than asserted.

    None when the frame carries no `provenance` column: a sentence claiming
    "0 live and 0 gap-filled rows" over rows that plainly exist would be worse
    than no sentence. The real frame always has the column -- `read_history`
    filters on it -- so this is the degradation path for a hand-built frame.
    """
    if "provenance" not in history.columns:
        return None
    live = gap_fill = 0
    for pair in pairs:
        rows = _movement_rows(history, pair.market)
        used = rows[(rows["_fv"] == pair.formula_version) & rows["as_of"].isin([pair.previous, pair.current])]
        provenance = used["provenance"].astype(str)
        live += int((provenance == "live").sum())
        gap_fill += int((provenance == "gap_fill").sum())
    return Observation("movement_scope", Section.MOVEMENT, {"live": live, "gap_fill": gap_fill})


def _movement_sample(history: pd.DataFrame, pairs: list[MovementPair]) -> Observation:
    """The no-threshold disclosure, carrying the sample it would be measured from.

    Every number here is counted, including how many separate scans wrote the
    cohort. That last one is the reason the sample is weaker than its size
    suggests: 138 observations produced by one gap-fill write are one week
    replayed at once, not 138 independent samples of how much composites move
    (§5). Reporting the row count alone would overstate it.
    """
    observations = 0
    sessions = 0
    writes: set[str] = set()
    for pair in pairs:
        rows = _movement_rows(history, pair.market)
        cohort = rows[rows["_fv"] == pair.formula_version]
        cohort_sessions = _sessions_of(cohort)
        sessions += len(cohort_sessions)
        for previous, current in pairwise(cohort_sessions):
            before = set(cohort.loc[cohort["as_of"] == previous, "ticker"].astype(str))
            after = set(cohort.loc[cohort["as_of"] == current, "ticker"].astype(str))
            observations += len(before & after)
        if "scanned_at" in cohort.columns:
            writes.update(str(value) for value in cohort["scanned_at"].dropna().unique())
    return Observation(
        "movement_no_threshold",
        Section.MOVEMENT,
        {
            "observations": observations,
            "sessions": sessions,
            "markets": len(pairs),
            "writes": len(writes),
        },
    )


def build_market_read(
    history: pd.DataFrame,
    latest_bars: dict[str, pd.Timestamp] | None = None,
) -> list[Observation]:
    """Every observation today's scan supports, in rendering order.

    `history` is scan history as `scanner_bridge.history()` returns it, which
    is EVERY date on file rather than one scan. This function narrows it to one
    scan per market itself -- see `latest_per_market`. That precondition used to
    be stated here and honoured nowhere, which made every figure below a
    multi-date aggregate wearing a single-day label.

    Enforced here rather than at the call site because there is one caller and
    the claim belongs to this function. A caller-side fix would also have been
    covered by nothing: the tests exercise `build_market_read` directly.

    `latest_bars` is optional and only used to notice a stale scan. Narrowing
    deliberately runs BEFORE `_status`, so the header reports the scan actually
    described. It cannot mask a stale scan: selecting the rows AT a market's
    `max(as_of)` cannot lower that max, and staleness is measured against
    `latest_bars` -- an independent live probe -- not against the frame.

    Degrades rather than raises: an empty frame yields a single `no_scan`
    observation, and a missing market is reported instead of assumed.
    """
    history = latest_per_market(history)
    observations = _status(history, latest_bars)
    if history.empty:
        return [*observations, Observation("framing", Section.FRAMING)]

    scored = history[history["composite"].notna()]

    for market in MARKETS:
        rows = scored[scored["market"] == market]
        if rows.empty:
            continue
        observations.extend(_breadth(rows, market))

    observations.extend(_contrast(scored))

    for market in MARKETS:
        rows = scored[scored["market"] == market]
        if rows.empty:
            continue
        observations.extend(_components(rows, market))
        observations.extend(_il_friday(rows, market))
        observations.extend(_top_names(rows, market))
        observations.extend(_direction_mismatches(rows, market))

    observations.append(Observation("framing", Section.FRAMING))
    return observations
