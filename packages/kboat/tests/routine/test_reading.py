"""Where the day's note shows the lists to read from, and that it shows them once."""

from pathlib import Path

import pytest

from kboat.routine.run import run

from .world import Launcher, broken, ended, quizzed

TODAY = "2026-12-25"
FRONT = "---\ndone: false\n---\n"
READING = "## Reading\n\n![[Feeds.base]]\n\n![[Sources.base]]\n\n![[Kindles.base]]\n"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    made = tmp_path / "vault"
    (made / "Reviews").mkdir(parents=True)
    return made


def _review(vault: Path) -> Path:
    return vault / "Reviews" / f"{TODAY}.md"


def _after(vault: Path, launch: Launcher) -> str:
    run(vault, TODAY, launch, wait_s=0.01, retry_s=0)
    return _review(vault).read_text(encoding="utf-8")


def _parts(note: str) -> list[str]:
    """The note's level-two headings in order, a run's without its time."""
    return [
        line[:6] if line.startswith("## Run") else line
        for line in note.splitlines()
        if line.startswith("## ")
    ]


def test_the_lists_open_the_note_of_a_day_with_no_quiz(vault: Path) -> None:
    assert _after(vault, Launcher()).startswith(f"{FRONT}\n{READING}\n## Run ")


def test_the_lists_stand_between_the_quizzes_and_the_run(vault: Path) -> None:
    note = _after(vault, Launcher(ended("studio", quizzes=[quizzed("due", title="## Run 1")])))
    assert _parts(note) == ["## Quizzes", "## Reading", "## Run", "## Distillation"]
    assert f"\n\n{READING}\n## Run " in note


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(Launcher(ended("studio", quizzes=[quizzed("due")])), id="listing the quiz"),
        pytest.param(Launcher(), id="listing none"),
        pytest.param(Launcher(broken("auth")), id="stopped before the quizzes"),
    ],
)
def test_the_quizzes_and_the_lists_stay_on_top_of_every_run(vault: Path, second: Launcher) -> None:
    _after(vault, Launcher(ended("studio", quizzes=[quizzed("due")])))
    note = _after(vault, second)
    assert _parts(note) == ["## Quizzes", "## Reading", "## Run", "## Run", "## Distillation"]
    assert note.count(READING) == 1


def test_the_newest_run_stands_above_the_earlier_ones(vault: Path) -> None:
    _after(vault, Launcher(broken("pick", stderr="the first run")))
    note = _after(vault, Launcher(broken("pick", stderr="the second run")))
    assert note.index("the second run") < note.index("the first run")


@pytest.mark.parametrize(
    "mine",
    [
        pytest.param(READING.replace("Sources.base", "Sources.base#Shelf"), id="another view"),
        pytest.param(READING.replace("## Reading\n", "## Reading\n\nmy memo\n"), id="a memo"),
        pytest.param(f"{READING}\n```sh\n# mine, not a heading\nls\n```\n", id="a code block"),
        pytest.param(f"{READING}\n# Memo\n\nmy own words\n", id="a section"),
    ],
)
def test_a_second_run_leaves_the_lists_as_the_reader_made_them(vault: Path, mine: str) -> None:
    held = _after(vault, Launcher()).replace(READING, mine)
    _review(vault).write_text(held, encoding="utf-8")
    assert _after(vault, Launcher()).startswith(f"{FRONT}\n{mine}\n## Run ")


def test_the_lists_are_put_back_where_the_reader_took_them_out(vault: Path) -> None:
    launch = Launcher(ended("studio", quizzes=[quizzed("due")]))
    held = _after(vault, launch).replace(READING, "")
    _review(vault).write_text(held, encoding="utf-8")
    note = _after(vault, launch)
    assert _parts(note) == ["## Quizzes", "## Reading", "## Run", "## Run", "## Distillation"]


def test_a_review_a_distillation_made_first_gets_the_lists_above_its_readings(vault: Path) -> None:
    readings = "### Read\n\nSource: https://example.com/d\n"
    _review(vault).write_text(f"{FRONT}\n{readings}", encoding="utf-8")
    note = _after(vault, Launcher())
    assert _parts(note) == ["## Reading", "## Run", "## Distillation"]
    assert note.endswith(readings)


def test_a_run_its_preconditions_stopped_shows_the_lists(vault: Path) -> None:
    assert READING in _after(vault, Launcher(broken("doctor")))


def test_the_copy_kept_with_the_logs_has_no_lists(vault: Path) -> None:
    (vault / "Reviews").rmdir()
    run(vault, TODAY, Launcher(), wait_s=0.01, retry_s=0)
    [kept] = (vault.parent / "logs").glob("routine-*.md")
    assert "## Reading" not in kept.read_text(encoding="utf-8")
