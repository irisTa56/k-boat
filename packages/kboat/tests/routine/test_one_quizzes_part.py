"""What a later run of the day makes of the quizzes the day's note already lists."""

from pathlib import Path
from typing import Any

import pytest

from kboat.routine.run import run

from .world import Launcher, ended, quizzed

TODAY = "2026-12-25"
DROP = "drop this quiz and its remaining rounds `quiz-9`"
UNREAD = "- its answers could not be read\n"
UNCHECKED = "- not checked for errors yet: overloaded\n"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    made = tmp_path / "vault"
    (made / "Reviews").mkdir(parents=True)
    return made


def _review(vault: Path) -> Path:
    return vault / "Reviews" / f"{TODAY}.md"


def _part(vault: Path, *quizzes: dict[str, Any]) -> str:
    """The note's quizzes after a run that lists `quizzes`."""
    launch = Launcher(ended("studio", quizzes=list(quizzes)))
    run(vault, TODAY, launch, wait_s=0.01, retry_s=0)
    note = _review(vault).read_text(encoding="utf-8")
    assert note.count("## Quizzes\n") == 1
    return note.partition("## Quizzes\n\n")[2].partition("## Reading\n")[0]


def _edit(vault: Path, was: str, now: str) -> None:
    held = _review(vault).read_text(encoding="utf-8")
    assert was in held
    _review(vault).write_text(held.replace(was, now), encoding="utf-8")


def _check(state: str, *asks: str) -> dict[str, Any]:
    faults = [{"question": n, "asks": a, "what": f"why {a}"} for n, a in enumerate(asks, 1)]
    return {"state": state, "reason": "overloaded", "faults": faults}


FAULTY = _check("faulty", "Which?")
NOT_CHECKED = _check("not_checked")


def test_a_quiz_first_listed_by_a_later_run_joins_the_ones_there(vault: Path) -> None:
    first = _part(vault, quizzed("due"))
    new = quizzed("made", quiz_id="quiz-8", notebooklm_id="nb-8", title="New", round=1)
    added = _part(vault, quizzed("due"), new)
    assert added.startswith("### [New](")
    assert added.endswith(first)
    assert added.count("### ") == 2


def test_what_was_found_and_ticked_in_a_quiz_outlasts_a_later_run(vault: Path) -> None:
    _part(vault, quizzed("due", check=FAULTY))
    _edit(vault, f"- [ ] {DROP}", f"- [x] {DROP}")
    _edit(vault, "- [ ] may be wrong: Which?\n", "- [x] may be wrong: Which?\n\nmy own memo\n")
    held = _review(vault).read_text(encoding="utf-8")
    before = held.partition("## Quizzes\n\n")[2].partition("## Reading\n")[0]
    assert _part(vault, quizzed("due")) == before


@pytest.mark.parametrize(
    ("check", "told"), [(FAULTY, True), (_check("sound"), False)], ids=["faulty", "sound"]
)
def test_a_check_made_by_a_later_run_takes_the_place_of_why_there_was_none(
    vault: Path, check: dict[str, Any], told: bool
) -> None:
    assert UNCHECKED in _part(vault, quizzed("due", check=NOT_CHECKED))
    part = _part(vault, quizzed("due", check=check))
    assert UNCHECKED not in part
    assert ("- [ ] may be wrong: Which?" in part) is told
    assert part.count(DROP) == 1


def test_a_quiz_still_not_checked_says_why_once(vault: Path) -> None:
    _part(vault, quizzed("due", check=NOT_CHECKED | {"reason": "not ready"}))
    part = _part(vault, quizzed("due", check=NOT_CHECKED))
    assert part.count("not checked for errors yet") == 1
    assert UNCHECKED in part


def test_a_quiz_is_listed_as_the_later_run_found_it(vault: Path) -> None:
    unread = quizzed("unread", round=None)
    listed = _part(vault, unread)
    assert UNREAD in listed
    assert "Round" not in listed
    due = _part(vault, quizzed("due"))
    assert UNREAD not in due
    assert "— Round 2\n" in due
    assert _part(vault, unread) == listed


def test_a_fault_found_later_reaches_an_entry_the_reader_wrote_in(vault: Path) -> None:
    _part(vault, quizzed("due", check=NOT_CHECKED))
    _edit(vault, f"- [ ] {DROP}", f"my own memo\n\n- [x] {DROP}")
    part = _part(vault, quizzed("due", check=FAULTY))
    assert part.count("my own memo\n") == 1
    assert part.count(f"- [x] {DROP}") == 1
    assert part.count(DROP) == 1
    assert "- [ ] may be wrong: Which?" in part


def test_a_fault_found_later_puts_the_day_back_on_the_list(vault: Path) -> None:
    _part(vault, quizzed("due", check=NOT_CHECKED))
    _edit(vault, "done: false", "done: true")
    _part(vault, quizzed("due", check=FAULTY))
    assert "done: false\n" in _review(vault).read_text(encoding="utf-8")


def test_a_quiz_that_joins_leaves_the_reader_s_own_blank_lines(vault: Path) -> None:
    _part(vault, quizzed("due"))
    mine = "```text\na\n\n\n\nb\n```\n"
    _edit(vault, f"- [ ] {DROP}\n", f"- [ ] {DROP}\n\n{mine}")
    assert mine in _part(vault, quizzed("due", quiz_id="quiz-8", notebooklm_id="nb-8", title="New"))


