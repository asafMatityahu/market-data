"""`formula_version` -- a digest of the code and constants that make a composite.

`weights_version` (`storage.py`) hashes the weight numbers and nothing else, so
every other input to a composite can change without leaving a trace on the row:
nine config constants and eleven functions, inventoried in
`docs/formula-version-2026-10.md` §2. A change to `relative_volume`, or a
one-character edit to `_trim`'s `<=`, moves every value the scanner produces and
leaves `weights_version` byte-identical at `8c12edbf`.

This module is the other half. Together the two columns say "these rows were
produced by this arithmetic with these weights", which is what makes a movement
detector able to refuse to compare across a boundary instead of silently
spanning one.

SELF-DERIVED, never hand-maintained
-----------------------------------
For the reason `weights_version`'s own docstring gives: a hand-maintained number
rots the first time someone edits a formula without bumping it. This cannot
disagree with the code it describes, because it is computed from it.

DOCSTRINGS ARE STRIPPED
-----------------------
`ast.dump` of a parsed function keeps its docstring -- a docstring is an
`ast.Expr(Constant)` node like any other statement. Measured on this codebase,
docstrings are 9.4% of the raw dump across the eleven functions, and this
repository edits them constantly because they carry the reasoning. Without
stripping, rewording a docstring would fork the formula history for a change
that cannot move a number. Comments never appear in an AST at all, so they need
no handling.

What a digest change does and does not mean
-------------------------------------------
A change means "composites before and after this point may not be comparable".
It does NOT mean a number definitely moved: renaming a local, reordering two
independent statements, or editing a log message all fork the digest without
changing any output. That asymmetry is deliberate (§6.3): a spurious fork costs
comparability across one boundary and is visible; a missed fork merges two
different quantities forever and is silent.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import textwrap
from collections.abc import Callable

from . import config as c
from . import indicators, scoring

#: Everything whose arithmetic determines a composite's value.
#:
#: The four component functions, plus the shared helpers they all route
#: through. The helpers are the easy omission and the expensive one: `_trim`
#: is the point-in-time cutoff every component depends on, and `score_ticker`
#: holds the NaN renormalisation that decides what a missing component does to
#: the total. The original proposal named only the components; §3.1 widened it.
FORMULA_FUNCTIONS: tuple[Callable, ...] = (
    indicators.relative_volume,
    indicators.bollinger_percent_b,
    indicators.atr_expansion,
    indicators.momentum,
    indicators._trim,
    indicators._require_columns,
    indicators._has_excessive_gap,
    indicators._discontinuity_mask,
    indicators._guard_nonfinite,
    scoring.zscore_series,
    scoring.score_ticker,
)

#: Constants that change a composite's VALUE.
FORMULA_CONSTANTS: tuple[str, ...] = (
    "RELVOL_WINDOW",
    "BOLLINGER_WINDOW",
    "BOLLINGER_STD",
    "ATR_WINDOW",
    "ATR_BASELINE_WINDOW",
    "MOMENTUM_WINDOW",
    "ZSCORE_BASELINE_WINDOW",
    "MAX_PLAUSIBLE_BAR_RATIO",
    "MAX_CALENDAR_DAYS_PER_ROW",
    "MIN_BARS_REQUIRED",
    "SLACK_BARS",
    "AUTO_ADJUST",
    "DEFAULT_FETCH_PERIOD",
)

#: Numeric constants deliberately OUTSIDE the digest, each with its reason.
#:
#: A dict rather than a set because a bare name is an assertion with no
#: argument behind it, and a reader six months out needs the reason more than
#: the name. `tests/test_formula_version.py` asserts that every numeric
#: constant in `config.py` appears in exactly one of these two collections, so
#: a new tunable fails the build until someone classifies it -- and that every
#: name here still exists, so the list cannot rot into entries that excuse
#: nothing.
FORMULA_EXCLUSIONS: dict[str, str] = {
    # The liquidity floor decides WHETHER a row is scored, not the value of a
    # scored composite -- and "whether" is already recorded, in `status`.
    # Including it would fork every ticker and every date on a change that
    # moved no composite anywhere (§8.1).
    "MIN_AVG_TURNOVER_USD": "admission to the scored set, not a composite's value; recorded in status",
    "MIN_AVG_TURNOVER_AGOROT": "admission to the scored set, not a composite's value; recorded in status",
    "LIQUIDITY_LOOKBACK_DAYS": "the window behind the liquidity floor; admission, not value",
    # Fetch mechanics. A failed fetch produces no row rather than a different
    # one, so these cannot change a number that exists.
    "MAX_FETCH_WORKERS": "concurrency only; cannot change a computed value",
    "MAX_ATTEMPTS": "retry mechanics; a failed fetch yields no row, not a different one",
    "BASE_BACKOFF_SECONDS": "retry mechanics",
    "BACKOFF_JITTER_SECONDS": "retry mechanics",
    "REQUEST_TIMEOUT_SECONDS": "retry mechanics",
    # Scheduling and provenance-recorded behaviour.
    "WATCH_POLL_SECONDS": "scheduling only",
    "GAP_FILL_MAX_DAYS": "which dates get backfilled; already recorded in provenance",
    # Evaluation-side, strictly downstream of the composite.
    "ENTRY_LAG_SESSIONS": "evaluation-side; applied after a composite exists",
    # Warmup lengths are DERIVED from windows already in FORMULA_CONSTANTS, so
    # digesting them would double-count the same change.
    "RELVOL_FULL_WARMUP": "derived from RELVOL_WINDOW and ZSCORE_BASELINE_WINDOW",
    "BOLLINGER_FULL_WARMUP": "derived from BOLLINGER_WINDOW and ZSCORE_BASELINE_WINDOW",
    "ATR_EXPANSION_FULL_WARMUP": "derived from the ATR windows and ZSCORE_BASELINE_WINDOW",
    "MOMENTUM_RAW_WARMUP": "derived from MOMENTUM_WINDOW",
    "MOMENTUM_FULL_WARMUP": "derived from MOMENTUM_WINDOW and ZSCORE_BASELINE_WINDOW",
    "TRUE_RANGE_WARMUP": "derived; the +1 bar True Range needs for its shift",
}

#: Same width as `weights_version`, deliberately (§8.3). Two digests of the
#: same shape in adjacent columns beat a marginal collision margin; a reader
#: who finds them formatted differently will wonder why.
_DIGEST_CHARS = 8


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    """Remove the leading string expression from every def/class/module body."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            node.body = body[1:]
    return tree


