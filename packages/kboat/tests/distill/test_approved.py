"""Notes the reader approved by name, made whatever the cap (`kboat-distill source --create`)."""

from pathlib import Path
from typing import Any

import pytest

from kboat.frontmatter import parse_frontmatter

from ..fake_runner import FakeRunner
from .test_run import run
from .world import Account, World, drawn, extraction, placed, reconciliation


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def account() -> Account:
    return Account()


def kinds(count: int) -> dict[str, Any]:
    """An answer drawing one claim of each of `count` concepts."""
    return extraction(
        concepts=[
            {"name": f"Kind {n}", "claims": [drawn(f"Kind {n} is a page.")]} for n in range(count)
        ]
    )


def made(*numbers: int) -> list[dict[str, Any]]:
    return [placed(f"Kind {n}", "create", [f"c{n + 1}"], added=f"kind {n}") for n in numbers]


def test_an_approved_note_is_made_beyond_the_cap(world: World, account: Account) -> None:
    answer = reconciliation(notes=made(*range(7)), related=[])
    report = run(world, account, kinds(7), answer, approved=("Kind 6",))
    assert report["deferred"] == [{"title": "Kind 5", "about": "kind 5"}]
    assert world.concept("Kind 4").exists()
    assert world.concept("Kind 6").exists()


def test_what_the_cap_put_off_is_made_the_same_day_once_approved(
    world: World, account: Account
) -> None:
    run(world, account, kinds(6), reconciliation(notes=made(*range(6)), related=[]))
    assert not world.concept("Kind 5").exists()

    # The notes this source fed are shown in the order of their names, one claim each.
    repeated = [{"claim": f"c{n + 1}", "line": f"n{n + 1}", "phrase": f"k{n}"} for n in range(5)]
    answer = reconciliation(notes=made(5), repeated=repeated, related=[])
    report = run(world, account, kinds(6), answer, approved=("Kind 5",))

    assert report["outcome"] == "distilled", report
    assert [c["title"] for c in report["created"]] == ["Kind 5"]
    assert account.deleted == ["nb"]
    assert parse_frontmatter(world.note.read_text(encoding="utf-8"))["distilled_date"]
    # A second section in the day's review is what was asked for, and no anomaly.
    assert report["warnings"] == []


def test_both_judgments_are_told_what_was_approved(world: World, account: Account) -> None:
    judge = FakeRunner(extraction(), reconciliation())
    run(world, account, judge=judge, approved=("Huge page",))
    assert ["<approved>\nHuge page\n</approved>" in c["prompt"] for c in judge.calls] == [True] * 2


def test_an_answer_without_the_approved_note_goes_back(world: World, account: Account) -> None:
    undrawn = extraction(concepts=extraction()["concepts"][:1])
    held_back = reconciliation(
        notes=[reconciliation()["notes"][0]], left=[{"claims": ["c2", "c3"], "phrase": "pages"}]
    )
    judge = FakeRunner(undrawn, extraction(), held_back, reconciliation())
    report = run(world, account, judge=judge, approved=("Huge page",))
    assert report["outcome"] == "distilled"
    for call in (judge.calls[1], judge.calls[3]):
        assert "'Huge page'" in call["prompt"].split("<problems>")[1]


def test_an_approved_title_the_base_holds_already_asks_for_nothing(
    world: World, account: Account
) -> None:
    judge = FakeRunner(extraction(), reconciliation())
    report = run(world, account, judge=judge, approved=("page table",))
    assert (report["outcome"], len(judge.calls)) == ("distilled", 2)