def test_a_note_without_its_runs_still_holds_one_part(vault: Path) -> None:
    _part(vault, quizzed("due"))
    _edit(vault, f"- [ ] {DROP}", f"- [x] {DROP}")
    held = _review(vault).read_text(encoding="utf-8")
    runs = held[held.index("## Run ") :]
    assert "## Distillation\n" in runs
    _edit(vault, runs, "")
    _part(vault, quizzed("due"))
    note = _review(vault).read_text(encoding="utf-8")
    assert note.count("## Reading\n") == 1
    assert note.index("## Quizzes\n") < note.index("## Run ")
    assert note.index("## Reading\n") < note.index("## Run ")
    assert note.count(DROP) == 1
    assert note.count(f"- [x] {DROP}") == 1


@pytest.mark.parametrize("later", [2, 3], ids=["same-round", "next-round"])
@pytest.mark.parametrize("end_of", [f"- [ ] {DROP}", " — Round 2"], ids=["box", "heading"])
def test_words_the_reader_adds_to_a_line_of_a_quiz_outlast_a_later_run(
    vault: Path, end_of: str, later: int
) -> None:
    _part(vault, quizzed("due"))
    _edit(vault, f"{end_of}\n", f"{end_of} my own words\n")
    part = _part(vault, quizzed("due", round=later))
    assert "my own words" in part
    [heading] = [
        line
        for line in part.splitlines()
        if line.startswith("### ") and "artifactId=quiz-9" in line
    ]
    assert f"Round {later}" in heading
    if later != 2:
        assert "Round 2" not in heading


def test_a_quiz_made_in_place_of_a_failed_one_ends_the_wait_for_it(vault: Path) -> None:
    promise = "the next run tries for another"
    assert promise in _part(vault, quizzed("not_made", round=None))
    _edit(vault, f"- [ ] {DROP}\n", f"- [ ] {DROP}\n\nmy own memo\n")
    part = _part(vault, quizzed("made", quiz_id="quiz-10", round=1))
    assert "artifactId=quiz-10" in part
    assert "my own memo\n" in part
    assert promise not in part


def test_another_reason_found_against_a_question_is_told_too(vault: Path) -> None:
    assert "why Which?" in _part(vault, quizzed("due", check=FAULTY))
    other = FAULTY | {"faults": [FAULTY["faults"][0] | {"what": "another reason"}]}
    part = _part(vault, quizzed("due", check=other))
    assert "why Which?" in part
    assert "another reason" in part


def test_a_first_quiz_of_the_day_leaves_what_stands_above_the_runs(vault: Path) -> None:
    run(vault, TODAY, Launcher(), wait_s=0.01, retry_s=0)
    _edit(vault, "## Reading\n", "my own memo\n\n## Reading\n\nanother memo\n")
    assert _part(vault, quizzed("due")).endswith("my own memo\n\n")
    assert "## Reading\n\nanother memo\n" in _review(vault).read_text(encoding="utf-8")


def test_a_note_without_its_runs_but_with_the_readings_holds_one_part(vault: Path) -> None:
    _part(vault, quizzed("due"))
    held = _review(vault).read_text(encoding="utf-8")
    _edit(vault, held[held.index("## Run ") : held.index("## Distillation")], "")
    _part(vault, quizzed("due"))
    note = _review(vault).read_text(encoding="utf-8")
    assert note.count("## Reading\n") == 1
    assert note.index("## Reading\n") < note.index("## Run ") < note.index("## Distillation\n")


def test_a_heading_of_the_reader_s_above_the_box_is_not_taken_for_the_quiz_s(vault: Path) -> None:
    _part(vault, quizzed("due"))
    _edit(vault, f"- [ ] {DROP}", f"### Mine\n\n- [ ] {DROP}")
    part = _part(vault, quizzed("due", round=3))
    assert part.count("artifactId=quiz-9") == 1
    assert "— Round 3\n\n### Mine\n" in part


def test_the_copy_kept_with_the_logs_has_the_quizzes(vault: Path) -> None:
    (vault / "Reviews").rmdir()
    launch = Launcher(ended("studio", quizzes=[quizzed("due")]))
    run(vault, TODAY, launch, wait_s=0.01, retry_s=0)
    [kept] = (vault.parent / "logs").glob("routine-*.md")
    assert kept.read_text(encoding="utf-8").startswith("## Quizzes\n\n### [Quizzed](")


def test_a_quiz_told_of_in_another_shape_costs_the_day_no_report(vault: Path) -> None:
    quiz = quizzed("due")
    del quiz["round"]
    run(vault, TODAY, Launcher(ended("studio", quizzes=[quiz])), wait_s=0.01, retry_s=0)
    assert "## Run " in _review(vault).read_text(encoding="utf-8")


def test_a_quiz_a_later_run_says_nothing_of_stays_as_it_was_beside_one_it_lists(
    vault: Path,
) -> None:
    unread = quizzed("unread", quiz_id="quiz-8", notebooklm_id="nb-8", round=None, title="Other")
    before = _part(vault, quizzed("due"), unread)
    assert _part(vault, quizzed("due")) == before


def test_a_run_that_checks_nothing_leaves_why_there_was_no_check(vault: Path) -> None:
    _part(vault, quizzed("due", check=NOT_CHECKED))
    assert UNCHECKED in _part(vault, quizzed("unread", round=None))


def test_a_third_run_says_once_that_a_failed_quiz_was_replaced(vault: Path) -> None:
    _part(vault, quizzed("not_made", round=None))
    second = _part(vault, quizzed("made", quiz_id="quiz-10", round=1))
    assert _part(vault, quizzed("due", quiz_id="quiz-10", round=1)) == second
