"""The three rounds of a quiz, those completed and what the attempts since complete."""

from datetime import date

from kboat.studio.rounds import Attempt, standing


def attempt(day: str, *grades: str, whole: bool = True, first: int = 0) -> Attempt:
    """An attempt finished on `day`, its grades those of the questions from `first` on."""
    return Attempt(date.fromisoformat(day), whole, dict(enumerate(grades, first)))


def at(
    day: str, *attempts: Attempt, hidden: tuple[int, ...] = (), completed: tuple[str, ...] = ()
) -> tuple[int | None, bool]:
    """The round to complete on `day`, and whether it is due."""
    before = [date.fromisoformat(d) for d in completed]
    stands = standing(before, attempts, frozenset(hidden), date.fromisoformat(day))
    return stands.round, stands.due


def test_a_quiz_never_answered_is_due_for_its_first_round() -> None:
    assert at("2026-06-01") == (1, True)


def test_a_round_with_every_answer_right_puts_the_next_off_by_its_gap() -> None:
    right = attempt("2026-06-01", "correct", "correct")

    assert at("2026-06-06", right) == (2, False)
    assert at("2026-06-07", right) == (2, True)


def test_the_third_round_is_due_24_days_after_the_second_is_complete() -> None:
    answered = [attempt("2026-06-01", "correct"), attempt("2026-06-09", "correct")]

    assert at("2026-07-02", *answered) == (3, False)
    assert at("2026-07-03", *answered) == (3, True)


def test_nothing_is_due_once_three_rounds_are_complete() -> None:
    days = ("2026-06-01", "2026-06-07", "2026-07-01")

    assert at("2026-09-01", *(attempt(day, "correct") for day in days)) == (None, False)


def test_a_grade_that_is_not_correct_leaves_the_round_due() -> None:
    for grade in ("incorrect", "incomplete", "skipped", "a grade to come"):
        assert at("2026-06-20", attempt("2026-06-01", "correct", grade)) == (1, True)


def test_answering_the_missed_questions_again_completes_the_round_that_day() -> None:
    answered = [
        attempt("2026-06-01", "correct", "incorrect"),
        attempt("2026-06-03", "correct", whole=False, first=1),
    ]

    assert at("2026-06-08", *answered) == (2, False)
    assert at("2026-06-09", *answered) == (2, True)


def test_a_question_answered_right_and_then_wrong_is_not_right() -> None:
    answered = [
        attempt("2026-06-01", "correct", "incorrect"),
        attempt("2026-06-02", "incorrect", "correct"),
    ]

    assert at("2026-06-20", *answered) == (1, True)


def test_a_later_round_asks_every_question_again() -> None:
    first = attempt("2026-06-01", "correct", "correct")
    some = attempt("2026-06-08", "correct", whole=False)

    assert at("2026-06-08", first, some) == (2, True)


def test_an_attempt_made_before_a_round_was_due_counts_for_nothing() -> None:
    early = [attempt("2026-06-01", "correct"), attempt("2026-06-05", "correct")]

    assert at("2026-06-07", *early) == (2, True)


def test_a_question_the_reader_hid_is_not_asked_for() -> None:
    answered = attempt("2026-06-01", "correct", "incorrect")

    assert at("2026-06-02", answered, hidden=(1,)) == (2, False)


def test_a_quiz_with_every_question_hidden_is_not_complete() -> None:
    assert at("2026-06-02", attempt("2026-06-01", "correct"), hidden=(0,)) == (1, True)


def test_no_round_is_complete_before_every_question_was_answered_once() -> None:
    some = attempt("2026-06-01", "correct", whole=False)

    assert at("2026-06-20", some) == (1, True)


def test_a_round_once_complete_needs_no_attempt_to_show_for_it() -> None:
    assert at("2026-06-06", completed=("2026-06-01",)) == (2, False)
    assert at("2026-06-07", completed=("2026-06-01",)) == (2, True)
    assert at("2026-07-03", completed=("2026-06-01", "2026-06-09")) == (3, True)
    assert at("2026-09-01", completed=("2026-06-01", "2026-06-07", "2026-07-01")) == (None, False)


def test_an_attempt_that_completed_a_round_before_completes_no_other() -> None:
    first = attempt("2026-06-01", "correct")

    assert at("2026-06-07", first, completed=("2026-06-01",)) == (2, True)


def test_the_days_the_attempts_complete_a_round_on_are_added_to_those_before() -> None:
    days = [date(2026, 6, 1), date(2026, 6, 9), date(2026, 7, 5)]
    later = [attempt("2026-06-09", "correct"), attempt("2026-07-05", "correct")]

    assert standing(days[:1], later, frozenset(), date(2026, 7, 6)).completed == tuple(days)
