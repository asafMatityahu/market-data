"""Append-only scan history: one row per ticker per as-of bar.

Contract this module owns
-------------------------
* **One row per ticker per scan**, keyed on `(ticker, as_of)` -- the date of
  the bar that was scored, never wall-clock. Under the completed-bars design a
  Saturday re-run scores Friday's bar, so running the scan three times that
  weekend must leave one row per ticker dated Friday, not three.
* **Every component's raw value AND its z-score**, plus the composite, the
  weights that produced it, close, volume and the usable-component count.
  This is deliberately *wider* than the contract this module's stub originally
  stated ("every individual indicator value") -- a raw reading and its z-score
  answer different questions, and an evaluation layer needs both to tell "this
  stock moved a lot" from "this stock moved a lot for itself".
* **Append-only.** Never rewritten, never enriched in place. A row records
  what was known at `as_of` and nothing learned afterwards.
* **The fact and reason of every exclusion**, not just the survivors.
  Enforcement is NOT here: the liquidity floor lives in
  `scanner.passes_liquidity_floor`, checked before scoring so an excluded
  ticker never reaches a ranking. This module only writes down what happened.
  Do not reimplement the gate here -- two implementations of one rule is how
  they drift apart.

Why exclusions share the file with the scores
---------------------------------------------
Survivorship, and it is the whole reason the `status` column exists. Split
across two files, an evaluation layer can read the scores file alone, get a
clean-looking panel of names that happened to clear every gate, and never
notice the ones that were considered and dropped. In one file the dropped rows
are impossible to miss: "what was the universe on date D" is a filter, not a
join. Excluded rows carry NaN in every score column.

Why CSV
-------
The consumer is an evaluation layer doing groupbys, and `read_csv` and
`read_sql_query` hand back equally tidy frames -- so the format was chosen on
the write side and on failure modes instead:

* **Per-line blast radius.** A torn write damages one line and
  `on_bad_lines="skip"` recovers the rest. A SQLite file is transactional
  against power loss but atomic against corruption -- one bad block, a partial
  copy or a sync conflict can cost the entire history. For a log whose rows
  cannot be recreated, losing one row beats risking all of them.
* **No concurrent writer to protect against.** `run_scan` batches one write per
  scan from the main thread, so `UNIQUE(ticker, as_of)` -- SQLite's real
  advantage over read-then-check -- would be guarding a race that does not
  exist.
* **Consistency.** Nothing else in this repo uses SQLite; `forecast_monitor` is
  JSONL and the dashboard's state is JSON. A second persistence technology for
  the one module that most wants to be greppable by hand is a poor trade.

CSV over JSONL specifically: the schema is fixed, wide and numeric, so a header
row a human can read beats free per-row schema evolution. `schema_version`
handles evolution explicitly instead.

Point-in-time discipline
------------------------
`as_of` comes from the caller, which takes it from the scored frame's last bar
(`scanner.scan_one`), not from `datetime.now()`. `scanned_at` is recorded too,
but purely as write provenance -- it is NOT part of the dedup key, precisely so
that when a row was written cannot change which bar it describes.

Invalid sessions are excluded at READ time
------------------------------------------
Some rows on file describe something that is not a completed trading session:
a day the exchange never traded, or a scan that ran mid-session. They are
excluded by `read_history`, never by editing the file -- append-only means a
row that was written stays written, and the reader decides what it means. Same
reasoning that leaves v1 rows at v1 rather than rewriting them.

See `QUARANTINED_SESSIONS` and `_phantom_session_keys` for the two mechanisms
and why one defect needs data and the other needs a written-down fact.
"""

from __future__ import annotations

import csv
import hashlib
import logging
import pathlib
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

import pandas as pd

from . import config as c
from .formula import formula_version
from .scoring import TickerScore
from .session import calendar_date

logger = logging.getLogger(__name__)

# Bump when the column set changes. Stored on every row so a reader can branch
# rather than guess: a fifth indicator would widen the schema, and old rows
# would legitimately lack its columns.
#
# v1 -> v2 added `provenance`. The rows written before that change are NOT
# rewritten: this module rests on "append, never rewrite" -- an append can only
# fail to add one row, a rewrite can lose all of them -- and editing the log
# once would establish that it is editable. They stay at v1 and the reader
# resolves them, which is what schema_version exists for.
SCHEMA_VERSION = 3

# Versions this reader knows how to interpret. A row carrying anything else is
# skipped rather than coerced -- see `_read_records` for why.
KNOWN_SCHEMA_VERSIONS: frozenset[int] = frozenset({1, 2, 3})

SCAN_HISTORY_FILENAME = "scan_history.csv"

# How far `as_of` may lag `scanned_at` before a row contradicts its own claim.
#
# Second line of defence against a backtest polluting the live log. The primary
# defence is structural -- `record_scan` takes a `path`, so a replay writes to
# its own file and physically cannot reach this one -- but nothing stops a
# future author pointing a replay at the default path by mistake.
#
# A live scan records a bar that completed hours or days ago: a long weekend,
# a market holiday, or a TASE name whose last print is a week old. A replay of
# 2024 records a bar years behind its write time. This threshold is deliberately
# generous so it only fires on the second case.
#
# NOTE this is no longer applied unconditionally -- see `_warn_if_misdeclared`.
# The guard now asks "does this row match what it claims to be?" rather than
# "is this row old?", which is strictly stronger: backfill is *expected* to be
# old, and a row that fails to declare itself still gets checked against this.
#
# It WARNS rather than refuses. Refusing would mean a genuinely stale market
# could silently stop producing history, which is the hole this module exists
# to prevent -- and a hole is worse than a labelled oddity.
REPLAY_SUSPICION_DAYS = 30

# How far back a row may claim to be a gap fill. A "gap fill" naming a date
# from last year is mislabelled, whichever direction the mistake came from.
# Mirrors `config.SCANNER_GAP_FILL_MAX_DAYS` on the dashboard side; kept here
# as its own constant because `scanner/` must not import the dashboard.
GAP_FILL_MAX_LAG_DAYS = 21


class Provenance(str, Enum):
    """How a row came to exist. Not bookkeeping -- a bias marker.

    LIVE and GAP_FILL rows are records of what the system actually saw. A
    BACKFILL row is a reconstruction, and **it carries a survivorship bias that
    the other two do not**:

    A live scan records *why* each name was dropped -- fetch failure,
    insufficient history, below the liquidity floor. A backfill working from
    today's frames sees only the tickers that still exist and still fetch
    *today*. A name delisted last month is not in the universe at all; a name
    whose fetch failed on some past Tuesday has a bar for that Tuesday now. The
    liquidity floor *can* be applied correctly at a historical date, because
    `average_turnover` is point-in-time -- but fetch failures and delistings
    cannot be reconstructed, and those are exactly the exclusions that keep
    survivorship out of an evaluation.

    So an evaluation layer must be able to separate the two, because they have
    different bias properties. Pooling them silently would reintroduce
    survivorship through the back door after all the work spent keeping it out.

    That is why `read_history` defaults to LIVE + GAP_FILL and makes BACKFILL
    an explicit opt-in. A default that included biased rows would rely on every
    caller remembering to exclude them, which is the same trap this module
    rejected for unknown schema versions and for a flag column.

    GAP_FILL is deliberately grouped with LIVE rather than with BACKFILL: those
    are days the scan *missed*, whose data was available at the time, and whose
    rows are exactly what would have been recorded. The distinction that
    matters for bias is "could this row have recorded an exclusion?", and for a
    gap fill within days the answer is effectively yes.
    """

    LIVE = "live"
    GAP_FILL = "gap_fill"
    BACKFILL = "backfill"

    @property
    def is_reconstructed(self) -> bool:
        return self is Provenance.BACKFILL


