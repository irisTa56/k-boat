"""Behavior tests for the distillation of one Kindle book (`kboat.distill.run`)."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from kboat.distill.run import UnknownSourceError, distil_book
from kboat.frontmatter import parse_frontmatter
from kboat.lock import vault_lock
from kboat.model_call import RunOutput

from ..fake_runner import FakeRunner
from .test_deferred import kinds, made
from .world import ASIN, TODAY, World, book, drawn, extraction, reconciliation


@pytest.fixture
def world(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.book.write_text(book(), encoding="utf-8")
    return world


def run(world: World, judge: FakeRunner | None = None, *, dry_run: bool = False) -> dict[str, Any]:
    return distil_book(
        ASIN,
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge or FakeRunner(extraction(), reconciliation()),
        dry_run=dry_run,
    )


def test_a_ripe_book_is_distilled_from_its_own_note(world: World) -> None:
    before = world.book.read_text(encoding="utf-8")
    report = run(world)

    assert (report["outcome"], report["reason"]) == ("distilled", None), report
    assert (report["slug"], report["title"], report["url"]) == (ASIN, "A book of pages", None)
    assert report["notebook"] is None
    assert f"- [source] A book of pages — ASIN:{ASIN}\n" in world.concept("Huge page").read_text(
        encoding="utf-8"
    )
    review = world.review.read_text(encoding="utf-8")
    assert f"### A book of pages\n\nSource: ASIN:{ASIN}\n" in review
    after = world.book.read_text(encoding="utf-8")
    assert after == before.replace("distilled_date:", f"distilled_date: {TODAY}")


def test_the_model_is_told_whose_words_a_books_note_holds(world: World) -> None:
    judge = FakeRunner(extraction(), reconciliation())
    run(world, judge)
    for call in judge.calls:
        assert "comments of the reader's own" in call["system_prompt"]
        assert "> Pages are four kibibytes.\n\nWhy not larger?" in call["prompt"]
        assert "added_date" not in call["prompt"]


@pytest.mark.parametrize("body", ["", "\n \n", "![[cover.png]]\n\n![a page](p1.png)\n"])
def test_a_book_with_no_text_waits_for_some(world: World, body: str) -> None:
    held = book(body)
    world.book.write_text(held, encoding="utf-8")
    report = run(world, FakeRunner())
    assert (report["outcome"], report["calls"]) == ("not_distilled", [])
    assert "no text" in report["reason"]
    assert world.book.read_text(encoding="utf-8") == held


@pytest.mark.parametrize("fields", [{"distill": "false"}, {"distilled_date": "2026-06-01"}])
def test_a_book_that_is_not_ripe_is_taken_only_by_a_dry_run(
    world: World, fields: dict[str, str]
) -> None:
    world.book.write_text(book(**fields), encoding="utf-8")
    before = world.snapshot()
    refused = run(world, FakeRunner())
    assert (refused["outcome"], "not ripe" in refused["reason"]) == ("not_distilled", True)
    assert run(world, dry_run=True)["outcome"] == "dry_run"
    assert world.snapshot() == before


def test_a_book_whose_note_names_a_key_twice_is_left(world: World) -> None:
    text = book().replace("tags: []", "tags: []\ntags: []")
    world.book.write_text(text, encoding="utf-8")
    report = run(world, FakeRunner())
    assert (report["outcome"], "twice: tags" in report["reason"]) == ("not_distilled", True)


def test_an_asin_no_note_stands_at_is_unknown(world: World) -> None:
    world.book.unlink()
    with pytest.raises(UnknownSourceError):
        run(world, FakeRunner())


def test_a_books_folder_that_cannot_be_read_is_not_an_absent_book(world: World) -> None:
    shutil.rmtree(world.book.parent)
    report = run(world, FakeRunner())
    assert report["outcome"] == "not_distilled"
    assert "Kindles could not be read" in report["reason"]


def test_a_book_past_the_cap_is_put_off_and_keeps_no_date(world: World) -> None:
    report = run(world, FakeRunner(kinds(6), reconciliation(notes=made(*range(6)), related=[])))
    assert report["outcome"] == "deferred", report
    held = parse_frontmatter(world.book.read_text(encoding="utf-8"))
    assert held["distilled_date"] is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Why not larger?\n", "Why not larger?\n\n> A translation cache holds mappings.\n"),
        ("distill: true", "distill: false"),
    ],
    ids=["passage added", "distill unticked"],
)
def test_a_book_edited_while_it_is_judged_gets_no_date(world: World, old: str, new: str) -> None:
    edited = world.book.read_text(encoding="utf-8").replace(old, new)

    class Editing(FakeRunner):
        def run(self, **kw: Any) -> RunOutput:
            # During the last call, after all the model reads of the note has been taken.
            if len(self.answers) == 1:
                world.book.write_text(edited, encoding="utf-8")
            return super().run(**kw)

    report = run(world, Editing(extraction(), reconciliation()))

    after = world.book.read_text(encoding="utf-8")
    assert parse_frontmatter(after)["distilled_date"] is None, report
    assert after == edited
    assert report["outcome"] != "distilled"
    assert report["reason"]


def test_a_claim_only_the_readers_comment_makes_is_a_dialogues(world: World) -> None:
    comment = drawn("Larger pages waste memory.", grounding="dialogue", dialogue="as_stated")
    said = extraction()
    said["concepts"][1]["claims"][1] = comment | {"gist": "waste"}
    run(world, FakeRunner(said, reconciliation()))
    text = world.concept("Huge page").read_text(encoding="utf-8")
    assert "- [mechanism] Larger pages waste memory. #dialogue\n" in text


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_book_is_not_distilled_beside_another_distillation(world: World) -> None:
    before = world.snapshot()
    with vault_lock(world.base):
        report = run(world)
    assert "another distillation is running" in report["reason"]
    assert world.snapshot() == before
