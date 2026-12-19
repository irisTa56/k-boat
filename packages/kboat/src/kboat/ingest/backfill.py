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

from kboat.canonical import canonical_url
from kboat.ingest.judgement import Calls, describe
from kboat.io_utils import file_present
from kboat.lifecycle.core import Source
from kboat.lock import VaultLockedError, vault_lock
from kboat.nblm import Held, NotebookLM, NotebookLMError
from kboat.schema import SOURCE
from kboat.write import WROTE_A_NOTE, BadInputError, upsert

# How NotebookLM types a dialogue the reader saved into the notebook, which is the one
# thing there that can never be the original.
_DIALOGUE = "gemini_chat"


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
    try:
        held = nblm.sources(notebook_id)
    except NotebookLMError as exc:
        return ended(*_unlisted(nblm, notebook_id, stored, exc))
    matches = [h for h in held if _is_original(h, source)]
    if len(matches) != 1:
        shown = ", ".join(f"{h.kind} {h.title!r}" for h in held) or "nothing"
        lost = all(h.kind == _DIALOGUE for h in held)
        return ended(Filled.LOST if lost else Filled.AMBIGUOUS, f"the notebook holds {shown}")
    try:
        guide = nblm.guide(notebook_id, matches[0].id)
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


def _is_original(held: Held, source: Source) -> bool:
    """Whether this is the source the notebook was made for, by `kboat-notes`' rule."""
    if held.kind == _DIALOGUE:
        return False
    if source.source_type == "pdf":
        return held.kind == "pdf"
    if held.url is None:
        # A rescued page, uploaded as text under the note's title.
        return bool(source.title) and held.title == source.title
    return source.url is not None and canonical_url(held.url) == canonical_url(source.url)


def _unlisted(
    nblm: NotebookLM, notebook_id: str, stored: Collection[str], exc: NotebookLMError
) -> tuple[Filled, str]:
    """What it means that a notebook's sources could not be listed."""
    try:
        listed = nblm.notebook_ids()
    except NotebookLMError:
        return Filled.RETRY, f"the notebook's sources could not be listed: {exc}"
    if notebook_id in listed:
        return Filled.RETRY, f"the notebook's sources could not be listed: {exc}"
    if listed.isdisjoint(stored):
        return Filled.RETRY, "the account lists no notebook the vault names"
    return Filled.GONE, "the account no longer lists the notebook"
