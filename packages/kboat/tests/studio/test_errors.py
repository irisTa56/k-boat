"""What the vault holds of the questions a check found at fault, and for how long."""

from pathlib import Path

import pytest

from kboat.lock import vault_lock

from ..distill.world import SLUG, TODAY, World
from ..fake_runner import FakeRunner
from .test_phase import THREE_ROUNDS, Studio, faults, held, only, phase

DISTILLED = '"[[Reviews/2026-06-09]]"'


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


def _put(world: World, name: str, note: str = "---\ndone: false\n---\n\nmine\n") -> Path:
    _folder(world).mkdir(exist_ok=True)
    path = _folder(world) / name
    path.write_text(note, encoding="utf-8")
    return path


def test_each_question_at_fault_gets_a_note_of_its_own(world: World, studio: Studio) -> None:
    studio.quiz = (
        {"type": "short_answer", "question": "What does ![it](u) hold?"},
        {"type": "short_answer", "question": "Why four?"},
    )
    found = faults((1, "Mappings, ![not](u) pages."), (2, "History."), (1, "Two are right."))

    entry = only(phase(world, studio, FakeRunner(found), title="'How ![it](u) works'"))

    assert _names(world) == [f"{SLUG}-1.md", f"{SLUG}-2.md"]
    assert (_folder(world) / f"{SLUG}-1.md").read_text(encoding="utf-8") == (
        "---\ndone: false\n---\n\n"
        f"How !\\[it](u) works ([[Sources/{SLUG}|source note]])\n\n"
        "Question 1, as numbered when checked: What does !\\[it](u) hold?\n\n"
        "> [!warning]- Why (gives the answer away)\n"
        "> - Mappings, !\\[not](u) pages.\n> - Two are right.\n\n"
        "Where the answer the quiz accepts is the wrong one, hide the question in the quiz, "
        "and it no longer counts.\n"
    )
    assert entry["open_errors"] == [1, 2]
    assert held(world)["quiz_checked_date"] == TODAY


def test_a_sound_quiz_gets_none(world: World, studio: Studio) -> None:
    entry = only(phase(world, studio))
    assert (_names(world), entry["open_errors"]) == ([], [])


def test_an_error_is_told_of_until_the_reader_is_done_with_it(world: World, studio: Studio) -> None:
    studio.answered()
    done = _put(world, f"{SLUG}-2.md")
    _put(world, f"{SLUG}-10.md")
    _put(world, "aaaaaaaaaaaa-1.md")
    fields = {"quiz_id": "quiz-1", "quiz_checked_date": "2026-06-05"}
    assert only(phase(world, studio, **fields))["open_errors"] == [2, 10]
    done.write_text("---\ndone: true\n---\n", encoding="utf-8")
    assert only(phase(world, studio, **fields))["open_errors"] == [10]


@pytest.mark.parametrize("note", [b"\xff", b"no frontmatter\n"])
def test_an_error_that_cannot_be_read_is_told_of(world: World, studio: Studio, note: bytes) -> None:
    studio.answered()
    _put(world, f"{SLUG}-2.md").write_bytes(note)
    fields = {"quiz_id": "quiz-1", "quiz_checked_date": "2026-06-05"}
    assert only(phase(world, studio, **fields))["open_errors"] == [2]


def test_a_folder_that_cannot_be_listed_is_warned_of(world: World, studio: Studio) -> None:
    studio.answered()
    _put(world, f"{SLUG}-2.md")
    _folder(world).chmod(0)
    try:
        fields = {"quiz_id": "quiz-1", "quiz_checked_date": "2026-06-05"}
        entry = only(phase(world, studio, **fields))
    finally:
        _folder(world).chmod(0o755)
    assert (entry["outcome"], entry["open_errors"]) == ("due", [])
    assert [w for w in entry["warnings"] if "QuizErrors" in w]


def test_another_check_replaces_what_the_one_before_found(world: World, studio: Studio) -> None:
    studio.answered()
    _put(world, f"{SLUG}-1.md")
    other = _put(world, "aaaaaaaaaaaa-1.md")

    entry = only(phase(world, studio, FakeRunner(faults((2, "Wrong."))), quiz_id="quiz-1"))

    assert _names(world) == sorted([other.name, f"{SLUG}-2.md"])
    assert entry["open_errors"] == [2]


