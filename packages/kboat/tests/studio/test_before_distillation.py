"""The daily run's two phases together: no source is distilled before it has its quiz.

The studio phase goes first, then the distillation, as `kboat-routine` orders them.
"""

import contextlib
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.distill import phase as distill_phase
from kboat.frontmatter import parse_frontmatter
from kboat.nblm import NotebookLM
from kboat.studio import phase as studio_phase

from ..distill.world import (
    ARTICLE,
    TODAY,
    FakeJudge,
    World,
    extraction,
    reconciliation,
)
from ..fake_runner import FakeRunner
from .test_phase import Studio

NEXT_DAY = "2026-06-13"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def account() -> Studio:
    return Studio()


@contextlib.contextmanager
def opened(account: Studio) -> Generator[NotebookLM]:
    yield account


def make_quizzes(world: World, account: Studio, today: str) -> None:
    studio_phase.run_phase(vault=world.vault, today=today, open_nblm=lambda: opened(account))


def distil(world: World, account: Studio, today: str) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    distill_phase.run_phase(
        vault=world.vault,
        knowledge=world.base,
        today=today,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(ARTICLE),
        open_nblm=lambda: opened(account),
    )


def held(world: World) -> dict[str, Any]:
    return parse_frontmatter(world.note.read_text(encoding="utf-8"))


def assert_left_undistilled(world: World, account: Studio) -> None:
    note = held(world)
    assert not note.get("distilled_date")
    assert account.deleted == []
    assert note["notebooklm_id"] == "nb"


def test_a_source_whose_quiz_request_failed_in_passing_is_not_distilled(
    world: World, account: Studio
) -> None:
    account.failing.add("quiz")

    make_quizzes(world, account, TODAY)
    distil(world, account, TODAY)

    assert_left_undistilled(world, account)


def test_it_is_distilled_the_day_its_quiz_is_made_and_keeps_its_notebook(
    world: World, account: Studio
) -> None:
    account.failing.add("quiz")
    make_quizzes(world, account, TODAY)
    distil(world, account, TODAY)
    account.failing.clear()

    make_quizzes(world, account, NEXT_DAY)
    distil(world, account, NEXT_DAY)

    note = held(world)
    assert note.get("quiz_id") == "new-quiz"
    assert note["distilled_date"] == NEXT_DAY
    assert account.deleted == []
    assert note["notebooklm_id"] == "nb"


def test_a_source_with_no_quiz_is_not_distilled_where_the_studio_phase_did_not_run(
    world: World, account: Studio
) -> None:
    distil(world, account, TODAY)

    assert_left_undistilled(world, account)


def test_a_source_with_no_quiz_is_not_distilled_where_the_studio_phase_raised(
    world: World, account: Studio
) -> None:
    def broken() -> contextlib.AbstractContextManager[NotebookLM]:
        raise RuntimeError("a surprise")

    with pytest.raises(RuntimeError, match="a surprise"):
        studio_phase.run_phase(vault=world.vault, today=TODAY, open_nblm=broken)
    distil(world, account, TODAY)

    assert_left_undistilled(world, account)
