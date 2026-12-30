"""What the quiz's own app keeps of the answers, read out of the shape NotebookLM gives it."""

from datetime import date, datetime
from typing import Any

import pytest

from kboat.studio.record import Answers, UnreadRecordError, read
from kboat.studio.rounds import Attempt

UNANSWERED = [None, None, None, None, True]


def packed(value: Any) -> list[Any]:
    """`value` as NotebookLM packs it, its type told by the place it stands in."""
    match value:
        case None:
            return [0]
        case bool():
            return [None, None, None, value]
        case int() | float():
            return [None, value]
        case str():
            return [None, None, value]
        case dict():
            return [None] * 4 + [[[[k, packed(v)] for k, v in value.items()]]]
        case _:
            return [None] * 5 + [[[packed(v) for v in value]]]


def record(**state: Any) -> list[Any]:
    return [None, None, [[[[k, packed(v)] for k, v in state.items()]]], None, True]


def finished(day: str, *grades: str, subset: bool = False, first: int = 0) -> dict[str, Any]:
    at = datetime.fromisoformat(f"{day}T09:00").astimezone()
    return {
        "attemptNumber": 1,
        "completedAtMs": at.timestamp() * 1000,
        "isSubset": subset,
        "questions": [
            {"questionIndex": i, "decision": grade} for i, grade in enumerate(grades, first)
        ],
    }


def test_a_quiz_never_opened_has_no_attempts() -> None:
    assert read(None) == read(UNANSWERED) == Answers((), frozenset())


def test_each_attempt_is_read_with_the_day_it_was_finished_and_its_grades() -> None:
    held = record(
        attemptHistory=[
            finished("2026-06-03", "correct", subset=True, first=1),
            finished("2026-06-01", "correct", "incorrect"),
        ],
        hiddenQuestionIndices=[2],
    )

    # In the order they were finished, whatever order they are kept in.
    assert read(held) == Answers(
        (
            Attempt(date(2026, 6, 1), True, {0: "correct", 1: "incorrect"}),
            Attempt(date(2026, 6, 3), False, {1: "correct"}),
        ),
        frozenset({2}),
    )


def test_a_quiz_left_halfway_has_no_attempts() -> None:
    assert read(record(currentQuestionIndex=3, userAnswers={})) == Answers((), frozenset())


@pytest.mark.parametrize(
    "held",
    [
        [],
        "a string",
        object(),
        [None, None, "a string"],
        [None, None, [[["attemptHistory"]]]],
        record(attemptHistory="none"),
        record(attemptHistory=[{"isSubset": False}]),
        record(attemptHistory=[finished("2026-06-01", "correct") | {"questions": None}]),
        record(attemptHistory=[finished("2026-06-01") | {"questions": [{"questionIndex": 0}]}]),
        # Finished, and with no attempt where the attempts were.
        record(latestCompletion={"completedAtMillis": 1}),
        record(attemptHistory=[], hiddenQuestionIndices="none"),
    ],
)
def test_a_record_of_another_shape_is_not_taken_for_no_answers(held: object) -> None:
    with pytest.raises(UnreadRecordError):
        read(held)