# What `read_history` returns unless asked otherwise. See `Provenance`.
DEFAULT_PROVENANCE: tuple[Provenance, ...] = (Provenance.LIVE, Provenance.GAP_FILL)

# Rows written before `provenance` existed. Backfill did not exist when they
# were written, so they are necessarily live -- an inference from when the code
# existed, not a guess about the data.
V1_PROVENANCE = Provenance.LIVE


class ScanStatus(str, Enum):
    """What happened to one ticker in one scan.

    A typed value rather than a free-text note so that adding an outcome is a
    visible change at every consumer. The exclusion members correspond exactly
    to the points where `scanner.scan_one` gives up, which used to collapse
    into a bare `None` -- losing the distinction that keeps survivorship bias
    out of a later evaluation.

    `SCORED` means "appeared in the ranking", and that is load-bearing.
    EXCLUDED_NO_USABLE_COMPONENTS exists rather than recording such a ticker as
    SCORED with a NaN composite precisely to protect that meaning: the
    NaN-composite version would be arguably truthful but would oblige every
    consumer to remember a second `composite.notna()` filter, which is the kind
    of trap this package keeps refusing to build.
    """

    SCORED = "scored"
    EXCLUDED_FETCH_FAILED = "excluded_fetch_failed"
    EXCLUDED_INSUFFICIENT_HISTORY = "excluded_insufficient_history"
    EXCLUDED_LIQUIDITY = "excluded_liquidity"
    # A ticker that cleared every gate, was scored, and came back with a NaN
    # composite because no component produced a usable z-score. Not a fetch,
    # history or liquidity failure -- it reached scoring and scoring had
    # nothing to say. `run_scan` used to drop these on `not score.ok` with no
    # record that the name had been considered at all.
    EXCLUDED_NO_USABLE_COMPONENTS = "excluded_no_usable_components"

    @property
    def is_exclusion(self) -> bool:
        return self is not ScanStatus.SCORED


@dataclass(frozen=True)
class Exclusion:
    """A ticker that was considered and dropped, and why.

    `as_of` is the bar the scan was working toward. It can be NaT: a fetch that
    returned nothing has no bar to name, and inventing today's date for it would
    be exactly the wall-clock contamination this module avoids. Such rows are
    still written -- that the name was considered is the information.
    """

    ticker: str
    market: str
    status: ScanStatus
    as_of: pd.Timestamp | None = None
    detail: str = ""

    def __post_init__(self) -> None:
        if not self.status.is_exclusion:
            raise ValueError(f"Exclusion requires an exclusion status, got {self.status!r}")


# Component order is taken from config.WEIGHTS rather than restated, so a
# change to the indicator set cannot leave the schema behind.
COMPONENT_NAMES: tuple[str, ...] = tuple(c.WEIGHTS)

_COMPONENT_SUFFIXES = ("raw", "z", "weight")

COLUMNS: tuple[str, ...] = (
    "schema_version",
    "as_of",
    "ticker",
    "market",
    "status",
    "provenance",
    "composite",
    "components_used",
    "close",
    "volume",
    *(f"{name}_{suffix}" for name in COMPONENT_NAMES for suffix in _COMPONENT_SUFFIXES),
    "weights_version",
    "formula_version",
    "note",
    "scanned_at",
)

# Older headers, kept so files written before a column existed read without
# being reported as damaged. Without these, every read of the existing history
# would log "header does not match the current schema" -- a warning about a
# situation that is expected and correct.
#
# v1 -> v2 added `provenance`. v2 -> v3 added `formula_version`, which sits
# beside `weights_version` because the two answer the same question about
# different halves of a composite: these weights, this arithmetic.
#
# Each version is defined by SUBTRACTING from COLUMNS rather than by a frozen
# literal, so the shared columns cannot drift apart. The order within each
# tuple is what a row's fields are zipped against, so it is load-bearing.
_COLUMNS_BY_VERSION: dict[int, tuple[str, ...]] = {
    1: tuple(c for c in COLUMNS if c not in {"provenance", "formula_version"}),
    2: tuple(c for c in COLUMNS if c != "formula_version"),
    3: COLUMNS,
}

# A CSV couples its header to every row, but this log is append-only -- so once
# the schema widens, a file keeps its original header and later rows simply
# carry more fields. Those lines are "ragged" and a naive reader would reject
# them as damaged. The FIELD COUNT identifies the schema instead, which works
# only while no two versions have the same width.
assert len({len(columns) for columns in _COLUMNS_BY_VERSION.values()}) == len(_COLUMNS_BY_VERSION), (
    "two schema versions share a column count, so a row's width no longer "
    "identifies its schema; add an explicit discriminator before shipping that"
)
_COLUMNS_BY_WIDTH: dict[int, tuple[str, ...]] = {
    len(columns): columns for columns in _COLUMNS_BY_VERSION.values()
}

# Columns a reader should treat as numeric. Everything else is text.
NUMERIC_COLUMNS: tuple[str, ...] = (
    "schema_version",
    "composite",
    "components_used",
    "close",
    "volume",
    *(f"{name}_{suffix}" for name in COMPONENT_NAMES for suffix in _COMPONENT_SUFFIXES),
)

# Serialised appends. Watch mode will call this on a timer while a scan may
# still be finishing, and two interleaved appends would tear a row.
_LOCK = threading.Lock()


def history_path() -> pathlib.Path:
    """Where scan history lives. From config, never hardcoded.

    `config.STORAGE_DIR` is `scanner/data`, which `.gitignore` already covers --
    scan history is per-machine data, not source, and must not be committed.
    """
    return c.STORAGE_DIR / SCAN_HISTORY_FILENAME


def weights_version(weights: dict[str, float] | None = None) -> str:
    """Short deterministic digest of the active weights.

    Self-derived on purpose. A hand-maintained version number would need an
    external table mapping numbers to weight sets, and that table would rot the
    first time someone retuned a weight without updating it. This cannot
    disagree with the weights it describes, because it is computed from them.

    The raw weights are stored on every row as well, so the digest is only a
    convenient group-by key -- nothing needs it to recover what a composite was
    built from.
    """
    active = c.WEIGHTS if weights is None else weights
    canonical = ";".join(f"{name}={active[name]!r}" for name in sorted(active))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]


def _as_of_key(as_of) -> str:
    """`as_of` as an ISO date string, or "" when there is no bar.

    Date only, deliberately. The scanner scores completed daily bars, so the
    bar's time-of-day and timezone carry no information and would only split
    one logical row into several keys.
    """
    if as_of is None:
        return ""
    stamp = pd.Timestamp(as_of)
    if pd.isna(stamp):
        return ""
    return calendar_date(stamp).date().isoformat()


def _number(value) -> str:
    """Format a float for CSV, with NaN written as an empty field.

    Empty rather than the literal "nan" so `read_csv` parses it back as NaN
    without a converter, and so a human scanning the file sees a blank rather
    than a value-looking token.
    """
    if value is None:
        return ""
    try:
        as_float = float(value)
    except (TypeError, ValueError):
        return ""
    if as_float != as_float:  # NaN
        return ""
    return repr(as_float)


