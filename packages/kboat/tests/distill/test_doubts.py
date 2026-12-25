"""Behavior tests for the check of what was written against its sources (`kboat.distill.doubts`)."""

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from kboat.concept.note import Claim
from kboat.distill.judging import CREATE_CAP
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
    page_note,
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
        doubting=judge,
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
    assert "words of s0" in asked
    assert "the article says some" in asked
    assert "A huge page" not in asked
    held = world.concept("Page table").read_text(encoding="utf-8")
    assert "A page table maps some pages." in held
    assert "maps pages to frames" not in held
    # What came back was not checked again: one check of the claims, one of the prose.
    assert (len(judge.calls), len(judge.checks)) == (3, 2)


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
    assert (len(judge.calls), len(judge.checks)) == (3, 2)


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


def test_the_opening_of_a_new_note_of_a_dialogues_claims_alone_rests_on_the_dialogue(
    world: World,
) -> None:
    # c3 is the dialogue's claim, and the only one the new note takes.
    notes = [placed("Page table", "append", ["c1", "c2"]), placed("Huge page", "create", ["c3"])]
    judge = FakeJudge(extraction(), reconciliation(notes=notes))

    assert distil(world, judge)["outcome"] == "distilled"
    shown = [(s["about"], s["from"]) for s in stated(judge.checks[1]) if s["kind"] == "opening"]
    assert shown == [("Huge page", "dialogue")]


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


@pytest.mark.parametrize("step", ["drawn", "placed"])
def test_a_reading_whose_writer_does_not_answer_the_doubts_is_left_ripe(
    world: World, step: str
) -> None:
    account, before = Account(), world.snapshot()
    answers = [extraction(), "overloaded"]
    doubting = [doubts(("s0", "not said"))]
    if step == "placed":
        answers.insert(1, reconciliation())
        doubting.insert(0, doubts())
    judge = FakeJudge(*answers, doubting=doubting)
    report = distil_source(
        SLUG,
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(ARTICLE),
        open_nblm=lambda: contextlib.nullcontext(account),
    )
    assert report["outcome"] == "not_distilled"
    assert "overloaded" in report["reason"]
    assert (world.snapshot(), account.deleted) == (before, [])
    record = next(c for c in report["calls"] if c["purpose"] == f"check_{step}")
    assert [d["kept"] for d in record["doubts"]] == [None]


def test_a_doubt_that_names_no_statement_is_told(world: World) -> None:
    judge = FakeJudge(extraction(), reconciliation(), doubting=[doubts(("s9", "which one?"))])
    report = distil(world, judge)
    assert report["outcome"] == "distilled"
    assert "s9" in report["warnings"][0]


def test_a_doubt_that_names_no_statement_is_refused_on_the_checks_own_record(world: World) -> None:
    judge = FakeJudge(extraction(), reconciliation(), doubting=[doubts(("s9", "nothing"))])
    calls = distil(world, judge)["calls"]
    refused = {c["purpose"]: c["refused"] for c in calls if "refused" in c}
    # Not `why`, which quotes the article: the `answer` beside it holds that.
    assert refused == {"check_drawn": ["a doubt names no statement: 's9'"]}


def test_an_answer_to_the_doubts_that_is_refused_leaves_the_check_unmarked(world: World) -> None:
    broken = corrected() | {"related": ["No such note"]}
    judge = FakeJudge(
        extraction(), broken, corrected(), reconciliation(), doubting=[doubts(("s0", "some"))]
    )
    calls = distil(world, judge)["calls"]
    assert [(c["purpose"], "refused" in c) for c in calls[1:5]] == [
        ("extract", False),
        ("check_drawn", False),
        ("extract", True),
        ("extract", False),
    ]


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


def test_an_answer_to_the_doubts_that_doubles_a_note_is_given_that_note(world: World) -> None:
    world.concept("Large page").write_text(page_note("Large page"), encoding="utf-8")
    append, create = reconciliation()["notes"]
    judge = FakeJudge(
        extraction(),
        reconciliation(),
        reconciliation(notes=[append, create | {"title": "large page"}]),
        reconciliation(),
        doubting=[doubts(), doubts(("s0", "not said"))],
    )
    assert distil(world, judge)["outcome"] == "distilled"
    assert '<note title="Large page">' not in judge.calls[2]["prompt"]
    assert '<note title="Large page">' in judge.calls[3]["prompt"]


