"""The notes on the questions of a source's quiz that a check found at fault.

What one holds, and for how long, is the `kboat-notes` skill's, "A question that may be wrong".
"""

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kboat.distill.review import as_shown
from kboat.frontmatter import NOTE_READ_ERRORS, parse_frontmatter
from kboat.io_utils import atomic_write_text, list_note_dir
from kboat.schema import DIR_BY_TYPE, QUIZ_ERRORS_DIR

_WAY_OUT = (
    "Where the answer the quiz accepts is the wrong one, hide the question in the quiz, and it "
    "no longer counts."
)


def error_path(slug: str, question: int) -> str:
    """The note on that question of the source's quiz, without its suffix, as a link has it."""
    return f"{QUIZ_ERRORS_DIR}/{slug}-{question}"


def open_errors(vault: Path, slug: str) -> list[int]:
    """The questions whose note the reader has not marked `done`, one that cannot be read
    included. Raises `OSError` where the folder cannot be listed."""
    return [n for n, path in _held(vault, slug).items() if not _done(path)]


def clear_errors(vault: Path, slug: str) -> None:
    """Delete the source's notes. The caller holds the vault lock."""
    for path in _held(vault, slug).values():
        path.unlink(missing_ok=True)


def write_errors(
    vault: Path, slug: str, title: str | None, faults: Sequence[dict[str, Any]]
) -> None:
    """Put a note for each question of `faults` in place of those the source has. The caller
    holds the vault lock."""
    by_question: dict[int, list[dict[str, Any]]] = {}
    for fault in faults:
        by_question.setdefault(fault["question"], []).append(fault)
    clear_errors(vault, slug)
    for number, found in by_question.items():
        link = f"[[{DIR_BY_TYPE['source']}/{slug}|source note]]"
        lines = [
            "---",
            "done: false",
            "---",
            "",
            f"{as_shown(title)} ({link})" if title else link,
            "",
            f"Question {number}, as numbered when checked: {as_shown(found[0]['asks'])}",
            "",
            "> [!warning]- Why (gives the answer away)",
            *(f"> - {as_shown(fault['what'])}" for fault in found),
            "",
            _WAY_OUT,
            "",
        ]
        atomic_write_text(vault / f"{error_path(slug, number)}.md", "\n".join(lines))


def _held(vault: Path, slug: str) -> dict[int, Path]:
    """The source's notes by the number of their question, in its order."""
    named = re.compile(rf"{re.escape(slug)}-(\d+)")
    found = {
        int(match[1]): path
        for path in list_note_dir(vault / QUIZ_ERRORS_DIR)
        if (match := named.fullmatch(path.stem))
    }
    return dict(sorted(found.items()))


def _done(path: Path) -> bool:
    try:
        return parse_frontmatter(path.read_text(encoding="utf-8")).get("done") is True
    except NOTE_READ_ERRORS:
        return False