def _row_from_score(score: TickerScore, scanned_at: str, provenance: Provenance) -> dict[str, str]:
    row = {
        "schema_version": str(SCHEMA_VERSION),
        "as_of": _as_of_key(score.as_of),
        "ticker": score.ticker,
        "market": score.market,
        "status": ScanStatus.SCORED.value,
        "provenance": provenance.value,
        "composite": _number(score.composite),
        "components_used": str(score.components_used),
        "close": _number(score.close),
        "volume": _number(score.volume),
        "weights_version": weights_version(),
        "formula_version": formula_version(),
        "note": score.note,
        "scanned_at": scanned_at,
    }
    for name in COMPONENT_NAMES:
        component = score.components.get(name)
        row[f"{name}_raw"] = _number(component.raw if component else None)
        row[f"{name}_z"] = _number(component.zscore if component else None)
        row[f"{name}_weight"] = _number(component.weight if component else c.WEIGHTS.get(name))
    return row


def _row_from_exclusion(exclusion: Exclusion, scanned_at: str, provenance: Provenance) -> dict[str, str]:
    """An excluded ticker's row: identity and reason, NaN everywhere else.

    The score columns are left empty rather than zero-filled. A zero composite
    would read as a real, unremarkable score and would be averaged into any
    group statistic; an empty field is excluded from one automatically.
    """
    row = {
        "schema_version": str(SCHEMA_VERSION),
        "as_of": _as_of_key(exclusion.as_of),
        "ticker": exclusion.ticker,
        "market": exclusion.market,
        "status": exclusion.status.value,
        "provenance": provenance.value,
        "composite": "",
        "components_used": "",
        "close": "",
        "volume": "",
        "weights_version": weights_version(),
        "formula_version": formula_version(),
        "note": exclusion.detail,
        "scanned_at": scanned_at,
    }
    for name in COMPONENT_NAMES:
        row[f"{name}_raw"] = ""
        row[f"{name}_z"] = ""
        row[f"{name}_weight"] = ""
    return row


#: The provenance values a default read returns, as plain strings.
_DEFAULT_PROVENANCE_VALUES: frozenset[str] = frozenset(p.value for p in DEFAULT_PROVENANCE)


def _existing_keys(path: pathlib.Path) -> dict[tuple[str, str], set[str]]:
    """Every `(ticker, as_of)` already on file, with the provenances it has.

    IT CARRIES PROVENANCE NOW, and that is debt item 7. This used to return a
    bare set of keys, so dedup was provenance-blind: once a date existed as
    `backfill` -- a reconstruction, excluded from every default read -- a real
    `live` or `gap_fill` row for the same date could never be written. The
    backfill row squatted the key forever and the date stayed invisible to
    measurement. `docs/coverage-2026-10.md` §1 measured the consequence at 9
    interior holes per market, with US 2026-09-14 as the worked example.

    Read with the same tolerance as the public reader: a malformed line is
    skipped, not fatal. A line that cannot be parsed also cannot contribute a
    key, which biases toward writing a duplicate rather than silently dropping
    a row -- the safer direction for an append-only log.
    """
    if not path.exists():
        return {}

    keys: dict[tuple[str, str], set[str]] = {}
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            for record in csv.DictReader(handle):
                ticker, as_of = record.get("ticker"), record.get("as_of")
                if ticker:
                    # A v1 row has no provenance column at all. Treat it as
                    # LIVE: v1 predates backfill entirely, so every v1 row is
                    # something the scan really saw, and reading it as
                    # supersedable would invite a reconstruction to overwrite
                    # the oldest real data in the file.
                    provenance = (record.get("provenance") or Provenance.LIVE.value).strip()
                    keys.setdefault((ticker, as_of or ""), set()).add(provenance)
    # Broad by design: an unreadable history must not stop a scan from
    # recording the rows it just produced.
    except Exception:
        logger.warning("could not read existing scan history at %s", path, exc_info=True)
    return keys


def supersedes(incoming: str, existing: set[str]) -> bool:
    """Whether an `incoming` row adds something the rows already on file do not.

    ONE DIRECTION ONLY, and deliberately the narrowest rule that fixes debt 7:

        backfill on file, live or gap_fill incoming   ->  WRITE
        anything else                                  ->  skip, as before

    A real observation may supersede a reconstruction. Nothing may supersede a
    real observation, and a reconstruction may never be written over anything
    -- so a `backfill` run can still not touch a date the scan already saw,
    which is the property `Provenance` exists to protect.

    Not a full rank ordering. Letting `live` supersede `gap_fill` would churn
    the log for no gain: both are in the default read, both describe a
    completed session, and the second row would change no measurement while
    doubling the rows for that date.
    """
    if incoming not in _DEFAULT_PROVENANCE_VALUES:
        return False
    return not (existing & _DEFAULT_PROVENANCE_VALUES)


def _warn_if_misdeclared(
    rows: Sequence[dict[str, str]], target: pathlib.Path, provenance: Provenance
) -> None:
    """Check each row against what the batch *claims* to be.

    This replaces an unconditional "is this row old?" test, which could not
    survive backfill: a backfilled row is old by definition, so the old guard
    would have fired on every legitimate one and been switched off or widened
    into uselessness.

    Asking "does the data match the claim?" is strictly stronger, because every
    category now has a check rather than one category having all of them:

    * LIVE      -- a lag beyond REPLAY_SUSPICION_DAYS still warns, exactly as
                   before. This is the original case: a backtest replay pointed
                   at the live path. A caller that declares nothing gets LIVE,
                   so an *accidental* replay is caught unchanged. Silencing it
                   requires explicitly claiming BACKFILL, which is no longer an
                   accident.
    * GAP_FILL  -- a lag beyond GAP_FILL_MAX_LAG_DAYS warns. A "gap fill"
                   naming a date from last year is mislabelled whichever
                   direction the mistake came from, and that check did not
                   exist before.
    * BACKFILL  -- no lag check; being old is the point. Its protection is that
                   it cannot be reached without asking for it by name.
    """
    if provenance is Provenance.BACKFILL:
        return

    limit = REPLAY_SUSPICION_DAYS if provenance is Provenance.LIVE else GAP_FILL_MAX_LAG_DAYS
    stale: list[int] = []
    for row in rows:
        if not row["as_of"] or not row["scanned_at"]:
            continue
        lag = (pd.Timestamp(row["scanned_at"]).tz_localize(None) - pd.Timestamp(row["as_of"])).days
        if lag > limit:
            stale.append(lag)
    if not stale:
        return

    if provenance is Provenance.LIVE:
        logger.warning(
            "scan history: %d of %d row(s) declared '%s' have an as_of more than %d days behind "
            "the write (worst: %d days) while writing to %s -- a live scan records a recent bar, "
            "so this looks like a replay. A backtest should write to its own path, or declare "
            "provenance=BACKFILL if these rows are a deliberate reconstruction.",
            len(stale),
            len(rows),
            provenance.value,
            limit,
            max(stale),
            target,
        )
    else:
        logger.warning(
            "scan history: %d of %d row(s) declared '%s' have an as_of more than %d days behind "
            "the write (worst: %d days) while writing to %s -- a gap fill covers days recently "
            "missed, so these are mislabelled and are probably a backfill.",
            len(stale),
            len(rows),
            provenance.value,
            limit,
            max(stale),
            target,
        )