def test_a_reading_with_no_claim_drawn_has_none_checked(world: World) -> None:
    said = reconciliation(notes=[], related=[])
    judge = FakeJudge(extraction(concepts=[]), said)
    distil(world, judge)
    assert [s["kind"] for s in stated(judge.checks[0])] == ["summary", "summary"]


def test_the_check_of_a_book_is_told_how_its_note_is_read(world: World) -> None:
    world.book.write_text(book(), encoding="utf-8")
    judge = FakeJudge(extraction(), reconciliation())
    distil_book(
        ASIN,
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        doubting=judge,
    )
    assert all("This reading is a book." in c["system_prompt"] for c in judge.checks)
    other = FakeJudge(extraction(), reconciliation())
    distil(world, other)
    assert not any("This reading is a book." in c["system_prompt"] for c in other.checks)


def test_a_correction_of_a_dialogues_claim_is_not_checked_against_the_dialogue(
    world: World,
) -> None:
    def from_dialogue(text: str, how: str) -> dict[str, Any]:
        return drawn(text, grounding="dialogue", dialogue=how, gist="said of misses")

    claims = [
        from_dialogue("Huge pages cut translation cache misses.", "corrected"),
        from_dialogue("Huge pages cut cache misses.", "as_stated"),
        drawn("A translation cache holds recent mappings.", dialogue="corrected", gist="recent"),
        drawn("A page table maps pages to frames."),
    ]
    concepts = [{"name": "Page table", "claims": claims}]
    placing = reconciliation(notes=[placed("Page table", "append", ["c1", "c2", "c3", "c4"])])
    judge = FakeJudge(extraction(concepts=concepts), placing)

    assert distil(world, judge)["outcome"] == "distilled"
    shown = [(s["from"], s["text"]) for s in stated(judge.checks[0])]
    assert ("dialogue", "Huge pages cut cache misses.") in shown
    assert ("article", "A translation cache holds recent mappings.") in shown
    assert ("article", "A page table maps pages to frames.") in shown
    assert ("dialogue", "Huge pages cut translation cache misses.") not in shown
    # The article states the other correction, which `<corrections>` would say it does not.
    given = judge.checks[1]["prompt"].split("<corrections>\n")[1].split("\n</corrections>")[0]
    assert given == "Huge pages cut translation cache misses."


def test_what_put_a_dialogue_right_is_given_to_the_check_of_what_restates_it(world: World) -> None:
    put_right = drawn(
        "Huge pages cut translation cache misses.",
        grounding="dialogue",
        dialogue="corrected",
        gist="which cache",
    )
    first, second = extraction()["concepts"]
    concepts = [first, second | {"claims": [second["claims"][0], put_right]}]
    judge = FakeJudge(extraction(concepts=concepts), reconciliation())
    distil(world, judge)
    given = judge.checks[1]["prompt"].split("<corrections>\n")[1].split("\n</corrections>")[0]
    assert given == "Huge pages cut translation cache misses."


def test_a_check_with_nothing_put_right_is_told_of_no_correction(world: World) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    distil(world, judge)
    assert not any("correction" in check["prompt"] for check in judge.checks)


def openings_checked(judge: FakeJudge) -> list[str]:
    """The notes whose opening the check of the placed claims was shown."""
    return [s["about"] for s in stated(judge.checks[1]) if s["kind"] == "opening"]


def test_the_opening_of_a_new_note_past_the_cap_is_not_checked(world: World) -> None:
    names = [f"Kind {n}" for n in range(CREATE_CAP + 1)]
    concepts = [{"name": n, "claims": [drawn(f"{n} is a page.")]} for n in names]
    notes = [placed(n, "create", [f"c{i}"], added=n) for i, n in enumerate(names, 1)]
    judge = FakeJudge(extraction(concepts=concepts), reconciliation(notes=notes))

    assert distil(world, judge)["outcome"] == "deferred"
    assert openings_checked(judge) == names[:CREATE_CAP]


