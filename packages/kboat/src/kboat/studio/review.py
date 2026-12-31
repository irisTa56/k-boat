"""The part of the day's review note that offers the quizzes.

The layout is the `kboat-notes` skill's, "Review note". The daily run puts it above its own
report (`kboat.routine.report`), and the box it offers is read back by `kboat.studio.quiz`.
"""

import re
import sys
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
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
_BOX = re.compile(rf"\s*[-*+] \[.\] {DROP} `([^`]+)`")
_AT_FAULT = re.compile(r"\s*[-*+] \[.\] may be wrong: (.*)")
_UNCHECKED = "- not checked for errors yet: "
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
_STATES = frozenset(f"- {told}" for told in _NOT_OFFERED.values())
_WAY_OUT = (
    "Where the answer the quiz accepts is the wrong one, hide the question in the quiz, and it "
    "no longer counts."
)


def section(quizzes: Sequence[dict[str, Any]]) -> list[str]:
    """The lines of the part, for the `quizzes` a run of the phase reports; none where none of
    them is the reader's to answer or to let go of."""
    lines = [line for quiz in _listed(quizzes) for line in _entry(quiz)]
    return [_HEADING, "", *lines] if lines else []


def merged(top: str, quizzes: Sequence[dict[str, Any]]) -> str:
    """`top`, what stands above the runs in the day's review note, with the `quizzes` a later
    run of the day reports in its one part for them.

    Of a quiz `top` holds, only the lines a run wrote of its state are written anew. All else
    under it stays, such as what an earlier run found in it, and so does a quiz that is not
    among those to list.
    """
    lines = top.split("\n")
    new: list[str] = []
    for quiz in _listed(quizzes):
        boxes = (n for n, line in enumerate(lines) if _id_in(line) == quiz["quiz_id"])
        if (at := next(boxes, None)) is None:
            new += _entry(quiz)
            continue
        # The heading by its address, since the reader may have put another in between.
        address = f"({_address(quiz)})"
        headings = (n for n in range(at) if lines[n].startswith("### ") and address in lines[n])
        start = next(headings, at)
        below = range(at + 1, len(lines))
        end = next((n for n in below if lines[n].startswith(("### ", "## "))), len(lines))
        held = lines[start:end]
        rest = [
            line
            for n, line in enumerate(held, start)
            if n != at
            and not (n == start and address in line)
            and line not in _STATES
            # Only another check says anew whether the quiz was checked.
            and not (quiz["check"] and line.startswith(_UNCHECKED))
        ]
        kept = "\n".join(rest).strip("\n")
        mark = lines[at][lines[at].index("[") + 1]
        told = frozenset(m[1] for line in held if (m := _AT_FAULT.match(line)))
        lines[start:end] = [*_entry(quiz, mark, told), *([kept, ""] if kept else [])]
    if not new:
        return "\n".join(lines)
    if _HEADING not in lines:
        return "\n".join([_HEADING, "", *new, *lines])
    at = lines.index(_HEADING) + 1
    after = lines[at + 1 :] if lines[at : at + 1] == [""] else lines[at:]
    return "\n".join([*lines[:at], "", *new, *after])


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


def _listed(quizzes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Those the reader is to answer or to let go of."""
    told = OFFERED | _NOT_OFFERED.keys()
    return [q for q in quizzes if q["quiz_id"] is not None and q["outcome"] in told]


def _entry(
    quiz: dict[str, Any], mark: str = " ", told: AbstractSet[str] = frozenset()
) -> list[str]:
    """What is said of one quiz, its box marked with `mark`, but for the questions `told` of."""
    due = quiz["outcome"] in OFFERED
    return [
        f"### {_link(quiz)}{f' — Round {quiz["round"]}' if due else ''}",
        "",
        *([] if due else [f"- {_NOT_OFFERED[quiz['outcome']]}"]),
        f"- [{mark}] {DROP} `{quiz['quiz_id']}`",
        *_unchecked(quiz["check"]),
        "",
        *_faults(quiz["check"], told),
    ]


def _id_in(line: str) -> str | None:
    """The id of the quiz that the box on `line` drops, if it is one."""
    box = _BOX.match(line)
    return box[1] if box else None


def _unchecked(check: dict[str, Any] | None) -> list[str]:
    if check is None or check["state"] != State.NOT_CHECKED:
        return []
    return [f"{_UNCHECKED}{as_shown(check['reason'])}"]


def _faults(check: dict[str, Any] | None, told: AbstractSet[str]) -> list[str]:
    """Each question at fault, what is wrong folded below it, since that gives answers away."""
    by_question: dict[int, list[dict[str, Any]]] = {}
    for fault in check["faults"] if check else ():
        by_question.setdefault(fault["question"], []).append(fault)
    lines: list[str] = []
    for number, faults in by_question.items():
        asks = as_shown(faults[0]["asks"])
        if asks in told:
            continue
        lines += [
            f"#### Question {number}",
            "",
            f"- [ ] may be wrong: {asks}",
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
    return f"[{title}]({_address(quiz)})"


def _address(quiz: dict[str, Any]) -> str:
    notebook = _NOTEBOOK_URL.value(quiz["notebooklm_id"])
    return f"{notebook}?artifactId={quote(quiz['quiz_id'], safe='')}"
