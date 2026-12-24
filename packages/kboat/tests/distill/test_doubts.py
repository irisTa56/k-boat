"""Behavior tests for the check of what was written against its sources (`kboat.distill.doubts`)."""

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from kboat.distill.run import distil_book, distil_source

from ..fake_runner import FakeRunner
from .world import (
    ARTICLE,
    ASIN,
    SLUG,
    TEXT,
    TODAY,
    Account,
    FakeJudge,
    World,
    book,
    doubts,
    drawn,
    extraction,
    placed,
    reconciliation,
)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def distil(world: World, judge: FakeJudge, *guides: Path) -> dict[str, Any]:
    return distil_source(
        SLUG,
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        checking=FakeRunner(ARTICLE),
        open_nblm=lambda: contextlib.nullcontext(Account()),
        guides=guides,
    )


def stated(check: dict[str, Any]) -> list[dict[str, str]]:
    """The statements one check was shown."""
    lines = check["prompt"].split("<statements>\n")[1].split("\n</statements>")[0]
    return [json.loads(line) for line in lines.splitlines()]


def corrected() -> dict[str, Any]:
    """The extraction with its first claim put right."""
    first, second = extraction()["concepts"]
    return extraction(
        concepts=[first | {"claims": [drawn("A page table maps some pages.")]}, second]
    )


def test_a_claim_in_doubt_goes_back_to_its_writer_and_what_comes_back_is_written(
    world: World,
) -> None:
    judge = FakeJudge(
        extraction(),
        corrected(),
        reconciliation(),
        doubting=[doubts(("s0", "the article says some"))],
    )
    assert distil(world, judge)["outcome"] == "distilled"
    asked = judge.calls[1]["prompt"]
    assert "A page table maps pages to frames." in asked
    assert "the article says some" in asked
    assert "A huge page" not in asked
    held = world.concept("Page table").read_text(encoding="utf-8")
    assert "A page table maps some pages." in held
    assert "maps pages to frames" not in held


def test_what_nothing_is_doubted_of_is_not_asked_for_again(world: World) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    assert distil(world, judge)["warnings"] == []
    assert (len(judge.calls), len(judge.checks)) == (2, 2)


def test_the_check_is_shown_the_sources_and_each_claim_with_what_it_rests_on(
    world: World, tmp_path: Path
) -> None:
    guide = tmp_path / "guide.md"
    guide.write_text("Say it plainly.\n", encoding="utf-8")
    judge = FakeJudge(extraction(), reconciliation())
    distil(world, judge, guide)
    told = judge.checks[0]
    assert TEXT in told["prompt"]
    assert "Huge pages cut cache misses.\n</dialogue>" in told["prompt"]
    assert "Reader: Why four?\nModel: Because of history." in told["prompt"]
    assert [(s["about"], s["from"], s["text"]) for s in stated(told)] == [
        ("Page table", "article", "A page table maps pages to frames."),
        ("Huge page", "article", "A huge page is larger than four KiB."),
        ("Huge page", "dialogue", "Huge pages cut cache misses."),
    ]
    # What the writer was told would have it judge by more than the sources.
    whole = told["system_prompt"] + told["prompt"]
    for kept_back in ("Say it plainly.", "An account of paging.", "How a kernel pages memory."):
        assert kept_back not in whole


def test_the_example_of_a_claim_is_checked_with_it(world: World) -> None:
    coded = drawn("The kernel maps them.", code="map(page)")
    concepts = [{"name": "Page table", "claims": [coded]}]
    placing = reconciliation(notes=[placed("Page table", "append", ["c1"])])
    judge = FakeJudge(extraction(concepts=concepts), placing)
    distil(world, judge)
    assert [s["text"] for s in stated(judge.checks[0])] == ["The kernel maps them.\nmap(page)"]


def test_the_openings_and_the_summary_are_checked_once_the_claims_are_placed(
    world: World,
) -> None:
    put_right = reconciliation(summary=[{"text": "Some pages map.", "dialogue": False}])
    judge = FakeJudge(
        extraction(),
        reconciliation(),
        put_right,
        doubting=[doubts(), doubts(("s1", "the article says some"))],
    )
    assert distil(world, judge)["outcome"] == "distilled"
    assert [(s["kind"], s["about"], s["from"], s["text"]) for s in stated(judge.checks[1])] == [
        ("opening", "Huge page", "article", "Huge page is a kind of page."),
        ("summary", "", "article", "Pages map to frames."),
        ("summary", "", "dialogue", "The reader asked why four."),
    ]
    assert "the article says some" in judge.calls[2]["prompt"]
    review = world.review.read_text(encoding="utf-8")
    assert "Some pages map." in review
    assert "Pages map to frames." not in review


