"""The part of the day's review note that offers the quizzes.

The layout is the `kboat-notes` skill's, "Review note". The daily run puts it above its own
report (`kboat.routine.report`), and the box it offers is read back by `kboat.studio.quiz`.
"""

import re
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
from .quiz import DROP, drop_box

HEADING = "## Quizzes"
_BOX = drop_box(".")
_ROUND = re.compile(r"^ — Round \d+")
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
_REPLACED = "it failed, and another was made in its place"
_STATES = frozenset(f"- {told}" for told in (*_NOT_OFFERED.values(), _REPLACED))
_WAY_OUT = (
    "Where the answer the quiz accepts is the wrong one, hide the question in the quiz, and it "
    "no longer counts."
)


def section(quizzes: Sequence[dict[str, Any]]) -> list[str]:
    """The lines of the part, for the `quizzes` a run of the phase reports; none where none of
    them is the reader's to answer or to let go of."""
    lines = [line for quiz in _listed(quizzes) for line in _entry(quiz)]
    return [HEADING, "", *lines] if lines else []


def merged(top: str, quizzes: Sequence[dict[str, Any]]) -> str:
    """`top`, what stands above the runs in the day's review note, with the `quizzes` a later
    run of the day reports in its one part for them.

    Of a quiz `top` holds, only the round and the lines a run wrote of its state are written
    anew, and what another check found is added. All else there stays, and so does a quiz that
    is not among those to list.
    """
    lines = top.split("\n")
    new: list[str] = []
    for quiz in _listed(quizzes):
        ids = [box[1] for line in lines if (box := _BOX.match(line))]
        if quiz["quiz_id"] in ids:
            found = _faults(quiz["check"])
            beside = [*_unchecked(quiz["check"]), *(["", *found] if found else [])]
            # Only another check says anew whether the quiz was checked.
            again = quiz["check"] is not None
            lines = _restated(lines, quiz, _round(quiz), _state(quiz), beside, again=again)
        else:
            new += _entry(quiz)
        # A source has one quiz at a time, so another of its notebook is one this replaced.
        for old in (quiz | {"quiz_id": n} for n in ids if n != quiz["quiz_id"]):
            if _heading_of(old, lines) is not None:
                lines = _restated(lines, old, "", [f"- {_REPLACED}"], [], again=True)
    if not new:
        return "\n".join(lines)
    if HEADING not in lines:
        return "\n".join([HEADING, "", *new, *lines])
    at = lines.index(HEADING) + 1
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


def _entry(quiz: dict[str, Any]) -> list[str]:
    return [
        f"### {_link(quiz)}{_round(quiz)}",
        "",
        *_state(quiz),
        f"- [ ] {DROP} `{quiz['quiz_id']}`",
        *_unchecked(quiz["check"]),
        "",
        *_faults(quiz["check"]),
    ]


def _restated(
    lines: list[str],
    quiz: dict[str, Any],
    round_: str,
    state: list[str],
    beside: list[str],
    *,
    again: bool,
) -> list[str]:
    """`lines` with the `quiz` they hold in `round_`, `state` above its box and `beside` below
    it. The line on its check goes too where that is told of `again`."""
    at = next(n for n, line in enumerate(lines) if _is_box(line, quiz["quiz_id"]))
    heading = _heading_of(quiz, lines[:at])
    start = at if heading is None else heading
    below = range(at + 1, len(lines))
    end = next((n for n in below if lines[n].startswith(("### ", "## "))), len(lines))
    if beside and not beside[-1] and lines[at + 1 : at + 2] == [""]:
        beside = beside[:-1]
    address = f"({_address(quiz)})"
    made: list[str] = []
    for n, line in enumerate(lines):
        if n == at:
            made += [*state, line, *beside]
        elif n == heading:
            title, _, rest = line.partition(address)
            made.append(f"{title}{address}{round_}{_ROUND.sub('', rest, count=1)}")
        elif not start < n < end or not (
            line in _STATES or (again and line.startswith(_UNCHECKED))
        ):
            made.append(line)
    return made


def _is_box(line: str, quiz_id: str) -> bool:
    box = _BOX.match(line)
    return box is not None and box[1] == quiz_id


def _heading_of(quiz: dict[str, Any], lines: Sequence[str]) -> int | None:
    """Where the quiz's heading stands, told from one the reader wrote by its address."""
    address = f"({_address(quiz)})"
    found = (n for n, line in enumerate(lines) if line.startswith("### ") and address in line)
    return next(found, None)


def _round(quiz: dict[str, Any]) -> str:
    return f" — Round {quiz['round']}" if quiz["outcome"] in OFFERED else ""


def _state(quiz: dict[str, Any]) -> list[str]:
    told = _NOT_OFFERED.get(quiz["outcome"])
    return [f"- {told}"] if told else []


def _unchecked(check: dict[str, Any] | None) -> list[str]:
    if check is None or check["state"] != State.NOT_CHECKED:
        return []
    return [f"{_UNCHECKED}{as_shown(check['reason'])}"]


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
    return f"[{title}]({_address(quiz)})"


def _address(quiz: dict[str, Any]) -> str:
    notebook = _NOTEBOOK_URL.value(quiz["notebooklm_id"])
    return f"{notebook}?artifactId={quote(quiz['quiz_id'], safe='')}"