REVISING = placed("Page table", "append", ["c1"], opening="A rewritten account of the table.")
CREATING = placed("Huge page", "create", ["c2", "c3"])


def revising_in_vain(world: World, why: str) -> FakeJudge:
    """A run in which the rewritten opening of `Page table` is not to be written, for `why`."""
    answer: dict[str, Any] = {"notes": [REVISING, CREATING]}
    if why == "a dialogue's claim only":
        answer = {"notes": [REVISING | {"claims": ["c3"]}, CREATING | {"claims": ["c1", "c2"]}]}
    elif why == "no claim":
        repeated = [{"claim": "c1", "line": "n1", "phrase": "the mapping"}]
        answer = {"notes": [REVISING | {"claims": []}, CREATING], "repeated": repeated}
    else:
        path = world.concept("Page table")
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("What Page table is.", "- a\n- b"), encoding="utf-8")
    # The second answer is for a run that sends the first one back.
    kept = [n | {"opening": ""} if n["action"] == "append" else n for n in answer["notes"]]
    again = reconciliation(**answer | {"notes": kept})
    return FakeJudge(extraction(), reconciliation(**answer), again)


IN_VAIN = ["a dialogue's claim only", "no claim", "an opening not prose alone"]


@pytest.mark.parametrize("why", IN_VAIN)
def test_a_rewritten_opening_that_will_not_be_written_is_not_checked(
    world: World, why: str
) -> None:
    judge = revising_in_vain(world, why)
    assert distil(world, judge)["outcome"] == "distilled"
    assert openings_checked(judge) == ["Huge page"]


@pytest.mark.parametrize("why", IN_VAIN)
def test_a_note_whose_rewritten_opening_will_not_be_written_is_not_shown_to_the_check(
    world: World, why: str
) -> None:
    judge = revising_in_vain(world, why)
    assert distil(world, judge)["outcome"] == "distilled"
    assert "<existing_note" not in judge.checks[1]["prompt"]


def test_a_dialogues_claim_of_an_existing_note_is_not_shown_to_the_check(world: World) -> None:
    held = [
        Claim("definition", "A table is walked by level.", grounded=True, code="walk(level)"),
        Claim(
            "mechanism",
            "A walk is cached by the hardware.",
            grounded=False,
            code="probe(cache)\n\nfill(cache)",
        ),
        Claim("mechanism", "An entry holds a frame number.", grounded=True),
    ]
    world.concept("Page table").write_text(page_note("Page table", *held), encoding="utf-8")
    revised = placed("Page table", "append", ["c1"], opening="A page table is a map.")
    created = reconciliation()["notes"][1]
    judge = FakeJudge(extraction(), reconciliation(notes=[revised, created]))

    assert distil(world, judge)["outcome"] == "distilled"
    prompt = judge.checks[1]["prompt"]
    for kept in (
        "What Page table is.",
        "A table is walked by level.",
        "walk(level)",
        "An entry holds a frame number.",
    ):
        assert kept in prompt
    for left_out in ("A walk is cached by the hardware.", "probe(cache)", "fill(cache)"):
        assert left_out not in prompt


def test_words_kept_under_another_mark_of_the_dialogue_are_told_as_kept(world: World) -> None:
    first, second = extraction()["concepts"]
    larger, misses = second["claims"]
    marked = misses | {"dialogue": "corrected"}
    judge = FakeJudge(
        extraction(),
        extraction(concepts=[first, second | {"claims": [larger, marked]}]),
        reconciliation(),
        doubting=[doubts(("s2", "only the dialogue says so"))],
    )

    report = distil(world, judge)
    assert report["outcome"] == "distilled"
    assert "Huge pages cut cache misses. #dialogue" in world.concept("Huge page").read_text(
        encoding="utf-8"
    )
    record = next(c for c in report["calls"] if c["purpose"] == "check_drawn")
    assert [(d["statement"], d["kept"]) for d in record["doubts"]] == [
        ("Huge pages cut cache misses.", True)
    ]
