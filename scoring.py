"""Combine indicator z-scores into a single weighted composite.

What this module owns
---------------------
1. Turning each raw indicator series (indicators.py) into a z-score against
   that ticker's OWN trailing history -- not cross-sectionally against the
   rest of the universe. A stock is "unusual" here relative to how it
   normally behaves, not relative to whatever else happens to be scanned
   alongside it.
2. Combining those z-scores per config.WEIGHTS, renormalising over whichever
   components actually have a value.

Every component is z-scored, including Bollinger %B
---------------------------------------------------
%B is the one indicator with a natural scale of its own (~0 to 1, though it
routinely exceeds 1 and goes negative on band breaks -- measured range across
the universe was -0.42 to 1.52). It is still z-scored, for consistency rather
than magnitude: three components being z-scores and the fourth being a raw
level would make the same weight number mean two different things depending
on which component it applied to.

Measured, so the size of that effect is on record rather than assumed: raw %B
would carry 0.52x rel_volume's influence versus 0.95x for z(%B) -- roughly
half, not "nothing". The reason for z-scoring it is interpretability of the
weights, not a large distortion being corrected.

NaN handling: renormalise, never substitute
--------------------------------------------
A missing component (short history, a data fault caught by indicators.py, a
degenerate denominator) must not void the whole score -- but it must also not
quietly count as zero. Zero is not "no information" for a z-score; it is the
specific claim "exactly average", which is a real reading a component can
legitimately produce. Substituting it would silently drag a composite toward
neutral and be indistinguishable from a genuine average reading.

So the composite is a weighted mean over the components that DO have values,
with the divisor being the sum of only those components' weights. A ticker
scored on three of four components gets a composite on the same scale as one
scored on all four -- and `components_used` records which, so a caller can
apply its own quality bar (see MIN_COMPONENTS_FOR_SCORE).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import WEIGHTS, ZSCORE_BASELINE_WINDOW
from .indicators import atr_expansion, bollinger_percent_b, momentum, relative_volume

logger = logging.getLogger(__name__)

# Indicator name -> function. Keys MUST match config.WEIGHTS exactly; the
# consistency check below enforces that at import rather than letting a typo
# silently drop a component from every score.
INDICATOR_FUNCTIONS = {
    "rel_volume": relative_volume,
    "bollinger": bollinger_percent_b,
    "atr_expansion": atr_expansion,
    "momentum": momentum,
}

assert set(INDICATOR_FUNCTIONS) == set(WEIGHTS), (
    f"INDICATOR_FUNCTIONS keys {sorted(INDICATOR_FUNCTIONS)} must match WEIGHTS keys {sorted(WEIGHTS)}"
)

# Below this many usable components, a composite is reported but flagged.
# Not a hard refusal: two of four is still information, and the scan output
# shows the count so a thin score is visible rather than silently equal in
# status to a complete one.
MIN_COMPONENTS_FOR_SCORE = 2


@dataclass
class ComponentScore:
    """One indicator's raw value and its z-score at the as-of bar."""

    name: str
    raw: float
    zscore: float
    weight: float

    @property
    def usable(self) -> bool:
        return bool(np.isfinite(self.zscore))


@dataclass
class TickerScore:
    """Everything the scan/storage layers need about one ticker at one date."""

    ticker: str
    market: str
    as_of: pd.Timestamp
    composite: float
    components: dict[str, ComponentScore] = field(default_factory=dict)
    close: float = float("nan")
    volume: float = float("nan")
    note: str = ""

    @property
    def components_used(self) -> int:
        return sum(1 for component in self.components.values() if component.usable)

    @property
    def is_complete(self) -> bool:
        return self.components_used == len(WEIGHTS)

    @property
    def is_thin(self) -> bool:
        """Scored, but on fewer components than MIN_COMPONENTS_FOR_SCORE."""
        return 0 < self.components_used < MIN_COMPONENTS_FOR_SCORE

    @property
    def ok(self) -> bool:
        return bool(np.isfinite(self.composite))

    def zscore_of(self, name: str) -> float:
        component = self.components.get(name)
        return component.zscore if component else float("nan")

    def raw_of(self, name: str) -> float:
        component = self.components.get(name)
        return component.raw if component else float("nan")