def _phantom_rows(rows: Sequence[dict[str, str]]) -> set[tuple]:
    """Rule A over rows about to be written. Keys are `(market, as_of-string)`.

    Volume is still CSV text here, so an empty field (an exclusion row) becomes
    None rather than 0.0 -- which is what keeps a batch of pure fetch failures
    from being mistaken for a session that did not happen.
    """

    def volume_of(row: dict[str, str]) -> float | None:
        text = row.get("volume", "")
        try:
            return float(text) if text else None
        except (TypeError, ValueError):
            return None

    return phantom_group_keys((row["market"], row["as_of"], volume_of(row)) for row in rows)


def _block_phantom_rows(
    rows: list[dict[str, str]], candidates: Sequence[dict[str, str]]
) -> tuple[list[dict[str, str]], int]:
    """Refuse to write a session in which every name traded zero volume.

    WHY THIS BLOCKS THE WRITE rather than only being filtered on read, as it
    was when the rule was introduced: a phantom row SQUATS ON ITS KEY. Dedup in
    `_existing_keys` reads the raw file and knows nothing about validity, and
    `scanner._recorded_dates` deliberately reads with
    `include_invalid_sessions=True`. So once a phantom row exists for
    `(POLI.TA, 2026-09-18)`, no later scan and no backfill can ever write a
    real row for that key -- not if the exchange republishes, not if the
    provider corrects it. Read-time exclusion hides the bad row; it cannot
    recover the good one. That is data loss, not noise.

    NOTHING IS WRITTEN FOR A BLOCKED SESSION -- not even an exclusion row, and
    that is deliberate. This module's survivorship rule exists so a CANDIDATE
    that was considered and rejected leaves a trace, which is what stops an
    evaluation layer from silently seeing only the names that made it. A
    phantom session is not a rejected candidate: it is a session that did not
    occur, so there is no survivor to be biased toward and nothing about the
    universe is hidden by staying silent. Writing an exclusion row here would
    also re-create the exact key-squat described above, since an exclusion row
    occupies `(ticker, as_of)` just as a scored one does. Do not "restore" it.

    The verdict is computed over `candidates` -- every row submitted -- while
    only `rows` (the post-dedup survivors) are filtered. `record_scan` judges
    the batch it is handed; every production caller submits a full market
    universe, which is the unit at which the signature is unambiguous.
    """
    if not rows:
        return rows, 0

    phantom = _phantom_rows(candidates)
    if not phantom:
        return rows, 0

    kept = [row for row in rows if (row["market"], row["as_of"]) not in phantom]
    blocked = len(rows) - len(kept)
    if blocked:
        logger.warning(
            "scan history: REFUSED to write %d row(s) across %d session(s) in which every "
            "name traded zero volume -- a session that did not happen: %s. Nothing is "
            "recorded for these dates, so a real bar can still be written if one appears.",
            blocked,
            len({(market, as_of) for market, as_of in phantom}),
            ", ".join(f"{market}@{as_of}" for market, as_of in sorted(phantom)),
        )
    return kept, blocked


@dataclass(frozen=True)
class WriteOutcome:
    """What one `record_scan` call actually did, counted per market.

    WHY THIS EXISTS AS A RETURN VALUE. `record_scan` returns a row count, so
    "wrote nothing because the exchange has published no new bar" and "wrote
    nothing because the scan produced nothing" are the same integer: 0. The
    distinction was computed here and only ever logged, which is precisely what
    made the 2026-10-07 absence of Israeli rows look like a defect for three
    days. It was dedup working correctly: at 05:32 UTC Yahoo's TASE data still
    ended 2026-10-05, a date already on file, so all 24 rows were skipped.

    `by_market` is the part a UI needs: a scan covers both markets in one call
    and they routinely disagree, with one advancing while the other is entirely
    deduped. Keyed by market, each value carrying `written`, `deduped` and
    `blocked`.
    """

    provenance: str
    written: int
    deduped: int
    blocked: int
    by_market: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def nothing_new(self) -> bool:
        """The whole batch was already on file. Not "the scan failed"."""
        return self.written == 0 and self.deduped > 0

    def market_deduped(self, market: str) -> bool:
        """This market was scanned and every one of its rows already existed."""
        counts = self.by_market.get(market)
        return bool(counts and counts["written"] == 0 and counts["deduped"] > 0)


def _count_by_market(
    written: Sequence[dict[str, str]],
    deduped: Sequence[dict[str, str]],
    blocked: Sequence[dict[str, str]],
) -> dict[str, dict[str, int]]:
    """Per-market tallies of one write, over the markets that appear in it."""
    counts: dict[str, dict[str, int]] = {}
    for name, group in (("written", written), ("deduped", deduped), ("blocked", blocked)):
        for row in group:
            counts.setdefault(row["market"], {"written": 0, "deduped": 0, "blocked": 0})[name] += 1
    return counts


def record_scan(
    scores: Sequence[TickerScore] = (),
    exclusions: Sequence[Exclusion] = (),
    path: pathlib.Path | None = None,
    provenance: Provenance = Provenance.LIVE,
) -> int:
    """Append one row per ticker. Returns how many rows were written.

    The row count, for every caller that only needs it.
    `record_scan_detail` is the same write with the per-market breakdown, and
    is what a screen should use -- see `WriteOutcome` for why 0 is ambiguous.
    """
    return record_scan_detail(scores, exclusions, path, provenance).written