@pytest.mark.usefixtures("brief_lock_wait")
def test_what_the_vault_would_not_take_leaves_the_quiz_unchecked(
    world: World, studio: Studio
) -> None:
    studio.answered()
    runner = FakeRunner(faults((1, "It gives the answer away.")))
    with vault_lock(world.vault):
        entry = only(phase(world, studio, runner, quiz_id="quiz-1"))
    assert (entry["outcome"], entry["check"]["state"]) == ("due", "not_checked")
    assert entry["check"]["reason"]
    assert "gives the answer" not in entry["check"]["reason"]
    assert ("quiz_checked_date" in held(world), _names(world)) == (False, [])


def test_a_note_that_would_not_take_the_day_leaves_the_quiz_unchecked(
    world: World, studio: Studio
) -> None:
    studio.answered()
    runner = FakeRunner(faults((1, "Wrong.")))
    text = world.note.read_text(encoding="utf-8")
    twice = "picked: false\npicked: false\nquiz_id: quiz-1\n"
    world.note.write_text(text.replace("picked: false\n", twice), encoding="utf-8")
    entry = only(phase(world, studio, runner))
    assert (entry["outcome"], entry["check"]["state"]) == ("due", "not_checked")


def test_the_errors_go_with_the_quiz(world: World, studio: Studio) -> None:
    studio.answered(*THREE_ROUNDS)
    _put(world, f"{SLUG}-1.md")
    _put(world, "aaaaaaaaaaaa-1.md")

    phase(world, studio, quiz_id="quiz-1", distilled_in=DISTILLED)

    assert (studio.deleted, _names(world)) == (["nb"], ["aaaaaaaaaaaa-1.md"])


def test_the_errors_stay_with_a_quiz_that_does(world: World, studio: Studio) -> None:
    studio.answered(*THREE_ROUNDS)
    _put(world, f"{SLUG}-1.md")
    phase(world, studio, quiz_id="quiz-1", distilled_in=DISTILLED, keep="true")
    assert _names(world) == [f"{SLUG}-1.md"]


def test_errors_that_could_not_be_deleted_leave_the_note_naming_the_quiz(
    world: World, studio: Studio
) -> None:
    """So that the next run comes back to them."""
    studio.answered(*THREE_ROUNDS)
    _put(world, f"{SLUG}-1.md")
    _folder(world).chmod(0o555)
    try:
        entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in=DISTILLED))
    finally:
        _folder(world).chmod(0o755)
    assert entry["notebook"]["reason"]
    assert held(world)["quiz_id"] == "quiz-1"
    phase(world, studio)
    assert (_names(world), held(world).get("quiz_id")) == ([], None)


def test_a_quiz_made_anew_does_not_take_over_the_errors_of_the_one_before(
    world: World, studio: Studio
) -> None:
    studio.answered(status="failed")
    _put(world, f"{SLUG}-1.md")
    # A check would replace them.
    studio.making = ["in_progress"] * 1000
    entry = only(phase(world, studio, quiz_id="quiz-1"))
    assert entry["check"]["state"] == "not_checked"
    assert (entry["outcome"], entry["open_errors"], _names(world)) == ("made", [], [])


def test_a_quiz_that_could_not_be_checked_is_left_for_the_next_run_to_check(
    world: World, studio: Studio
) -> None:
    _put(world, f"{SLUG}-1.md")
    studio.answered()
    studio.failing |= {"questions"}
    entry = only(phase(world, studio, quiz_id="quiz-1"))
    assert entry["check"]["state"] == "not_checked"
    assert ("quiz_checked_date" in held(world), _names(world)) == (False, [f"{SLUG}-1.md"])


def test_a_quiz_whose_errors_the_vault_would_not_take_is_checked_again(
    world: World, studio: Studio
) -> None:
    studio.answered()
    _put(world, "aaaaaaaaaaaa-1.md")
    _folder(world).chmod(0o555)
    try:
        entry = only(phase(world, studio, FakeRunner(faults((1, "Wrong."))), quiz_id="quiz-1"))
    finally:
        _folder(world).chmod(0o755)
    assert entry["check"]["state"] == "not_checked"
    assert "quiz_checked_date" not in held(world)
