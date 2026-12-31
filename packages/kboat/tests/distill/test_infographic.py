"""Behavior tests for the infographic a distillation brings into the vault."""

from collections.abc import Callable
from pathlib import Path

import pytest

from .test_run import Judge, run
from .world import SLUG, URL, Account, World, extraction, reconciliation

EMBED = f"Source: {URL}\n\n> [!info]- Infographic\n> ![[{SLUG}.png]]\n\n#### Basic Memory Report\n"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def account() -> Account:
    account = Account()
    account.picture = b"image"
    return account


def saved(world: World) -> Path:
    return world.vault / "Infographics" / f"{SLUG}.png"


def test_the_review_shows_the_infographic_folded(world: World, account: Account) -> None:
    run(world, account)
    assert saved(world).read_bytes() == b"image"
    assert EMBED in world.review.read_text(encoding="utf-8")


def test_a_notebook_without_one_is_distilled_with_no_word_of_it(
    world: World, account: Account
) -> None:
    account.picture = None
    report = run(world, account)
    assert (report["outcome"], report["warnings"]) == ("distilled", [])
    assert "Infographic" not in world.review.read_text(encoding="utf-8")
    assert not saved(world).exists()


def _refused(world: World, account: Account) -> None:
    account.failing.add("infographic")


def _cookies_missing(world: World, account: Account) -> None:
    account.failing.add("infographic cookies")


def _no_folder(world: World, account: Account) -> None:
    saved(world).parent.rmdir()


@pytest.mark.parametrize("change", [_refused, _cookies_missing, _no_folder])
def test_an_infographic_that_cannot_be_had_holds_nothing_back_and_is_told(
    world: World,
    account: Account,
    change: Callable[[World, Account], None],
) -> None:
    change(world, account)

    report = run(world, account)

    assert report["outcome"] == "distilled"
    [warning] = report["warnings"]
    assert "infographic" in warning
    assert "Infographic" not in world.review.read_text(encoding="utf-8")
    # Nor is a folder the vault lacks made for it.
    assert not saved(world).exists()


def test_an_infographic_finished_while_the_model_judges_is_saved(
    world: World, account: Account
) -> None:
    # Still being made when the distillation starts.
    account.failing.add("infographic")
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: account.failing.discard("infographic"),
    )

    report = run(world, account, judge=judge)

    assert report["outcome"] == "distilled", report
    assert saved(world).exists(), report["warnings"]
    assert saved(world).read_bytes() == b"image"
    assert EMBED in world.review.read_text(encoding="utf-8")


def test_a_dry_run_saves_none(world: World, account: Account) -> None:
    run(world, account, dry_run=True)
    assert not saved(world).exists()
