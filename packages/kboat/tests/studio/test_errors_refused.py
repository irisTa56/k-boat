"""What a run says, and leaves behind, where the vault refuses part of what it does with the
notes on a quiz's errors."""

from pathlib import Path

import pytest

from ..distill.world import SLUG, World
from ..fake_runner import FakeRunner
from .test_phase import Studio, faults, held, only, phase


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def studio() -> Studio:
    return Studio()


def _folder(world: World) -> Path:
    return world.vault / "Sources" / "QuizErrors"


def _names(world: World) -> list[str]:
    return sorted(p.name for p in _folder(world).iterdir()) if _folder(world).exists() else []


def _put(world: World, name: str) -> None:
    _folder(world).mkdir(exist_ok=True)
    (_folder(world) / name).write_text("---\ndone: false\n---\n\nmine\n", encoding="utf-8")


def test_a_quiz_whose_day_the_note_refused_is_left_no_note_on_its_errors(
    world: World, studio: Studio
) -> None:
    studio.answered()
    text = world.note.read_text(encoding="utf-8")
    twice = "picked: false\npicked: false\nquiz_id: quiz-1\n"
    world.note.write_text(text.replace("picked: false\n", twice), encoding="utf-8")

    entry = only(phase(world, studio, FakeRunner(faults((1, "Wrong.")))))

    assert entry["check"]["state"] == "not_checked"
    assert (entry["open_errors"], _names(world)) == ([], [])


def test_the_quiz_id_told_is_the_notes_where_the_old_errors_cannot_be_deleted(
    world: World, studio: Studio
) -> None:
    studio.answered(status="failed")
    _put(world, f"{SLUG}-1.md")
    _folder(world).chmod(0o555)
    try:
        entry = only(phase(world, studio, quiz_id="quiz-1"))
    finally:
        _folder(world).chmod(0o755)

    expected = "new-quiz" if "quiz" in studio.asked else "quiz-1"
    assert (entry["quiz_id"], held(world)["quiz_id"]) == (expected, expected)
