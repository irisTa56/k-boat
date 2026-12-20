"""Give a source whose notebook stands the `summary` and `topics` its ingest missed.

Which sources want it is the lifecycle plan's `needs_summary`. Nothing here makes or
changes a notebook: one that no longer holds its original is told apart, and left to the
step that can act on it.
"""

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import Any

from kboat.ingest.judgement import describe
from kboat.io_utils import file_present
from kboat.judgement import Calls
from kboat.lifecycle.core import Source
from kboat.lock import VaultLockedError, vault_lock
from kboat.nblm import NotebookLM, NotebookLMError
from kboat.notebooks.original import Identity, State, look
from kboat.schema import SOURCE
from kboat.write import WROTE_A_NOTE, BadInputError, upsert


class Filled(StrEnum):
    """How one source's backfill ended."""

    FILLED = auto()
    # Nothing durable is wrong; the next run tries again.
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
