"""What the daily run asks of a person where a deleted notebook stays named on its note."""

from collections.abc import Callable
from pathlib import Path

import pytest

from kboat.lock import vault_lock

from ..distill.world import World, source
from .test_phase import Studio, dates, held, notified_by_the_daily_run, phase


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def studio() -> Studio:
    return Studio()


def finished_and_distilled(world: World) -> None:
    """A note with every round on it, so that nothing is written before the notebook goes."""
    complete = dates("2026-04-01", "2026-04-10", "2026-05-10")
    text = source(
        distilled_in='"[[Reviews/2026-06-09]]"', quiz_id="quiz-1", quiz_completed_dates=complete
    )
    world.note.write_text(text, encoding="utf-8")


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_note_another_run_kept_from_being_cleared_is_not_notified(
    world: World, studio: Studio
) -> None:
    finished_and_distilled(world)

    with vault_lock(world.vault):
        done = phase(world, studio)

    assert notified_by_the_daily_run(done) == []


@pytest.mark.usefixtures("brief_lock_wait")
def test_the_next_run_clears_a_note_another_run_kept_from_being_cleared(
    world: World, studio: Studio
) -> None:
    finished_and_distilled(world)
    with vault_lock(world.vault):
        phase(world, studio)

    done = phase(world, studio)

    assert not held(world).get("notebooklm_id")
    assert notified_by_the_daily_run(done) == []


def naming_a_key_twice(note: Path) -> None:
    text = note.read_text(encoding="utf-8")
    note.write_text(text.replace("title: How", "title: Twice\ntitle: How"), encoding="utf-8")


def no_longer_utf8(note: Path) -> None:
    note.write_bytes(note.read_bytes() + b"\xff")


@pytest.mark.parametrize("spoil", [naming_a_key_twice, no_longer_utf8])
def test_a_note_no_run_would_clear_is_notified(
    world: World, studio: Studio, spoil: Callable[[Path], None]
) -> None:
    finished_and_distilled(world)
    studio.while_deleting = lambda: spoil(world.note)

    done = phase(world, studio)

    assert studio.deleted == ["nb"]
    assert notified_by_the_daily_run(done) != []
    left = world.note.read_bytes()
    phase(world, studio)
    assert world.note.read_bytes() == left
    assert b"notebooklm_id: nb" in left
