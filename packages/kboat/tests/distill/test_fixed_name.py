"""A distillation that is the first to write to the day's review under a fixed name."""

from pathlib import Path

import pytest

from kboat.frontmatter import parse_frontmatter
from kboat.schema import review_link

from .test_run import run
from .world import TODAY, Account, World

YESTERDAY = "2026-06-11"
HELD = f"---\ndate: {YESTERDAY}\ndone: false\n---\n\nmine\n"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("KBOAT_LATEST_REVIEW_NAME", "Reviews")
    made = World(tmp_path)
    (made.review.parent / "Reviews.md").write_text(HELD, encoding="utf-8")
    return made


def _names(world: World) -> list[str]:
    return sorted(path.name for path in world.review.parent.iterdir())


def test_it_gives_the_earlier_review_its_date_and_links_the_reading_by_the_day(
    world: World,
) -> None:
    report = run(world, Account())

    assert report["outcome"] == "distilled", report
    assert _names(world) == [f"{YESTERDAY}.md", "Reviews.md"]
    folder = world.review.parent
    assert (folder / f"{YESTERDAY}.md").read_text(encoding="utf-8") == HELD
    text = (folder / "Reviews.md").read_text(encoding="utf-8")
    assert text.startswith(f"---\ndate: {TODAY}\ndone: false\n---\n\n### How paging works\n")
    assert report["review"]["path"] == "Reviews/Reviews.md"
    note = parse_frontmatter(world.note.read_text(encoding="utf-8"))
    assert note["distilled_in"] == review_link(TODAY)


def test_one_that_writes_nothing_renames_nothing(world: World) -> None:
    assert run(world, Account(), dry_run=True)["outcome"] == "dry_run"
    assert _names(world) == ["Reviews.md"]


def test_a_date_that_is_taken_does_not_hold_the_distillation_back(world: World) -> None:
    (world.review.parent / f"{YESTERDAY}.md").write_text("x\n", encoding="utf-8")

    report = run(world, Account())

    assert report["outcome"] == "distilled", report
    assert report["review"]["path"] == f"Reviews/{TODAY}.md"
    assert "### How paging works" in world.review.read_text(encoding="utf-8")
    assert (world.review.parent / "Reviews.md").read_text(encoding="utf-8") == HELD
