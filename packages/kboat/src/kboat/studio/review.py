"""The part of the day's review note that offers the quizzes.

The layout is the `kboat-notes` skill's, "Review note". The daily run puts it above its own
report (`kboat.routine.report`), and the box it offers is read back by `kboat.studio.quiz`.
"""

from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

from kboat.distill.review import as_shown
from kboat.schema import SOURCE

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
    Outcome.NOT_MADE: "it failed, and no other was made",
    # The quiz itself may be sound.
    Outcome.BROKE: "it met an error",
}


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
            "",
        ]
    return [_HEADING, "", *lines] if lines else []


def _link(quiz: dict[str, Any]) -> str:
    """The title, opening the quiz itself: a notebook can hold several of one name."""
    # A bracket in it would end the link's text.
    title = as_shown(quiz["title"] or quiz["slug"]).replace("]", r"\]")
    notebook = _NOTEBOOK_URL.value(quiz["notebooklm_id"])
    return f"[{title}]({notebook}?artifactId={quote(quiz['quiz_id'], safe='')})"
