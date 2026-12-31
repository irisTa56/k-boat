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
    added = _part(vault, quizzed("due"), quizzed("made", quiz_id="quiz-8", title="New", round=1))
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
    assert mine in _part(vault, quizzed("due", quiz_id="quiz-8", title="New"))


def test_a_question_found_at_fault_again_is_told_of_once(vault: Path) -> None:
    # The day of a check may fail to reach the source note, and the next run checks again.
    first = _part(vault, quizzed("due", check=FAULTY))
    _edit(vault, "- [ ] may be wrong: Which?", "- [x] may be wrong: Which?")
    _edit(vault, "done: false", "done: true")
    again = _part(vault, quizzed("due", check=FAULTY))
    assert again == first.replace("- [ ] may be wrong", "- [x] may be wrong")
    assert "done: true\n" in _review(vault).read_text(encoding="utf-8")


def test_a_question_newly_found_at_fault_joins_the_one_told_of(vault: Path) -> None:
    _part(vault, quizzed("due", check=FAULTY))
    part = _part(vault, quizzed("due", check=_check("faulty", "Which?", "Why?")))
    assert part.count("may be wrong: Which?") == 1
    assert part.count("- [ ] may be wrong: Why?") == 1