def canonicalise(node: object) -> str:
    """One AST node as a version-stable string. The whole point of this module.

    WHY NOT `ast.dump`. It was the first implementation and it was wrong: its
    output is not stable across Python releases, because the field set and the
    rendering of nodes change between versions. Measured on
    `indicators.momentum`: 4,064 characters on 3.14 against 4,490 on 3.12, for
    byte-identical source. The digest therefore forked on interpreter rather
    than on formula -- the whole history on one Python incomparable with the
    same code on another. See `docs/formula-version-2026-10.md` §10.

    THE RULE HERE. A node renders as its type name, then its fields in
    `_fields` order, **skipping any field whose value is `None` or an empty
    list**. That skip is what buys version stability: most cross-version
    churn is a new optional field defaulting to `None` (`type_params`,
    `type_comment`, and friends), and a field that is absent on one version
    and `None` on another must render identically or the digest moves for
    nothing.

    Positions are never included. `lineno`/`col_offset` would make the digest
    move when an unrelated line is added above, which is a formatting change
    by any reasonable reading.

    THE RISK THIS ACCEPTS, stated plainly: skipping `None` means a field
    explicitly set to `None` is indistinguishable from one that does not
    exist. For the node types in a scoring formula -- arithmetic, calls,
    comparisons, attribute access -- that distinction carries no behaviour.
    It would matter for something like a bare `return` versus `return None`,
    which parse to `Return(value=None)` and `Return(value=Constant(None))`
    respectively, and those two DO differ here because the second has a
    `Constant` node rather than a `None` field. The collapse is narrower than
    it first looks.
    """
    if isinstance(node, ast.AST):
        parts = []
        for field in node._fields:
            value = getattr(node, field, None)
            if value is None or value == []:
                continue
            parts.append(f"{field}={canonicalise(value)}")
        return f"{type(node).__name__}({','.join(parts)})"
    if isinstance(node, list):
        return f"[{','.join(canonicalise(item) for item in node)}]"
    # A literal: its repr, with the type named so 1, 1.0, True and '1' cannot
    # collapse into one another.
    return f"{type(node).__name__}:{node!r}"


def normalised_source(fn: Callable) -> str:
    """A function's structure, with formatting, comments and docstring removed.

    Parsing discards whitespace and comments by construction, so `ruff format`
    cannot fork the digest. Docstrings survive parsing and are stripped
    explicitly -- see this module's docstring.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return canonicalise(_strip_docstrings(tree))


def formula_canonical() -> str:
    """The exact string that gets hashed. Separate so a test can inspect it."""
    parts = [f"{fn.__module__}.{fn.__qualname__}={normalised_source(fn)}" for fn in FORMULA_FUNCTIONS]
    parts += [f"{name}={getattr(c, name)!r}" for name in FORMULA_CONSTANTS]
    return ";".join(parts)


def formula_version() -> str:
    """Short deterministic digest of the scoring formula and its constants.

    Deliberately NOT a function of `WEIGHTS`: `weights_version` already covers
    those, and digesting them here would make two columns move together
    forever, hiding which one actually changed.
    """
    return hashlib.sha256(formula_canonical().encode("utf-8")).hexdigest()[:_DIGEST_CHARS]
