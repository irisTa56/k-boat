"""The part of the day's review note that offers the quizzes.

The layout is the `kboat-notes` skill's, "Review note". The daily run puts it above its own
report (`kboat.routine.report`).
"""

from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

from kboat.distill.review import as_shown
from kboat.schema import DIR_BY_TYPE, SOURCE

from .check import State
from .errors import error_path
from .phase import OFFERED, Outcome

HEADING = "## Quizzes"
_HOW_TO_DROP = "To drop a quiz and its remaining rounds, tick `quiz_dropped` in its source note."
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


def section(quizzes: Sequence[dict[str, Any]]) -> list[str]:
    """The lines of the part, for the `quizzes` a run of the phase reports; none where none of
    them is the reader's to answer or to let go of."""
    lines = [
        line
        for quiz in quizzes
        if quiz["quiz_id"] is not None and quiz["outcome"] in OFFERED | _NOT_OFFERED.keys()
        for line in _entry(quiz)
    ]
    return [HEADING, "", _HOW_TO_DROP, "", *lines, ""] if lines else []


def _entry(quiz: dict[str, Any]) -> list[str]:
    offered = quiz["outcome"] in OFFERED
    slug, check = quiz["slug"], quiz["check"]
    round_ = f" — Round {quiz['round']}" if offered else ""
    told = [] if offered else [_NOT_OFFERED[quiz["outcome"]]]
    if check is not None and check["state"] == State.NOT_CHECKED:
        told.append(f"not checked for errors yet: {as_shown(check['reason'])}")
    # A link and no embed, since what is wrong gives the answer away.
    told += [f"may be wrong: [[{error_path(slug, n)}|Question {n}]]" for n in quiz["open_errors"]]
    return [
        f"- {_link(quiz)}{round_} ([[{DIR_BY_TYPE['source']}/{slug}|source note]])",
        *(f"  - {line}" for line in told),
    ]


def _link(quiz: dict[str, Any]) -> str:
    """The title, opening the quiz itself: a notebook can hold several of one name."""
    # A bracket in it would end the link's text.
    title = as_shown(quiz["title"] or quiz["slug"]).replace("]", r"\]")
    notebook = _NOTEBOOK_URL.value(quiz["notebooklm_id"])
    return f"[{title}]({notebook}?artifactId={quote(quiz['quiz_id'], safe='')})"
