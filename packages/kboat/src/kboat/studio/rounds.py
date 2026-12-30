"""The rounds of a quiz: those completed, and what the attempts NotebookLM keeps with it
complete since.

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

    # The day each round so far was completed.
    completed: tuple[date, ...]
    # Whether the next is to be answered.
    due: bool

    @property
    def round(self) -> int | None:
        """The round to complete next, or None once all are."""
        done = len(self.completed)
        return done + 1 if done < len(GAPS) else None


def standing(
    completed: Sequence[date],
    attempts: Sequence[Attempt],
    hidden: AbstractSet[int],
    today: date,
) -> Standing:
    """Where the quiz stands `today`: the rounds `completed` before, and those its `attempts`,
    in the order they were finished, complete since."""
    asked = {q for a in attempts if a.whole for q in a.grades} - hidden
    days = list(completed)
    for gap in GAPS[len(days) :]:
        due = days[-1] + timedelta(gap) if days else date.min
        done = _completed([a for a in attempts if a.day >= due], asked)
        if done is None:
            return Standing(tuple(days), due=today >= due)
        days.append(done)
    return Standing(tuple(days), due=False)


def _completed(attempts: Sequence[Attempt], asked: AbstractSet[int]) -> date | None:
    """The day the latest grade of every question `asked` became right, if one did."""
    latest: dict[int, str] = {}
    for attempt in attempts:
        latest.update(attempt.grades)
        if asked and all(latest.get(question) == _RIGHT for question in asked):
            return attempt.day
    return None
