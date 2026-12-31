"""The daily run's two phases together: no source is distilled before it has its quiz.

The studio phase goes first, then the distillation, as `kboat-routine` orders them.
"""

import contextlib
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pytest
from notebooklm import exceptions

from kboat.distill import phase as distill_phase
from kboat.frontmatter import parse_frontmatter
from kboat.nblm import Held, NotebookLM
from kboat.routine.verdict import Finding, findings
from kboat.schema import review_link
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
from ..routine.world import ended
from .test_phase import (
    Studio,
    faults,
    notified_by_the_daily_run,
    phase,
    quiz_raising,
)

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
    studio_phase.run_phase(
        vault=world.vault,
        today=today,
        open_nblm=lambda: opened(account),
        runner=FakeRunner(faults()),
    )


def distil(world: World, account: Studio, today: str) -> list[Finding]:
    """Distil, and say what the daily run would notify of it."""
    judge = FakeJudge(extraction(), reconciliation())
    report, _ = distill_phase.run_phase(
        vault=world.vault,
        knowledge=world.base,
        today=today,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(ARTICLE),
        open_nblm=lambda: opened(account),
    )
    # The world's concept notes are not indexed, which is told of on every run.
    report["unindexed"] = []
    return [f for f in findings({"distill": ended("distill", **report)}) if f.notify]


def held(world: World) -> dict[str, Any]:
    return parse_frontmatter(world.note.read_text(encoding="utf-8"))


def assert_left_undistilled(world: World, account: Studio) -> None:
    note = held(world)
    assert not note.get("distilled_in")
    assert account.deleted == []
    assert note["notebooklm_id"] == "nb"


@pytest.mark.parametrize(
    "error",
    [
        exceptions.RateLimitError("slow down"),
        exceptions.DecodingError("another format"),
        OSError("the disk fell over"),
    ],
)
def test_a_source_whose_quiz_was_not_made_is_not_distilled_whatever_stopped_it_and_is_notified(
    world: World, account: Studio, error: Exception
) -> None:
    quiz_raising(account, error)

    make_quizzes(world, account, TODAY)
    [found] = distil(world, account, TODAY)

    assert_left_undistilled(world, account)
    assert "How paging works" in found.text
    # The command that takes one source again would distil it with no quiz.
    assert found.command == "kboat-studio run"


def test_a_source_whose_notebook_lost_its_original_is_told_of_once_it_is_ripe(
    world: World, account: Studio
) -> None:
    account.holding["nb"] = []

    make_quizzes(world, account, TODAY)

    assert distil(world, account, TODAY) != []
    assert_left_undistilled(world, account)


def test_a_quiz_whose_id_the_note_did_not_take_leaves_its_source_undistilled(
    world: World, account: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise OSError("the disk fell over")

    monkeypatch.setattr(studio_phase, "stamp", refuse)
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
    assert note["distilled_in"] == review_link(NEXT_DAY)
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
        studio_phase.run_phase(
            vault=world.vault, today=TODAY, open_nblm=broken, runner=FakeRunner()
        )
    distil(world, account, TODAY)

    assert_left_undistilled(world, account)


def sources_raising(account: Studio, error: Exception) -> None:
    def refuse(notebook_id: str) -> tuple[Held, ...]:
        raise error

    account.sources = refuse


def http_status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://notebooklm.google.com/")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def rpc_error_from_http_status(status: int) -> exceptions.RPCError:
    """A rejected login as the library maps it: no code, and the HTTP failure as its cause."""
    try:
        raise exceptions.RPCError(f"HTTP {status}") from http_status_error(status)
    except exceptions.RPCError as error:
        return error


# The second shape reaches the caller where the library's refresh of the login failed too.
LOGIN_REJECTIONS = [
    pytest.param(rpc_error_from_http_status(401), id="rpc-error-from-401"),
    pytest.param(rpc_error_from_http_status(403), id="rpc-error-from-403"),
    pytest.param(http_status_error(401), id="http-status-401"),
]


@pytest.mark.parametrize("error", LOGIN_REJECTIONS)
def test_a_quiz_request_whose_login_was_rejected_is_not_notified(
    world: World, account: Studio, error: Exception
) -> None:
    quiz_raising(account, error)

    assert notified_by_the_daily_run(phase(world, account)) == []


@pytest.mark.parametrize("error", LOGIN_REJECTIONS)
def test_a_source_listing_whose_login_was_rejected_is_not_notified(
    world: World, account: Studio, error: Exception
) -> None:
    sources_raising(account, error)

    assert notified_by_the_daily_run(phase(world, account)) == []