def test_a_rewritten_opening_is_checked_against_the_note_it_is_of_too(world: World) -> None:
    revised = placed("Page table", "append", ["c1"], opening="A page table is a map.")
    created = reconciliation()["notes"][1]
    judge = FakeJudge(extraction(), reconciliation(notes=[revised, created]))
    distil(world, judge)
    prompt = judge.checks[1]["prompt"]
    assert '<existing_note title="Page table">' in prompt
    assert "Page table is a thing." in prompt
    # The claims were checked before any note was given.
    assert "<existing_note" not in judge.checks[0]["prompt"]


def test_a_note_whose_opening_stays_is_not_shown_to_the_check(world: World) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    distil(world, judge)
    assert "<existing_note" not in judge.checks[1]["prompt"]


@pytest.mark.parametrize("step", ["drawn", "placed"])
def test_a_check_that_fails_holds_nothing_back_and_is_told(world: World, step: str) -> None:
    failing = ["overloaded"] if step == "drawn" else [doubts(), "overloaded"]
    report = distil(world, FakeJudge(extraction(), reconciliation(), doubting=failing))
    assert report["outcome"] == "distilled"
    (warning,) = report["warnings"]
    assert "not checked" in warning and "overloaded" in warning


def test_the_log_says_of_each_doubt_whether_the_words_were_kept(world: World) -> None:
    judge = FakeJudge(
        extraction(),
        corrected(),
        reconciliation(),
        doubting=[doubts(("s0", "it says some"), ("s1", "it gives no size"))],
    )
    record = next(c for c in distil(world, judge)["calls"] if c["purpose"] == "check_drawn")
    assert [(d["statement"], d["why"], d["kept"]) for d in record["doubts"]] == [
        ("A page table maps pages to frames.", "it says some", False),
        ("A huge page is larger than four KiB.", "it gives no size", True),
    ]


def test_words_now_laid_to_a_dialogue_are_not_told_as_kept(world: World) -> None:
    moved = [
        {"text": "Pages map to frames.", "dialogue": True},
        {"text": "The reader asked why four.", "dialogue": True},
    ]
    judge = FakeJudge(
        extraction(),
        reconciliation(),
        reconciliation(summary=moved),
        doubting=[doubts(), doubts(("s1", "only the dialogue says so"))],
    )
    record = next(c for c in distil(world, judge)["calls"] if c["purpose"] == "check_placed")
    assert [d["kept"] for d in record["doubts"]] == [False]


def test_a_doubt_that_names_no_statement_is_told(world: World) -> None:
    judge = FakeJudge(extraction(), reconciliation(), doubting=[doubts(("s9", "which one?"))])
    report = distil(world, judge)
    assert report["outcome"] == "distilled"
    assert "s9" in report["warnings"][0]


def test_an_answer_to_the_doubts_that_breaks_a_rule_goes_back_with_the_rule(world: World) -> None:
    dropped = reconciliation(notes=reconciliation()["notes"][:1])
    judge = FakeJudge(
        extraction(),
        reconciliation(),
        dropped,
        reconciliation(),
        doubting=[doubts(), doubts(("s0", "not said"))],
    )
    assert distil(world, judge)["outcome"] == "distilled"
    assert "<problems>" in judge.calls[3]["prompt"]


def test_a_reading_with_no_claim_drawn_has_none_checked(world: World) -> None:
    said = reconciliation(notes=[], related=[])
    judge = FakeJudge(extraction(concepts=[]), said)
    distil(world, judge)
    assert [s["kind"] for s in stated(judge.checks[0])] == ["summary", "summary"]


def test_the_check_of_a_book_is_told_how_its_note_is_read(world: World) -> None:
    world.book.write_text(book(), encoding="utf-8")
    judge = FakeJudge(extraction(), reconciliation())
    distil_book(ASIN, vault=world.vault, knowledge=world.base, today=TODAY, judging=judge)
    assert all("This reading is a book." in c["system_prompt"] for c in judge.checks)
    other = FakeJudge(extraction(), reconciliation())
    distil(world, other)
    assert not any("This reading is a book." in c["system_prompt"] for c in other.checks)