def record_scan_detail(
    scores: Sequence[TickerScore] = (),
    exclusions: Sequence[Exclusion] = (),
    path: pathlib.Path | None = None,
    provenance: Provenance = Provenance.LIVE,
) -> WriteOutcome:
    """Append one row per ticker. Returns what the write did, per market.

    Idempotent on `(ticker, as_of)`: a row whose key is already on file is
    skipped, so re-running a scan over the same completed bar adds nothing. The
    guard lives here rather than at the call site so a caller cannot forget it
    -- the same reasoning as `forecast_monitor.record_forecast`.

    `provenance` defaults to LIVE deliberately. A caller that does not declare
    itself is treated as claiming to be a real-time scan and is checked against
    that claim, so an accidental replay still trips the guard. See `Provenance`
    for why the distinction is a bias marker rather than bookkeeping.

    Never raises. A storage failure costs the caller its history for this scan,
    which is bad; aborting the scan the user asked for would be worse. Failures
    are logged with a stack trace and reported as an empty outcome -- which is
    distinguishable from a fully-deduped one, because that has `deduped > 0`.
    """
    target = path or history_path()
    scanned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    label = provenance.value if isinstance(provenance, Provenance) else str(provenance)

    try:
        with _LOCK:
            existing = _existing_keys(target)
            rows: list[dict[str, str]] = []
            seen: set[tuple[str, str]] = set()

            candidates: list[dict[str, str]] = []
            deduped: list[dict[str, str]] = []
            for item in (*scores, *exclusions):
                if isinstance(item, TickerScore):
                    row = _row_from_score(item, scanned_at, provenance)
                else:
                    row = _row_from_exclusion(item, scanned_at, provenance)
                # Every candidate feeds the phantom test, INCLUDING the ones
                # dedup is about to drop. The test asks whether a whole market
                # traded, and a batch thinned by dedup is not the market -- three
                # leftover tickers that happen to be halted would look identical
                # to a dead session.
                candidates.append(row)
                key = (row["ticker"], row["as_of"])
                # `seen` catches a duplicate inside this same batch, which
                # `existing` cannot -- nothing has been written yet.
                #
                # `supersedes` is debt item 7: a live or gap_fill row IS
                # written over a key that exists only as backfill, because a
                # reconstruction must not keep a real observation out of the
                # log forever. Everything else dedups exactly as it did.
                on_file = existing.get(key)
                if key in seen or (on_file is not None and not supersedes(row["provenance"], on_file)):
                    deduped.append(row)
                    continue
                seen.add(key)
                rows.append(row)

            survivors, blocked = _block_phantom_rows(rows, candidates)
            kept_keys = {(row["ticker"], row["as_of"]) for row in survivors}
            blocked_rows = [row for row in rows if (row["ticker"], row["as_of"]) not in kept_keys]
            rows = survivors
            skipped = len(deduped)
            outcome = WriteOutcome(
                provenance=label,
                written=len(rows),
                deduped=skipped,
                blocked=blocked,
                by_market=_count_by_market(rows, deduped, blocked_rows),
            )
            if not rows:
                if skipped:
                    logger.info("scan history: all %d row(s) already recorded, nothing to append", skipped)
                return outcome

            _warn_if_misdeclared(rows, target, provenance)

            target.parent.mkdir(parents=True, exist_ok=True)
            is_new = not target.exists() or target.stat().st_size == 0
            # Append, never rewrite: a plain append cannot damage the rows
            # already on disk, whereas a read-modify-write can lose all of them.
            with target.open("a", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="raise")
                if is_new:
                    writer.writeheader()
                writer.writerows(rows)

            logger.info(
                "scan history: appended %d row(s) to %s%s",
                len(rows),
                target,
                f" ({skipped} already recorded)" if skipped else "",
            )
            return outcome
    # Broad by design: see the docstring. A lost row must not become a lost scan.
    except Exception:
        logger.error("scan history: failed to record %d row(s)", len(scores) + len(exclusions), exc_info=True)
        return WriteOutcome(provenance=label, written=0, deduped=0, blocked=0)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
# Column -> pandas dtype for a read-back frame.
#
# Every measurement is float64, including the two that are integral in value
# (`schema_version`, `components_used`). One rule with no exceptions, chosen
# over nullable `Int64` deliberately: exclusion rows have no component count,
# so the column must be nullable, and NaN-in-float64 is the nullable numeric
# that every pandas operation handles without extension-dtype edge cases. An
# evaluation layer calling `.mean()`, `.corr()` or `.groupby()` should not have
# to know which columns are extension types.
_TEXT_COLUMNS: tuple[str, ...] = ("ticker", "market", "weights_version", "formula_version", "note")

# Categorical columns with a closed vocabulary, rendered as pandas Categoricals
# so a groupby surfaces zero-count values instead of dropping them.
_CATEGORICAL_COLUMNS: dict[str, tuple[str, ...]] = {
    "status": tuple(s.value for s in ScanStatus),
    "provenance": tuple(p.value for p in Provenance),
}

# Datetime resolution, pinned rather than inferred. pandas 2 picks a unit from
# the input, and `to_datetime` on ISO date strings yields datetime64[us] --
# which would not match the datetime64[ns] of an empty frame built from
# `pd.Series(dtype=...)`. An evaluation layer concatenating a fresh read onto a
# stored one, or asserting on dtypes, should not see the resolution change
# depending on whether the file happened to have rows in it.
_DATETIME_DTYPE = "datetime64[ns]"
_DATETIME_UTC_DTYPE = "datetime64[ns, UTC]"


def _empty_frame() -> pd.DataFrame:
    """A zero-row frame with the real columns and dtypes.

    Returned when there is no history file. A caller writing groupbys against
    scan history should not need an "is there any history yet" special case --
    an empty frame with the right shape composes; None or an exception does not.
    """
    frame = pd.DataFrame({column: pd.Series(dtype="float64") for column in NUMERIC_COLUMNS})
    for column in _TEXT_COLUMNS:
        frame[column] = pd.Series(dtype="object")
    frame["as_of"] = pd.Series(dtype=_DATETIME_DTYPE)
    frame["scanned_at"] = pd.Series(dtype=_DATETIME_UTC_DTYPE)
    for column, categories in _CATEGORICAL_COLUMNS.items():
        frame[column] = pd.Series(dtype=pd.CategoricalDtype(list(categories)))
    return frame[list(COLUMNS)]


def _read_records(path: pathlib.Path) -> tuple[list[dict[str, str]], list[str]]:
    """Parse the file line by line, tolerating damage. Returns (rows, problems).

    Deliberately not `pd.read_csv(on_bad_lines="skip")`: that skips silently and
    cannot say *which* line it dropped. A corrupted row in an irreplaceable log
    is exactly the thing worth naming, so this reads with the `csv` module and
    reports line numbers.

    Two kinds of damage, handled differently on purpose:

    * **Structurally broken line** (wrong field count -- a torn write, an
      embedded newline): skipped entirely. The fields may be shifted, so
      nothing on the line can be trusted; a shifted row could put a price in
      the `ticker` column and would poison a groupby rather than just add a
      NaN.
    * **Unrecognised `schema_version`**: skipped. A version bump means the
      column set changed, so coercing such a row into today's shape would
      either misalign fields or silently drop the ones today's reader does not
      know about. Skipping is not deleting -- the row stays on disk, and a
      future reader that understands it will see it once
      KNOWN_SCHEMA_VERSIONS grows. The alternative designs are worse: raising
      makes one bad row take down an evaluation run, and returning the row
      behind a flag column relies on every caller remembering to filter on it,
      which is the trap rather than the fix.

    An individually unparseable *value* in an otherwise well-formed row is NOT
    handled here -- see `_typed_frame`. That row keeps its trustworthy ticker
    and date and loses only the bad field.
    """
    problems: list[str] = []
    rows: list[dict[str, str]] = []

    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration:
            return [], []

        if tuple(header) not in set(_COLUMNS_BY_VERSION.values()):
            # Not fatal: map by name and let missing columns fill as blank, so a
            # file written by a different column *order* still reads.
            unexpected = sorted(set(header) - set(COLUMNS))
            missing = sorted(set(COLUMNS) - set(header))
            logger.warning(
                "scan history: header does not match the current schema "
                "(missing %s, unexpected %s); reading by column name",
                missing or "none",
                unexpected or "none",
            )

        for line_number, raw in enumerate(reader, start=2):
            if not raw or all(field == "" for field in raw):
                continue  # a blank line is not damage
            # Match the row to a schema by its width, not to the header. An
            # append-only file that outlived a schema change legitimately holds
            # rows of two widths under one header, and rejecting the newer ones
            # would silently discard every row written since the change.
            columns = _COLUMNS_BY_WIDTH.get(len(raw))
            if columns is None:
                problems.append(
                    f"line {line_number}: {len(raw)} field(s) matches no known schema "
                    f"(expected one of {sorted(_COLUMNS_BY_WIDTH)}) -- structurally broken, skipped"
                )
                continue

            record = dict(zip(columns, raw, strict=True))
            version_text = record.get("schema_version", "")
            try:
                version = int(float(version_text))
            except (TypeError, ValueError):
                problems.append(f"line {line_number}: unreadable schema_version {version_text!r}, skipped")
                continue
            if version not in KNOWN_SCHEMA_VERSIONS:
                problems.append(
                    f"line {line_number}: schema_version {version} is not one of "
                    f"{sorted(KNOWN_SCHEMA_VERSIONS)}, skipped rather than coerced"
                )
                continue

            row = {column: record.get(column, "") for column in COLUMNS}
            if not row["provenance"]:
                # A v1 row predates the column. Backfill did not exist when
                # it was written, so it is necessarily live -- an inference
                # from when the code existed, not a guess about the data.
                row["provenance"] = V1_PROVENANCE.value
            rows.append(row)

    return rows, problems


