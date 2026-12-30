"""The part of the day's review note that offers the quizzes.

The layout is the `kboat-notes` skill's, "Review note". The daily run puts it above its own
report (`kboat.routine.report`), and the box it offers is read back by `kboat.studio.quiz`.
"""

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from kboat.distill.review import as_shown
from kboat.distill.run import stamp
from kboat.frontmatter import NOTE_READ_ERRORS
from kboat.schema import SOURCE
from kboat.write import BadInputError

from .check import State
from .phase import OFFERED, Outcome
from .quiz import DROP

_HEADING = "## Quizzes"
# How a notebook's address follows from its id, as the source note has it.
_NOTEBOOK_URL = next(
    f.derived for f in SOURCE.fields if f.derived is not None and f.name == "notebooklm_url"
)
# What is said of a quiz that is not to be answered, but that its reader may have to drop. Why
# is among what the run says needs a person.
_NOT_OFFERED = {
    Outcome.UNREAD: "its answers could not be read",
    Outcome.NOT_MADE: "it failed, and the next run tries for another",
    # The quiz itself may be sound.
    Outcome.BROKE: "it met an error",
}
_WAY_OUT = (
    "Where the answer the quiz accepts is the wrong one, hide the question in the quiz, and it "
    "no longer counts."
)


def section(quizzes: Sequence[dict[str, Any]]) -> list[str]:
    """The lines of the part, for the `quizzes` a run of the phase reports; none where none of
    them is the reader's to answer or to let go of."""
    lines: list[str] = []
    for quiz in quizzes:
        if quiz["quiz_id"] is None or quiz["outcome"] not in OFFERED | _NOT_OFFERED.keys():
            continue
        due = quiz["outcome"] in OFFERED
        lines += [
            f"### {_link(quiz)}{f' — Round {quiz["round"]}' if due else ''}",
            "",
            *([] if due else [f"- {_NOT_OFFERED[quiz['outcome']]}"]),
            f"- [ ] {DROP} `{quiz['quiz_id']}`",
            *_unchecked(quiz["check"]),
            "",
            *_faults(quiz["check"]),
        ]
    return [_HEADING, "", *lines] if lines else []


def checked(quizzes: Sequence[dict[str, Any]]) -> list[str]:
    """The slugs of the sources whose quiz this run checked."""
    return [q["slug"] for q in quizzes if q["check"] and q["check"]["state"] != State.NOT_CHECKED]


def note_checks(vault: Path, slugs: Sequence[str], today: str) -> None:
    """Put the day of the check on the note of each source in `slugs`, now that the review of
    `today` says what was found in its quiz.

    One that would not take it is told on stderr, and its quiz checked again. The caller holds
    the vault lock.
    """
    for slug in slugs:
        try:
            stamp(vault, SOURCE, slug, {"quiz_checked_date": today}, today)
        except (BadInputError, *NOTE_READ_ERRORS) as exc:
            sys.stderr.write(f"{slug}: `quiz_checked_date` not set: {exc}\n")


def _unchecked(check: dict[str, Any] | None) -> list[str]:
    if check is None or check["state"] != State.NOT_CHECKED:
        return []
    return [f"- not checked for errors yet: {as_shown(check['reason'])}"]


def _faults(check: dict[str, Any] | None) -> list[str]:
    """Each question at fault, what is wrong folded below it, since that gives answers away."""
    by_question: dict[int, list[dict[str, Any]]] = {}
    for fault in check["faults"] if check else ():
        by_question.setdefault(fault["question"], []).append(fault)
    lines: list[str] = []
    for number, faults in by_question.items():
        lines += [
            f"#### Question {number}",
            "",
            f"- [ ] may be wrong: {as_shown(faults[0]['asks'])}",
            "",
            "> [!warning]- Why (gives the answer away)",
            *(f"> - {as_shown(fault['what'])}" for fault in faults),
            ">",
            f"> {_WAY_OUT}",
            "",
        ]
    return lines


def _link(quiz: dict[str, Any]) -> str:
    """The title, opening the quiz itself: a notebook can hold several of one name."""
    # A bracket in it would end the link's text.
    title = as_shown(quiz["title"] or quiz["slug"]).replace("]", r"\]")
    notebook = _NOTEBOOK_URL.value(quiz["notebooklm_id"])
    return f"[{title}]({notebook}?artifactId={quote(quiz['quiz_id'], safe='')})"
