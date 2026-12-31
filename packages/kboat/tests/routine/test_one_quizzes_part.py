"""What a later run of the day makes of the quizzes the day's note already lists."""

from pathlib import Path
from typing import Any

import pytest

from kboat.routine.phase import Ended
from kboat.routine.run import run

from .world import Launcher, broken, ended, quizzed

TODAY = "2026-12-25"
OTHER = quizzed("due", quiz_id="quiz-8", notebooklm_id="nb-8", title="Other", round=1)


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    made = tmp_path / "vault"
    (made / "Reviews").mkdir(parents=True)
    return made


def _review(vault: Path) -> Path:
    return vault / "Reviews" / f"{TODAY}.md"


def _after(vault: Path, *ends: Ended) -> str:
    run(vault, TODAY, Launcher(*ends), wait_s=0.01, retry_s=0)
    return _review(vault).read_text(encoding="utf-8")


def _listing(*quizzes: dict[str, Any]) -> Ended:
    return ended("studio", quizzes=list(quizzes))


def _part(note: str) -> str:
    """The one part the note holds for them."""
    assert note.count("## Quizzes\n") == 1
    return note.partition("## Quizzes\n\n")[2].partition("\n## ")[0]


def _edit(vault: Path, was: str, now: str) -> None:
    held = _review(vault).read_text(encoding="utf-8")
    assert was in held
    _review(vault).write_text(held.replace(was, now), encoding="utf-8")


def test_the_part_lists_what_the_last_run_does(vault: Path) -> None:
    _after(vault, _listing(quizzed("due", open_errors=[1])))
    part = _part(_after(vault, _listing(quizzed("due", round=3), OTHER)))
    assert "Round 3" in part
    assert "[Other](" in part
    assert "Round 2" not in part
    assert "Question 1" not in part


def test_the_part_goes_where_no_quiz_is_listed_any_more(vault: Path) -> None:
    _after(vault, _listing(quizzed("due")))
    note = _after(vault, _listing(quizzed("waiting")))
    assert "## Quizzes" not in note
    assert note.count("## Reading\n") == 1


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(broken("auth"), id="stopped before them"),
        pytest.param(broken("studio"), id="the phase broke"),
        pytest.param(ended("studio", 1, stopped="no session"), id="NotebookLM did not open"),
    ],
)
def test_a_run_that_looked_into_no_quiz_leaves_the_part(vault: Path, second: Ended) -> None:
    part = _part(_after(vault, _listing(quizzed("due"))))
    assert _part(_after(vault, second)) == part


def test_a_run_that_could_not_list_the_sources_leaves_the_part(vault: Path) -> None:
    part = _part(_after(vault, _listing(quizzed("due"))))
    unread = [{"path": "Sources", "error": "could not be listed"}]
    assert _part(_after(vault, ended("studio", 1, anomalies=unread))) == part


def test_a_run_that_could_not_read_every_source_and_lists_no_quiz_leaves_the_part(
    vault: Path,
) -> None:
    part = _part(_after(vault, _listing(quizzed("due"))))
    unread = [{"path": "Sources/999999999999.md", "error": "could not be read"}]
    other = quizzed("waiting", quiz_id="quiz-8", notebooklm_id="nb-8", title="Other")
    second = ended("studio", 1, quizzes=[other], anomalies=unread)
    assert _part(_after(vault, second)) == part


def test_the_part_comes_back_to_the_top(vault: Path) -> None:
    held = _after(vault, _listing(quizzed("due")))
    part = f"## Quizzes\n\n{_part(held)}\n"
    _review(vault).write_text(f"{held.replace(part, '')}\n{part}", encoding="utf-8")
    note = _after(vault, _listing(quizzed("due")))
    _part(note)
    assert note.index("## Quizzes\n") < note.index("## Reading\n") < note.index("## Run ")


def test_what_the_reader_wrote_around_the_part_stays(vault: Path) -> None:
    run(vault, TODAY, Launcher(), wait_s=0.01, retry_s=0)
    _edit(vault, "## Reading\n", "## Mine\n\nmy own memo\n\n## Reading\n\nanother memo\n")
    for _ in range(2):
        note = _after(vault, _listing(quizzed("due")))
        assert "[Quizzed](" in _part(note)
        assert "my own memo\n\n## Reading\n\nanother memo\n" in note


@pytest.mark.parametrize("gone", ["runs", "runs and readings"])
def test_a_note_without_its_runs_still_holds_one_part(vault: Path, gone: str) -> None:
    held = _after(vault, _listing(quizzed("due")))
    end = held.index("## Distillation") if gone == "runs" else len(held)
    _edit(vault, held[held.index("## Run ") : end], "")
    note = _after(vault, _listing(quizzed("due")))
    _part(note)
    assert note.count("## Reading\n") == 1
    assert note.index("## Reading\n") < note.index("## Run ") < note.index("## Distillation\n")


def test_the_copy_kept_with_the_logs_has_the_quizzes(vault: Path) -> None:
    (vault / "Reviews").rmdir()
    run(vault, TODAY, Launcher(_listing(quizzed("due"))), wait_s=0.01, retry_s=0)
    [kept] = (vault.parent / "logs").glob("routine-*.md")
    text = kept.read_text(encoding="utf-8")
    assert text.startswith("## Quizzes\n\n")
    assert "- [Quizzed](" in text


def test_a_quiz_told_of_in_another_shape_costs_the_day_no_report(vault: Path) -> None:
    quiz = quizzed("due")
    del quiz["round"]
    assert "## Run " in _after(vault, _listing(quiz))