def _typed_frame(rows: list[dict[str, str]]) -> pd.DataFrame:
    """Assemble parsed rows into a tidy frame with real dtypes.

    Empty fields become NaN/NaT, never the string "". A single unparseable
    value is coerced to NaN and logged with its column, rather than discarding
    the whole row: unlike a structurally broken line, a well-formed row with one
    bad float still has a trustworthy ticker and as_of.
    """
    if not rows:
        return _empty_frame()

    frame = pd.DataFrame(rows, columns=list(COLUMNS))

    for column in NUMERIC_COLUMNS:
        text = frame[column].astype("object").where(frame[column].astype(str) != "", other=None)
        converted = pd.to_numeric(text, errors="coerce")
        lost = int(text.notna().sum() - converted.notna().sum())
        if lost:
            logger.warning("scan history: %d unparseable value(s) in %r coerced to NaN", lost, column)
        frame[column] = converted.astype("float64")

    for column in _TEXT_COLUMNS:
        frame[column] = frame[column].replace("", None).astype("object")

    # Date only, tz-naive: the scanner scores completed daily bars, so a bar's
    # time-of-day carries no information. An exclusion with no bar to name
    # (a fetch that returned nothing) becomes NaT.
    frame["as_of"] = pd.to_datetime(frame["as_of"].replace("", None), errors="coerce").astype(_DATETIME_DTYPE)
    frame["scanned_at"] = pd.to_datetime(
        frame["scanned_at"].replace("", None), errors="coerce", utc=True
    ).astype(_DATETIME_UTC_DTYPE)

    for column, categories in _CATEGORICAL_COLUMNS.items():
        unknown = sorted(set(frame[column].dropna().unique()) - set(categories) - {""})
        if unknown:
            # Surfaced rather than left to become a silent NaN under the categorical.
            logger.warning("scan history: unrecognised %s value(s) %s become NaN", column, unknown)
        frame[column] = pd.Categorical(frame[column], categories=list(categories))

    return frame[list(COLUMNS)]


#: How authoritative each provenance is when one `(ticker, as_of)` has more
#: than one. Only ever used to CHOOSE between rows already on file -- the
#: write side uses `supersedes`, which is narrower.
_PROVENANCE_RANK: dict[str, int] = {
    Provenance.LIVE.value: 2,
    Provenance.GAP_FILL.value: 1,
    Provenance.BACKFILL.value: 0,
}


def _resolve_superseded(frame: pd.DataFrame) -> pd.DataFrame:
    """One row per `(ticker, as_of)` when a real observation superseded a
    reconstruction.

    THE OTHER HALF OF DEBT 7. Once `supersedes` lets a `live` row be written
    for a date that existed only as `backfill`, the file legitimately holds
    two rows for that key. A default read never sees the problem -- backfill
    is filtered out before this runs -- but an all-provenance read would
    return the same bar twice, and an evaluation layer that pooled them would
    double-count it.

    Keeps the highest-ranked provenance present: live over gap_fill over
    backfill. The dropped row stays on disk; this is a read-time choice, not
    a deletion, and the append-only contract is untouched.

    NO-OP ON TODAY'S DATA, and that is checked rather than assumed: the real
    file has zero duplicate keys, so every read returns exactly what it
    returned before this existed. The function only starts doing anything once
    a write has superseded something.

    Rows with no `as_of` are left alone. They are fetch failures that never
    reached a bar, several can legitimately share a ticker, and collapsing
    them would hide exactly the repeated failure worth seeing.
    """
    if frame.empty or len(frame) < 2:
        return frame

    dated = frame["as_of"].notna()
    if not dated.any():
        return frame

    candidates = frame[dated]
    keyed = candidates.groupby(["ticker", "as_of"], dropna=False, observed=True)["provenance"]
    contested = keyed.transform("size") > 1
    if not contested.any():
        return frame

    rank = candidates["provenance"].astype(str).map(_PROVENANCE_RANK).fillna(-1)
    best = rank.groupby([candidates["ticker"], candidates["as_of"]], observed=True).transform("max")
    # Keep uncontested rows untouched, and among contested ones only those at
    # the winning rank. A tie -- two rows of the SAME provenance -- is a real
    # duplicate and is left alone for `duplicate_keys` to report, because
    # silently picking one would hide a defect this module has a check for.
    keep_dated = (~contested) | (rank >= best)

    keep = pd.Series(True, index=frame.index)
    keep.loc[candidates.index] = keep_dated
    return frame[keep]


def duplicate_keys(frame: pd.DataFrame | None = None, *, path: pathlib.Path | None = None) -> pd.DataFrame:
    """`(ticker, as_of)` keys that appear more than once, with their counts.

    Empty means the writer's idempotency guarantee holds for this file. This
    exists so the guarantee is *verifiable from the data* rather than only
    promised by `record_scan` -- a hand-edit, a botched merge, a restored
    backup appended twice, or two processes writing to the same path can all
    produce a duplicate that `record_scan` never saw. An evaluation layer that
    double-counts a ticker-date silently overweights it.

    `read_history` already calls this on every read and logs a warning, so a
    caller cannot miss a duplicate by forgetting to check. Use this directly to
    see *which* keys are affected.
    """
    if frame is None:
        frame = read_history(path=path)
    if frame.empty:
        return pd.DataFrame({"ticker": [], "as_of": [], "rows": []})

    counts = frame.groupby(["ticker", "as_of"], dropna=False, observed=True).size().reset_index(name="rows")
    repeated = counts[counts["rows"] > 1].reset_index(drop=True)
    if repeated.empty or "provenance" not in frame.columns:
        return repeated

    # A key with two DIFFERENT provenances is expected since debt 7 was fixed:
    # a live row superseding a backfill one is the fix working, and
    # `_resolve_superseded` already hides the loser from every read. A key
    # with the SAME provenance twice is still a defect -- a hand-edit, a
    # botched merge, a backup appended twice -- and is what this reports.
    distinct = (
        frame.groupby(["ticker", "as_of"], dropna=False, observed=True)["provenance"]
        .nunique()
        .reset_index(name="provenances")
    )
    merged = repeated.merge(distinct, on=["ticker", "as_of"], how="left")
    genuine = merged[merged["rows"] > merged["provenances"]]
    return genuine[["ticker", "as_of", "rows"]].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Invalid sessions
