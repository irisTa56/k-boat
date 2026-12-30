"""The rounds of a quiz, worked out from the attempts NotebookLM keeps with it.

The rules are the `kboat-notes` skill's, "The three rounds".
"""

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date, timedelta

# How many days after the round before it each round is due, the first at once.
GAPS = (0, 6, 24)
_RIGHT = "correct"


@dataclass(frozen=True)
class Attempt:
    """One finished pass over the quiz, or over some of its questions."""

    day: date
    # Whether it took every question the quiz then had.
    whole: bool
    # What each question it took was graded, by the question's place in the quiz.
    grades: Mapping[int, str]


@dataclass(frozen=True)
class Standing:
    """Where a quiz stands on a day."""

    # The round to complete next, or None once all are.
    round: int | None
    due: bool


def standing(attempts: Sequence[Attempt], hidden: AbstractSet[int], today: date) -> Standing:
    """Where the quiz stands `today`, its `attempts` in the order they were finished."""
    due = date.min
    asked = {q for a in attempts if a.whole for q in a.grades} - hidden
    for number, gap in enumerate(GAPS, 1):
        due = due + timedelta(gap)
        done = _completed([a for a in attempts if a.day >= due], asked)
        if done is None:
            return Standing(number, due=today >= due)
        due = done
    return Standing(None, due=False)


def _completed(attempts: Sequence[Attempt], asked: AbstractSet[int]) -> date | None:
    """The day the latest grade of every question `asked` became right, if one did."""
    latest: dict[int, str] = {}
    for attempt in attempts:
        latest.update(attempt.grades)
        if asked and all(latest.get(question) == _RIGHT for question in asked):
            return attempt.day
    return None
