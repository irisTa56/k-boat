"""Where the day's note shows the lists to read from, and that it shows them once."""

from pathlib import Path

import pytest

from kboat.routine.run import run

from .world import Launcher, broken, ended, quizzed

TODAY = "2026-12-25"
FRONT = f"---\ntype: review\ndate: {TODAY}\ndone: false\n---\n"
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


def test_a_second_run_moves_the_lists_above_its_own_part(vault: Path) -> None:
    launch = Launcher(ended("studio", quizzes=[quizzed("due")]))
    _after(vault, launch)
    note = _after(vault, launch)
    assert _parts(note) == [
        *("## Quizzes", "## Reading", "## Run"),
        *("## Quizzes", "## Run", "## Distillation"),
    ]
    assert note.count(READING) == 1


def test_a_second_run_leaves_a_list_the_reader_changed_where_it_stands(vault: Path) -> None:
    mine = "![[Sources.base#Shelf]]"
    held = _after(vault, Launcher()).replace("![[Sources.base]]", mine)
    _review(vault).write_text(held, encoding="utf-8")
    note = _after(vault, Launcher())
    assert note.startswith(f"{FRONT}\n{READING}\n## Run ")
    assert note.count(mine) == 1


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


@pytest.mark.parametrize(
    "section",
    [
        pytest.param("### Read\n\nSource: https://example.com/d\n", id="distilled-reading"),
        pytest.param("# Memo\n\nmy own words\n", id="readers-own-section"),
    ],
)
def test_a_section_after_the_lists_is_not_carried_above_the_run(vault: Path, section: str) -> None:
    _review(vault).write_text(f"{FRONT}\n{READING}\n{section}", encoding="utf-8")
    note = _after(vault, Launcher())
    assert note.count(READING) == 1
    assert note.count(section) == 1
    assert note.index(READING) < note.index("\n## Run ") < note.index(section)


def test_a_second_run_keeps_a_code_block_below_the_lists_whole(vault: Path) -> None:
    block = "```sh\n# mine, not a heading\nls\n```\n"
    first = _after(vault, Launcher())
    _review(vault).write_text(first.replace(READING, f"{READING}\n{block}"), encoding="utf-8")
    note = _after(vault, Launcher())
    assert note.count(block) == 1
    assert note.count(READING) == 1
    assert note.index(READING) < note.index("\n## Run ")


@pytest.mark.parametrize(
    "above",
    [
        pytest.param("## Reading\n\n", id="under-the-heading"),
        pytest.param("![[Feeds.base]]\n\n", id="between-two-lists"),
    ],
)
def test_a_memo_among_the_lists_leaves_them_whole_above_the_run(vault: Path, above: str) -> None:
    memo = "my own memo\n"
    first = _after(vault, Launcher())
    mine = READING.replace(above, f"{above}{memo}\n")
    _review(vault).write_text(first.replace(READING, mine), encoding="utf-8")
    note = _after(vault, Launcher())
    assert note.count(READING) == 1
    assert note.index(READING) < note.index("\n## Run ")
    for line in filter(None, READING.splitlines()):
        assert note.splitlines().count(line) == 1
    assert note.count(memo) == 1