# ---------------------------------------------------------------------------
# Two defects put rows in this log that do not describe a completed trading
# session. They need two different mechanisms, because only one of them leaves
# a signature in the data:
#
# * PHANTOM SESSION -- the provider emits a bar for a day the exchange did not
#   trade: the previous session's Close carried forward, Volume 0. Every name
#   in the market is hit at once, so the signature is exact and needs no
#   constant, no calendar and no clock. `_phantom_session_keys` derives it, so
#   a future phantom day is excluded the moment it is read and nothing here
#   has to be edited.
#
# * PARTIAL SESSION -- a scan that ran while the market was still open. The bar
#   is real and its volume is real, it is merely incomplete. Nothing on the row
#   says so, so this one has to be written down: `QUARANTINED_SESSIONS`.
#
# Both are applied by `read_history` on by default. A correctness filter that
# each caller has to remember is the trap this module already rejected for
# unknown schema versions and for a flag column.


@dataclass(frozen=True)
class QuarantinedSession:
    """One `(market, as_of)` known bad for a reason the data cannot show.

    `reason` carries the evidence, not a label. "partial session" on its own is
    unfalsifiable a year from now; the measurement that established it is what
    lets a later reader check the claim or throw it out.
    """

    market: str
    as_of: str  # ISO date, matching what `_as_of_key` writes
    reason: str


# THIS LIST IS DESIGNED NOT TO GROW.
#
# A partial session is a WRITE-time failure. The fix for it is the
# close-of-session guard, which refuses to write the row at all. This entry
# exists only because that guard did not exist when the row was written, and
# the log cannot be rewritten to remove it.
#
# So a SECOND entry appearing here is not routine maintenance -- it is evidence
# that the write-time guard failed or was bypassed, and the guard is what
# should be fixed. Adding an entry to quiet the symptom converts a broken guard
# into a permanent manual chore, and the chore will be forgotten long before
# the guard is.
#
# Phantom sessions do NOT belong here: `_phantom_session_keys` catches them
# from the data alone. IL 2026-09-11 and IL 2026-09-18 are both phantom Fridays
# and are deliberately absent -- verified caught by the rule, not by this list.
QUARANTINED_SESSIONS: tuple[QuarantinedSession, ...] = (
    QuarantinedSession(
        market="IL",
        as_of="2026-09-15",
        reason=(
            "partial session: written 2026-09-15 08:19 UTC (11:19 Asia/Jerusalem) while "
            "TASE was still trading, so every bar is a mid-session snapshot. Volumes are "
            "5.8-25.9% of each name's own 20-day median, all 24 names in the same "
            "direction -- a distortion with a known sign, not noise. Not detectable from "
            "the row itself: the bar is real and its volume is non-zero."
        ),
    ),
)

_PHANTOM_REASON = (
    "phantom session: every row in the group has zero volume, which no real exchange "
    "session produces across an entire market -- the provider emitted a bar for a day "
    "that did not trade, carrying the previous session's Close forward"
)


def _phantom_session_keys(frame: pd.DataFrame) -> set[tuple[str, pd.Timestamp]]:
    """`(market, as_of)` groups in which EVERY row has zero volume.

    Group-level, never per-row, and that is the whole point. One name can
    legitimately print zero volume on a real session -- a halt, a suspension, a
    thin name that simply did not trade that day -- and dropping that row would
    delete a true observation. A whole market at zero on one date is not a
    quiet day; it is a day that did not happen. The group is the smallest unit
    at which the signature is unambiguous.

    Rows with no `as_of` are dropped first. A fetch failure that never reached a
    bar belongs to no session, and letting NaT form a group would invent one.

    The predicate is "the group is non-empty AND every row has a non-NaN volume
    equal to 0", not the looser "no row has a non-zero volume". Exclusion rows
    carry NaN volume (see `_row_from_exclusion`) and `NaN != 0` is true, so the
    loose phrasing would call a group of pure exclusions a phantom session. It
    is not one -- it is a day on which nothing could be fetched, which is a
    different fact about a different failure, and it has its own `status`.
    """
    dated = frame[frame["as_of"].notna()]
    if dated.empty:
        return set()
    return phantom_group_keys(zip(dated["market"], dated["as_of"], dated["volume"], strict=True))


def phantom_group_keys(records: Iterable[tuple[object, object, object]]) -> set[tuple]:
    """Rule A itself: `(market, as_of)` groups in which every row has zero volume.

    THE ONE IMPLEMENTATION, shared by the read path (`_phantom_session_keys`)
    and the write path (`_phantom_rows`). Two copies of one rule is how they
    drift apart, and this module already says so about the liquidity gate.

    Deliberately generic over the `as_of` type. The reader holds Timestamps and
    the writer holds ISO date strings, and forcing either to convert just to
    share a predicate would add a coercion step that could itself be wrong.
    Grouping only needs the keys to be hashable and comparable to themselves.

    `records` is `(market, as_of, volume)` triples. Rows with no `as_of` are
    skipped: they belong to no session, and letting a missing date form a group
    would invent one.
    """
    groups: dict[tuple, list[object]] = {}
    for market, as_of, volume in records:
        if as_of is None or as_of == "" or pd.isna(as_of):
            continue
        groups.setdefault((str(market), as_of), []).append(volume)

    return {
        key
        for key, volumes in groups.items()
        if volumes and all(v is not None and not pd.isna(v) and float(v) == 0.0 for v in volumes)
    }


def _quarantined_session_keys() -> set[tuple[str, pd.Timestamp]]:
    """`QUARANTINED_SESSIONS` as comparable keys.

    No coercion needed on the frame side: `as_of` is written by `_as_of_key` as
    a plain ISO date and read back tz-naive and normalised, so a bare
    `pd.Timestamp("YYYY-MM-DD")` compares equal to it directly.
    """
    return {(entry.market, pd.Timestamp(entry.as_of)) for entry in QUARANTINED_SESSIONS}


def invalid_sessions(frame: pd.DataFrame | None = None, *, path: pathlib.Path | None = None) -> pd.DataFrame:
    """Every session the default read drops, with the rule and the reason.

    The audit counterpart to `read_history(include_invalid_sessions=True)`:
    that hands back the rows, this says which sessions they belong to and why
    each one is excluded. Empty means the default read is returning everything
    on file.

    A session appearing under `phantom+quarantine` is worth acting on: the
    quarantine entry is redundant, because the rule already catches that date
    from the data, and it should be deleted rather than left to imply that the
    written-down list is load-bearing when it is not.

    Only sessions PRESENT in `frame` are reported. A quarantine entry naming a
    date this file does not cover has excluded nothing, and listing it would
    make every read of an unrelated history claim an exclusion it never made --
    the same reason `read_history` names its `excluded_sessions` from the rows
    it actually dropped.
    """
    if frame is None:
        frame = read_history(path=path, provenance=list(Provenance), include_invalid_sessions=True)

    present = {
        (str(market), pd.Timestamp(as_of))
        for market, as_of in zip(frame["market"], frame["as_of"], strict=True)
        if pd.notna(as_of)
    }

    found: dict[tuple[str, pd.Timestamp], tuple[str, str]] = dict.fromkeys(
        _phantom_session_keys(frame), ("phantom", _PHANTOM_REASON)
    )
    for entry in QUARANTINED_SESSIONS:
        key = (entry.market, pd.Timestamp(entry.as_of))
        if key not in present:
            continue
        if key in found:
            found[key] = ("phantom+quarantine", f"{_PHANTOM_REASON}; ALSO quarantined: {entry.reason}")
        else:
            found[key] = ("quarantine", entry.reason)

    if not found:
        return pd.DataFrame({"market": [], "as_of": [], "rule": [], "reason": []})

    return pd.DataFrame(
        [
            {"market": market, "as_of": as_of, "rule": rule, "reason": reason}
            for (market, as_of), (rule, reason) in sorted(found.items())
        ]
    )


