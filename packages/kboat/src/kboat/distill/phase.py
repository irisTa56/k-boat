"""The distillation phase: everything the lifecycle asks for on one day.

The cooldown clock is kept first, and by itself where the knowledge base or the reviews
cannot be read, since a reading is finished only once it is written in both, or where a
writing guide cannot, since it would then be written otherwise than the reader asked.
Then the notebooks of dismissed sources are discarded, and the ripe sources and books are
distilled one at a time: two at once would make one concept twice.
"""

from collections.abc import Callable, Collection, Sequence
from contextlib import AbstractContextManager
from datetime import date
from pathlib import Path
from typing import Any

from kboat.io_utils import list_note_dir
from kboat.knowledge import CONCEPTS_DIR, ConceptNote, frontmatter, without_permalink
from kboat.lifecycle.advance import advance
from kboat.lock import vault_lock
from kboat.model_call import Runner, Talker
from kboat.nblm import NotebookLM, NotebookLMUnavailableError
from kboat.notebooks.restore import broke
from kboat.schema import REVIEWS_DIR

from .base import Base, BaseUnreadError, read_base
from .guides import GuideUnreadError, read_guides
from .run import UnknownSourceError, discard_dismissed, distil_book, distil_source, new_report

# The `outcome` of a source left for its quiz to be made.
AWAITING_QUIZ = "awaiting_quiz"


def run_phase(
    *,
    vault: Path,
    knowledge: Path,
    today: str,
    judging: Talker,
    doubting: Runner,
    checking: Runner,
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
    guides: Sequence[Path] = (),
    without_quiz: Collection[str] = (),
) -> tuple[dict[str, Any], bool]:
    """The phase's report, and whether something it needs could not be read.

    A source whose quiz is still to be made is left to a later run, as its notebook would go
    with it, unless its slug is among `without_quiz`, those that are to get none.

    One source or book that fails leaves the others to be dealt with. Raises
    `VaultLockedError` or `VaultLockUnavailableError` where the vault could not be locked for
    the clock, with nothing done.
    """
    with vault_lock(vault):
        lifecycle, unread = advance(vault, date.fromisoformat(today), dry_run=False)
    report: dict[str, Any] = {
        "today": today,
        "stopped": None,
        "lifecycle": lifecycle,
        "discards": [],
        "sources": [],
        "books": [],
        "unindexed": [],
    }
    try:
        # Read before anything is written, as a note this run makes is not indexed yet.
        report["unindexed"] = _unindexed(read_base(knowledge))
    except BaseUnreadError as exc:
        report["stopped"] = str(exc)
        return report, True
    try:
        # Each reading reads them again; this is so that one missing is told once.
        read_guides(guides)
    except GuideUnreadError as exc:
        report["stopped"] = str(exc)
        return report, True
    try:
        list_note_dir(vault / REVIEWS_DIR, required=True)
    except OSError as exc:
        report["stopped"] = f"{REVIEWS_DIR} could not be read: {exc}"
        return report, True

    due: dict[str, list[dict[str, Any]]] = lifecycle["phase_b"]  # ty: ignore[invalid-assignment]
    books: dict[str, list[dict[str, Any]]] = lifecycle["kindles"]  # ty: ignore[invalid-assignment]
    report["discards"] = _discards(due["dismiss_discard"], vault, today, open_nblm)
    for source in sorted(due["ripe"], key=lambda s: s["filed_date"]):
        if source["notebooklm_id"] and not source["quiz_id"] and source["slug"] not in without_quiz:
            told = {
                "title": source["title"],
                "outcome": AWAITING_QUIZ,
                "reason": "it has no quiz yet",
            }
            report["sources"].append(new_report(source["slug"]) | told)
            continue
        report["sources"].append(
            _one(
                source,
                lambda slug: distil_source(
                    slug,
                    vault=vault,
                    knowledge=knowledge,
                    today=today,
                    judging=judging,
                    doubting=doubting,
                    checking=checking,
                    open_nblm=open_nblm,
                    guides=guides,
                ),
            )
        )
    for book in books["ripe"]:
        report["books"].append(
            _one(
                book,
                lambda asin: distil_book(
                    asin,
                    vault=vault,
                    knowledge=knowledge,
                    today=today,
                    judging=judging,
                    doubting=doubting,
                    guides=guides,
                ),
            )
        )
    return report, unread


def _unindexed(base: Base) -> list[str]:
    return without_permalink(
        ConceptNote(f"{CONCEPTS_DIR}/{title}.md", title, frontmatter(text) or {})
        for title, text in base.notes.items()
    )


def _one(due: dict[str, Any], distil: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    try:
        return distil(due["slug"])
    except UnknownSourceError as exc:
        # It was there when the work was listed.
        return new_report(due["slug"]) | {"title": due["title"], "reason": str(exc)}


def _discards(
    due: list[dict[str, Any]],
    vault: Path,
    today: str,
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
) -> list[dict[str, Any]]:
    if not due:
        return []

    def told(source: dict[str, Any], ended: dict[str, str | None]) -> dict[str, Any]:
        return {"slug": source["slug"], "title": source["title"], **ended}

    done: list[dict[str, Any]] = []
    why = ""
    # Whatever the client itself raises is reported, since the sources are still to come.
    try:
        with open_nblm() as nblm:
            for source in due:
                done.append(told(source, discard_dismissed(vault, nblm, source["slug"], today)))
    except NotebookLMUnavailableError as exc:
        why = f"NotebookLM could not be opened: {exc}"
    except Exception as exc:  # noqa: BLE001
        why = broke(exc)
    left = due[len(done) :]
    return done + [told(s, {"state": "discard_failed", "reason": why}) for s in left]
