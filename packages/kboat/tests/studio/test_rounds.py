"""The three rounds of a quiz, worked out from the attempts NotebookLM keeps."""

from datetime import date

from kboat.studio.rounds import Attempt, Standing, standing


def attempt(day: str, *grades: str, whole: bool = True, first: int = 0) -> Attempt:
    """An attempt finished on `day`, its grades those of the questions from `first` on."""
    return Attempt(date.fromisoformat(day), whole, dict(enumerate(grades, first)))


def at(day: str, *attempts: Attempt, hidden: tuple[int, ...] = ()) -> Standing:
    return standing(attempts, frozenset(hidden), date.fromisoformat(day))


def test_a_quiz_never_answered_is_due_for_its_first_round() -> None:
    assert at("2026-06-01") == Standing(round=1, due=True)


def test_a_round_with_every_answer_right_puts_the_next_off_by_its_gap() -> None:
    right = attempt("2026-06-01", "correct", "correct")

    assert at("2026-06-06", right) == Standing(round=2, due=False)
    assert at("2026-06-07", right) == Standing(round=2, due=True)


def test_the_third_round_is_due_24_days_after_the_second_is_complete() -> None:
    answered = [attempt("2026-06-01", "correct"), attempt("2026-06-09", "correct")]

    assert at("2026-07-02", *answered) == Standing(round=3, due=False)
    assert at("2026-07-03", *answered) == Standing(round=3, due=True)


def test_nothing_is_due_once_three_rounds_are_complete() -> None:
    days = ("2026-06-01", "2026-06-07", "2026-07-01")

    assert at("2026-09-01", *(attempt(day, "correct") for day in days)) == Standing(None, due=False)


def test_a_grade_that_is_not_correct_leaves_the_round_due() -> None:
    for grade in ("incorrect", "incomplete", "skipped", "a grade to come"):
        assert at("2026-06-20", attempt("2026-06-01", "correct", grade)) == Standing(1, due=True)


def test_answering_the_missed_questions_again_completes_the_round_that_day() -> None:
    answered = [
        attempt("2026-06-01", "correct", "incorrect"),
        attempt("2026-06-03", "correct", whole=False, first=1),
    ]

    assert at("2026-06-08", *answered) == Standing(round=2, due=False)
    assert at("2026-06-09", *answered) == Standing(round=2, due=True)


def test_a_question_answered_right_and_then_wrong_is_not_right() -> None:
    answered = [
        attempt("2026-06-01", "correct", "incorrect"),
        attempt("2026-06-02", "incorrect", "correct"),
    ]

    assert at("2026-06-20", *answered) == Standing(1, due=True)


def test_a_later_round_asks_every_question_again() -> None:
    first = attempt("2026-06-01", "correct", "correct")
    some = attempt("2026-06-08", "correct", whole=False)

    assert at("2026-06-08", first, some) == Standing(round=2, due=True)


def test_an_attempt_made_before_a_round_was_due_counts_for_nothing() -> None:
    early = [attempt("2026-06-01", "correct"), attempt("2026-06-05", "correct")]

    assert at("2026-06-07", *early) == Standing(round=2, due=True)


def test_a_question_the_reader_hid_is_not_asked_for() -> None:
    answered = attempt("2026-06-01", "correct", "incorrect")

    assert at("2026-06-02", answered, hidden=(1,)) == Standing(round=2, due=False)


def test_a_quiz_with_every_question_hidden_is_not_complete() -> None:
    assert at("2026-06-02", attempt("2026-06-01", "correct"), hidden=(0,)) == Standing(1, due=True)


def test_no_round_is_complete_before_every_question_was_answered_once() -> None:
    some = attempt("2026-06-01", "correct", whole=False)

    assert at("2026-06-20", some) == Standing(round=1, due=True)