def read_history(
    path: pathlib.Path | None = None,
    *,
    ticker: str | Sequence[str] | None = None,
    market: str | None = None,
    status: ScanStatus | str | Sequence[ScanStatus | str] | None = None,
    provenance: Provenance | str | Sequence[Provenance | str] | None = None,
    start=None,
    end=None,
    include_invalid_sessions: bool = False,
) -> pd.DataFrame:
    """Scan history as a tidy DataFrame, filtered as asked.

    Never raises and never returns None. A missing file gives an empty frame
    with the correct columns and dtypes; a damaged file gives every row that
    could be read, with the dropped lines logged by number.

    Filters are the four an evaluation layer needs before it can do anything
    else -- which name, which market, which outcome, which period. Anything
    trivially expressible on the result (top-N, sort order, a composite
    threshold) is deliberately absent: wrapping pandas in a narrower pandas
    helps nobody.

    `start`/`end` are inclusive and compare against `as_of`, not `scanned_at`.
    Rows with a NaT `as_of` (a fetch failure that never reached a bar) cannot
    satisfy a date range and are excluded by one -- an unfiltered read is the
    way to see them.

    **`provenance` defaults to LIVE + GAP_FILL, excluding BACKFILL.** That is
    not a convenience default: backfilled rows carry a survivorship bias the
    others do not (see `Provenance`), and an evaluation layer that pooled them
    would contaminate the one answer this project needs. Including them is an
    explicit act -- pass `provenance=list(Provenance)` for everything, or
    `provenance=Provenance.BACKFILL` for those alone. A default that included
    them would rely on every caller remembering to exclude them, which is the
    trap this module rejected for unknown schema versions and for a flag
    column.

    **Rows belonging to an invalid session are excluded by default.** A phantom
    session (a day the exchange did not trade, detected from the data) and a
    quarantined session (a scan that ran mid-session, written down because the
    data cannot show it) both describe something other than a completed bar,
    and a measurement layer that averaged them in would be measuring an
    artefact. Pass `include_invalid_sessions=True` to get the raw file back --
    that is for auditing what is physically on disk, not for measurement. See
    `QUARANTINED_SESSIONS` and `invalid_sessions`.

    Diagnostics from the read are attached to `frame.attrs`:
    `skipped_lines` (list of messages), `duplicate_key_count`, and
    `excluded_sessions` (list of `"MARKET@DATE (rule)"`). `attrs` is
    best-effort -- pandas does not propagate it through every operation -- so
    the same information is always logged as well.

    The exclusion logs at INFO rather than WARNING, unlike a damaged line. A
    skipped line is unexpected and someone should look at it; an excluded
    session is a known defect being handled correctly, and warning on every
    read would train the reader to ignore the channel that carries the
    unexpected one.
    """
    target = path or history_path()

    problems: list[str] = []
    if not target.exists():
        frame = _empty_frame()
    else:
        try:
            rows, problems = _read_records(target)
            frame = _typed_frame(rows)
        # Broad by design: an unreadable history must degrade to "no history",
        # not take down whatever asked for it.
        except Exception:
            logger.error("scan history: could not read %s", target, exc_info=True)
            frame = _empty_frame()

    for problem in problems:
        logger.warning("scan history: %s", problem)
    if problems:
        logger.warning(
            "scan history: skipped %d damaged line(s) in %s; the remaining %d row(s) were read",
            len(problems),
            target,
            len(frame),
        )

    duplicates = duplicate_keys(frame)
    if not duplicates.empty:
        logger.warning(
            "scan history: %d (ticker, as_of) key(s) appear more than once -- "
            "an evaluation layer would double-count these: %s",
            len(duplicates),
            ", ".join(f"{row.ticker}@{row.as_of:%Y-%m-%d}" for row in duplicates.itertuples()),
        )

    frame.attrs["skipped_lines"] = problems
    frame.attrs["duplicate_key_count"] = len(duplicates)

    # Provenance first, and the invalid-session exclusion immediately after it,
    # BEFORE ticker/market/status. The order is load-bearing, not tidiness:
    #
    # * The phantom rule is a statement about a whole (market, as_of) group, so
    #   it has to see the whole group. Run after `ticker=` it would see a
    #   one-row group and drop a single legitimately-halted name -- exactly the
    #   per-row behaviour the rule exists to avoid, reintroduced by a caller's
    #   filter. Run after `status=SCORED` it would see a group stripped of its
    #   exclusion rows and could reach a different verdict on the same date than
    #   an unfiltered read of the same file.
    # * After the provenance filter, though, deliberately. One `as_of` can hold
    #   rows of more than one provenance, and grouping across them would let a
    #   backfilled row decide the verdict on a live one the caller asked to see
    #   separately.
    #
    # `start`/`end` stay last: they can only remove whole dates, so they cannot
    # split a group either way, and leaving them put keeps the diff small.

    # Applied unconditionally: `None` means the safe default, never "no filter".
    wanted_provenance = DEFAULT_PROVENANCE if provenance is None else provenance
    if isinstance(wanted_provenance, (str, Provenance)):
        wanted_provenance = [wanted_provenance]
    frame = frame[
        frame["provenance"].isin(
            [p.value if isinstance(p, Provenance) else str(p) for p in wanted_provenance]
        )
    ]
    frame = _resolve_superseded(frame)

    excluded: list[str] = []
    if not include_invalid_sessions and not frame.empty:
        phantom = _phantom_session_keys(frame)
        quarantined = _quarantined_session_keys()
        invalid = phantom | quarantined
        if invalid:
            pairs = pd.MultiIndex.from_arrays([frame["market"], frame["as_of"]])
            drop = pairs.isin(invalid)
            if drop.any():
                # Named from the rows actually dropped, not from `invalid`: a
                # quarantine entry for a date this read does not cover should
                # not be reported as though it had excluded something.
                dropped = frame[drop]
                present = sorted(
                    {
                        (str(m), pd.Timestamp(d))
                        for m, d in zip(dropped["market"], dropped["as_of"], strict=True)
                    }
                )
                excluded = [
                    f"{m}@{d:%Y-%m-%d} ({'phantom' if (m, d) in phantom else 'quarantine'})"
                    for m, d in present
                ]
                logger.info(
                    "scan history: excluded %d row(s) from %d invalid session(s): %s",
                    int(drop.sum()),
                    len(excluded),
                    ", ".join(excluded),
                )
                frame = frame[~drop]
    frame.attrs["excluded_sessions"] = excluded

    if ticker is not None:
        wanted = [ticker] if isinstance(ticker, str) else list(ticker)
        frame = frame[frame["ticker"].isin(wanted)]
    if market is not None:
        frame = frame[frame["market"] == market]
    if status is not None:
        values = [status] if isinstance(status, (str, ScanStatus)) else list(status)
        wanted_status = [s.value if isinstance(s, ScanStatus) else str(s) for s in values]
        frame = frame[frame["status"].isin(wanted_status)]

    if start is not None:
        frame = frame[frame["as_of"] >= pd.Timestamp(start)]
    if end is not None:
        frame = frame[frame["as_of"] <= pd.Timestamp(end)]

    return frame.reset_index(drop=True)