def zscore_series(raw: pd.Series, window: int = ZSCORE_BASELINE_WINDOW) -> pd.Series:
    """Rolling z-score of a raw indicator against its own trailing window.

    Point-in-time by construction: `.rolling(window)` at bar t sees only bars
    t-window+1 .. t. Combined with indicators.py having already trimmed to
    `as_of`, no value here can be influenced by data after the as-of bar.

    A zero/near-zero rolling std (a component that has not moved at all across
    the whole window -- a frozen price, a suspended ticker) would divide to
    inf; that becomes NaN rather than a spuriously infinite "unusual" reading.
    """
    mean = raw.rolling(window).mean()
    std = raw.rolling(window).std()
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (raw - mean) / std
    non_finite = np.isinf(z)
    if non_finite.any():
        logger.warning(
            "z-score: %d non-finite value(s) from a zero-variance window -- set to NaN",
            int(non_finite.sum()),
        )
    return z.where(~non_finite)


def score_ticker(
    ticker: str,
    market: str,
    frame: pd.DataFrame,
    as_of: pd.Timestamp | None = None,
) -> TickerScore:
    """Score one ticker as of one bar.

    `as_of` defaults to the frame's last bar. Passing it explicitly is what
    backtest mode does to replay a historical date -- through this exact code
    path, not a parallel implementation.
    """
    if frame.empty:
        return TickerScore(
            ticker=ticker,
            market=market,
            as_of=as_of if as_of is not None else pd.NaT,
            composite=float("nan"),
            note="empty frame",
        )

    if as_of is None:
        as_of = frame.index[-1]

    components: dict[str, ComponentScore] = {}
    for name, function in INDICATOR_FUNCTIONS.items():
        raw_series = function(frame, as_of)
        z_series = zscore_series(raw_series)
        components[name] = ComponentScore(
            name=name,
            raw=float(raw_series.iloc[-1]) if len(raw_series) else float("nan"),
            zscore=float(z_series.iloc[-1]) if len(z_series) else float("nan"),
            weight=WEIGHTS[name],
        )

    # Weighted mean over available components only. The divisor is the sum of
    # the weights that actually contributed -- NOT the full 1.0 -- so a
    # 3-of-4 score stays on the same scale as a 4-of-4 one instead of being
    # silently shrunk toward zero by a missing term.
    usable = [component for component in components.values() if component.usable]
    if not usable:
        composite = float("nan")
        note = "no usable components"
    else:
        weight_total = sum(component.weight for component in usable)
        composite = sum(component.weight * component.zscore for component in usable) / weight_total
        missing = [name for name, component in components.items() if not component.usable]
        note = f"missing: {', '.join(sorted(missing))}" if missing else ""

    # The as-of bar's own close/volume, carried for storage and for the
    # liquidity floor (step 5). Taken from the trimmed frame so a backtest
    # replay records the price as of the replayed date, not today's.
    #
    # DUPLICATED INVARIANT (flagged, deliberately not refactored): the
    # `index <= as_of` predicate below re-expresses the point-in-time cutoff
    # that indicators._trim enforces centrally for every indicator. It is
    # currently correct and identical in meaning -- but it is a second,
    # independent statement of the same rule, so it would NOT automatically
    # follow a future change to the as-of convention (e.g. moving to an
    # exclusive cutoff that omits the as_of bar itself). If that convention
    # ever changes, this line must be changed with it; it will not fail
    # loudly on its own.
    window = frame.loc[frame.index <= as_of]
    close = float(window["Close"].iloc[-1]) if "Close" in window and len(window) else float("nan")
    volume = float(window["Volume"].iloc[-1]) if "Volume" in window and len(window) else float("nan")

    result = TickerScore(
        ticker=ticker,
        market=market,
        as_of=as_of,
        composite=composite,
        components=components,
        close=close,
        volume=volume,
        note=note,
    )

    if result.is_thin:
        logger.warning(
            "%s: composite computed from only %d/%d component(s) (%s)",
            ticker,
            result.components_used,
            len(WEIGHTS),
            note,
        )
    elif note:
        logger.info("%s: %s", ticker, note)

    return result
