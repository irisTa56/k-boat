"""Give a source whose notebook stands the `summary` and `topics` its ingest missed.

Which sources want it is the lifecycle plan's `needs_summary`. Nothing here makes or
changes a notebook: one that no longer holds its original is told apart, and left to the
step that can act on it.
"""

from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date
from enum import StrEnum, auto
from pathlib import Path
from typing import Any

from kboat.ingest.judgement import describe
from kboat.io_utils import file_present
from kboat.judgement import Calls
from kboat.lifecycle.core import Source, compute_plan
from kboat.lifecycle.load import load_sources
from kboat.lock import VaultLockedError, vault_lock
from kboat.model_call import Runner
from kboat.nblm import NotebookLM, NotebookLMError
from kboat.notebooks.original import Identity, State, look
from kboat.run_report import broke
from kboat.schema import SOURCE
from kboat.write import WROTE_A_NOTE, BadInputError, upsert

_WORKERS = 4


class Filled(StrEnum):
    """How one source's backfill ended."""

    FILLED = auto()
    # Nothing durable is wrong; the same command may well fill it later.
    RETRY = auto()
    # The notebook stands and holds nothing that could be the original.
    LOST = auto()
    # The notebook holds something that could be the original and is not shown to be.
    AMBIGUOUS = auto()
    # The note names a notebook the account no longer has.
    GONE = auto()
    # The note could not take the write, and no run will change that.
    NEEDS_HUMAN = auto()


# What a look that found no original leaves the backfill.
_ENDS = {
    State.LOST: Filled.LOST,
    State.AMBIGUOUS: Filled.AMBIGUOUS,
    State.GONE: Filled.GONE,
    State.FAILED: Filled.RETRY,
}


@dataclass(frozen=True)
class Backfill:
    slug: str
    title: str | None
    outcome: Filled
    reason: str | None


def backfill(
    source: Source,
    *,
    vault: Path,
    today: str,
    nblm: NotebookLM,
    calls: Calls,
    stored: Collection[str],
) -> Backfill:
    """Fill what `source` lacks of `summary` and `topics` from its notebook.

    `stored` is every notebook id the vault's sources name, which is what tells a
    notebook that is gone from a listing of another account. The caller must not hold the
    vault lock, which this takes for the write.
    """

    def ended(outcome: Filled, reason: str | None) -> Backfill:
        return Backfill(source.slug, source.title, outcome, reason)

    notebook_id = source.notebooklm_id or ""
    looked = look(nblm, notebook_id, Identity(source.title, source.source_type, source.url), stored)
    if looked.original is None:
        return ended(_ENDS[looked.state], looked.reason)
    try:
        guide = nblm.guide(notebook_id, looked.original.id)
    except NotebookLMError as exc:
        return ended(Filled.RETRY, f"no source guide: {exc}")
    described = describe(calls, source.title or "", guide)
    if isinstance(described, str):
        return ended(Filled.RETRY, described)
    # Only what is missing: the note may hold a good value in the other.
    fields: dict[str, Any] = {}
    if source.summary_empty:
        fields["summary"] = described.summary
    if source.topics_empty:
        fields["topics"] = list(described.topics)
    try:
        with vault_lock(vault):
            if not file_present(vault / source.path):
                return ended(Filled.NEEDS_HUMAN, "the note went away during the run")
            record = {"slug": source.slug, "fields": fields}
            result = upsert(SOURCE, vault, record, today=today)
    except VaultLockedError as exc:
        return ended(Filled.RETRY, str(exc))
    except (OSError, BadInputError) as exc:
        return ended(Filled.NEEDS_HUMAN, f"the note was not written: {exc}")
    if result["status"] not in WROTE_A_NOTE:
        return ended(Filled.NEEDS_HUMAN, f"the note was not written: {result}")
    return ended(Filled.FILLED, None)


def backfill_all(
    vault: Path, *, today: str, nblm: NotebookLM, runner: Runner
) -> tuple[dict[str, Any], bool]:
    """Fill every source that lacks its description, and return the report and whether
    `Sources/` could not be read.

    The report's `backfill` holds one entry for each such source: how it ended, as
    `Backfill` holds it, and its `calls`. The caller must not hold the vault lock.
    """
    sources, anomalies, unread = load_sources(vault)
    plan = compute_plan(sources, date.fromisoformat(today))
    stored = {s.notebooklm_id for s in sources if s.notebooklm_id}

    def fill(source: Source) -> dict[str, Any]:
        calls = Calls(runner)
        try:
            done = backfill(source, vault=vault, today=today, nblm=nblm, calls=calls, stored=stored)
        except Exception as exc:  # noqa: BLE001
            # The other sources are none the worse for it.
            done = Backfill(source.slug, source.title, Filled.NEEDS_HUMAN, broke(exc))
        return {**asdict(done), "calls": calls.records}

    with ThreadPoolExecutor(_WORKERS) as pool:
        filled = list(pool.map(fill, plan.needs_summary))
    for source, held_from in plan.held:
        if held_from == "needs_summary":
            reason = f"the note names a key twice: {', '.join(source.repeated_keys)}"
            held = Backfill(source.slug, source.title, Filled.NEEDS_HUMAN, reason)
            filled.append({**asdict(held), "calls": []})
    return {"backfill": filled, "anomalies": anomalies}, unread
