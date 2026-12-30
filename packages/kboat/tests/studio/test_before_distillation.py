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
from kboat.routine import order
from kboat.studio import phase as studio_phase

from ..distill.world import (
    ARTICLE,
    SLUG,
    TODAY,
    FakeJudge,
    World,
    extraction,
    reconciliation,
)
from ..fake_runner import FakeRunner
from ..routine.world import ended
from .test_phase import (
    LASTING_RPC_ERRORS,
    Studio,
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


def sources_raising(account: Studio, error: Exception) -> None:
    def refuse(notebook_id: str) -> tuple[Held, ...]:
        raise error

    account.sources = refuse


def distilled_without_quiz(done: tuple[dict[str, Any], bool]) -> list[str]:
    """The sources the daily run's distillation is told not to hold back for a quiz."""
    report, _ = done
    command = order.argv("distill", TODAY, {"studio": ended("studio", **report)})
    if "--without-quiz" not in command:
        return []
    return command[command.index("--without-quiz") + 1].split(",")


LASTING_LISTING_ERRORS = [
    exceptions.DecodingError("another format"),
    exceptions.ClientError("a request it will not take"),
    *LASTING_RPC_ERRORS,
]


@pytest.mark.parametrize("error", LASTING_LISTING_ERRORS)
def test_a_notebook_no_later_run_would_list_the_sources_of_is_notified(
    world: World, account: Studio, error: Exception
) -> None:
    sources_raising(account, error)

    assert notified_by_the_daily_run(phase(world, account)) != []


@pytest.mark.parametrize("error", LASTING_LISTING_ERRORS)
def test_a_notebook_no_later_run_would_list_the_sources_of_holds_no_distillation_back(
    world: World, account: Studio, error: Exception
) -> None:
    sources_raising(account, error)

    assert distilled_without_quiz(phase(world, account)) == [SLUG]


def test_a_notebook_whose_sources_could_not_be_listed_this_once_is_left_to_the_next_run(
    world: World, account: Studio
) -> None:
    sources_raising(account, exceptions.RateLimitError("slow down"))

    done = phase(world, account)

    assert notified_by_the_daily_run(done) == []
    assert distilled_without_quiz(done) == []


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
def test_a_quiz_request_whose_login_was_rejected_holds_the_distillation_back(
    world: World, account: Studio, error: Exception
) -> None:
    quiz_raising(account, error)

    assert distilled_without_quiz(phase(world, account)) == []


@pytest.mark.parametrize("error", LOGIN_REJECTIONS)
def test_a_quiz_request_whose_login_was_rejected_is_not_notified(
    world: World, account: Studio, error: Exception
) -> None:
    quiz_raising(account, error)

    assert notified_by_the_daily_run(phase(world, account)) == []


@pytest.mark.parametrize("error", LOGIN_REJECTIONS)
def test_a_source_listing_whose_login_was_rejected_holds_the_distillation_back(
    world: World, account: Studio, error: Exception
) -> None:
    sources_raising(account, error)

    assert distilled_without_quiz(phase(world, account)) == []


@pytest.mark.parametrize("error", LOGIN_REJECTIONS)
def test_a_source_listing_whose_login_was_rejected_is_not_notified(
    world: World, account: Studio, error: Exception
) -> None:
    sources_raising(account, error)

    assert notified_by_the_daily_run(phase(world, account)) == []
