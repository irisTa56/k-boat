"""Behavior tests for the distillation of one source (`kboat.distill.run`)."""

import contextlib
import re
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from notebooklm import exceptions

from kboat.concept.note import Claim
from kboat.distill.run import UnknownSourceError, distil_source
from kboat.frontmatter import parse_frontmatter
from kboat.judgement import UNTRUSTED
from kboat.lock import vault_lock
from kboat.model_call import RunOutput
from kboat.nblm import Held, NotebookLM, NotebookLMUnavailableError, Output
from kboat.write import upsert

from ..fake_runner import FakeRunner
from .world import (
    ARTICLE,
    SENTENCE,
    SLUG,
    TODAY,
    URL,
    Account,
    FakeJudge,
    World,
    drawn,
    extraction,
    kinds,
    made,
    page_note,
    placed,
    reconciliation,
    source,
)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def account() -> Account:
    return Account()


class Judge(FakeJudge):
    """A model during whose second step something else happens."""

    def __init__(self, *answers: dict[str, Any] | str, meanwhile: Callable[[], object]) -> None:
        super().__init__(*answers)
        self.meanwhile = meanwhile

    def run(self, **kw: Any) -> RunOutput:
        if len(self.calls) == 1 and "conversation" in kw:
            self.meanwhile()
        return super().run(**kw)


def run(
    world: World,
    account: Account,
    *judged: dict[str, Any] | str,
    dry_run: bool = False,
    today: str = TODAY,
    checked: tuple[dict[str, Any] | str, ...] = (ARTICLE,),
    judge: FakeJudge | None = None,
) -> dict[str, Any]:
    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        yield account

    judge = judge or FakeJudge(*(judged or (extraction(), reconciliation())))
    return distil_source(
        SLUG,
        vault=world.vault,
        knowledge=world.base,
        today=today,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(*checked),
        open_nblm=opened,
        dry_run=dry_run,
    )


def fields(world: World) -> dict[str, Any]:
    return parse_frontmatter(world.note.read_text(encoding="utf-8"))


def test_a_ripe_source_is_distilled_into_the_base_and_its_notebook_discarded(
    world: World, account: Account
) -> None:
    report = run(world, account)

    assert report["outcome"] == "distilled", report
    assert world.concept("Page table").read_text(encoding="utf-8").split("## Observations")[1] == (
        f"""

### What a table is

- [definition] Page table is a thing. #grounded
- [source] An older article — <https://example.com/older>

### What the kernel maps

- [mechanism] A page table maps pages to frames. #grounded
- [source] How paging works — <{URL}>

## Relations
"""
    )
    created = world.concept("Huge page").read_text(encoding="utf-8")
    assert created.endswith(
        f"""
Huge page is a kind of page.

## Observations

- [mechanism] A huge page is larger than four KiB. #grounded
- [mechanism] Huge pages cut cache misses. #dialogue
- [source] How paging works — <{URL}>

## Relations

- part_of [[Page table]]
"""
    )
    assert world.review.read_text(encoding="utf-8") == (
        f"""---
type: review
date: {TODAY}
done: false
---

### How paging works

Source: {URL}

#### Summary

- Pages map to frames.
- The reader asked why four. #dialogue

#### Basic Memory Report

- `created:` Huge page
- `appended-to:` Page table（the mapping）
- `related in KB:` Page table（the same map）
- `kept from dialogue:` fewer misses
- `skipped (dup of):` none

#### To check

- [ ] `summary:` read the points above
- [ ] `uncreated candidate:` memory in general
"""  # noqa: RUF001
    )
    assert fields(world)["distilled_date"] == TODAY
    assert not fields(world).get("notebooklm_id")
    assert account.deleted == ["nb"]


def test_a_source_with_a_quiz_keeps_its_notebook_past_its_distillation(
    world: World, account: Account
) -> None:
    world.note.write_text(source(quiz_id="quiz-1"), encoding="utf-8")
    report = run(world, account)
    assert (report["outcome"], report["notebook"]["state"]) == ("distilled", "retained")
    assert "quiz" in report["notebook"]["reason"]
    assert (fields(world)["quiz_id"], account.deleted) == ("quiz-1", [])


def quiz_failed(world: World, account: Account) -> None:
    account.quizzes = [Output("quiz-1", "failed")]


def quiz_gone(world: World, account: Account) -> None:
    account.quizzes = []


def quiz_dropped(world: World, account: Account) -> None:
    line = "  - [x] drop this quiz and its remaining rounds `quiz-1`"
    review = world.vault / "Reviews" / "2026-06-05.md"
    review.write_text(f"### Quizzes\n\n{line}\n", encoding="utf-8")


def quizzes_unlisted(world: World, account: Account) -> None:
    def refuse(notebook_id: str) -> tuple[Output, ...]:
        raise exceptions.ServerError("unwell")

    account.outputs = refuse


@pytest.mark.parametrize("unanswerable", [quiz_failed, quiz_gone, quiz_dropped, quizzes_unlisted])
def test_a_source_whose_quiz_cannot_be_answered_is_summed_up_in_the_review(
    world: World, account: Account, unanswerable: Callable[[World, Account], None]
) -> None:
    world.note.write_text(source(quiz_id="quiz-1"), encoding="utf-8")
    unanswerable(world, account)
    assert run(world, account)["outcome"] == "distilled"
    assert "#### Summary" in world.review.read_text(encoding="utf-8")


def left_alone(world: World, account: Account, before: dict[str, str]) -> bool:
    return world.snapshot() == before and not account.deleted


def test_a_dry_run_writes_nothing_and_takes_a_source_that_is_not_ripe(
    world: World, account: Account
) -> None:
    world.note.write_text(source(filed_date=TODAY), encoding="utf-8")
    before = world.snapshot()

    report = run(world, account, dry_run=True)

    assert report["outcome"] == "dry_run"
    assert "A page table maps pages" in report["appended"][0]["text"]
    assert report["created"][0]["title"] == "Huge page"
    assert "### How paging works" in report["review"]["text"]
    assert left_alone(world, account, before)


@pytest.mark.parametrize(
    "held", [{"filed_date": TODAY}, {"dismiss": "true"}, {"distilled_date": TODAY}]
)
def test_a_source_that_is_not_ripe_is_not_distilled(
    world: World, account: Account, held: dict[str, str]
) -> None:
    world.note.write_text(source(**held), encoding="utf-8")
    before = world.snapshot()
    report = run(world, account)
    assert (report["outcome"], report["calls"]) == ("not_distilled", [])
    assert "not ripe" in report["reason"]
    assert left_alone(world, account, before)


def test_a_slug_no_note_stands_at_is_refused(world: World, account: Account) -> None:
    world.note.unlink()
    with pytest.raises(UnknownSourceError):
        run(world, account)


def test_a_source_note_that_does_not_parse_is_refused_with_the_reason(
    world: World, account: Account
) -> None:
    world.note.write_text("no frontmatter", encoding="utf-8")
    with pytest.raises(UnknownSourceError, match="frontmatter"):
        run(world, account)


def test_a_base_whose_notes_cannot_be_listed_defers_the_source(
    world: World, account: Account
) -> None:
    world.concept("Page table").unlink()
    (world.base / "concepts").rmdir()
    before = world.snapshot()
    report = run(world, account)
    assert (report["outcome"], report["calls"]) == ("not_distilled", [])
    assert "knowledge base could not be read" in report["reason"]
    assert left_alone(world, account, before)


@pytest.mark.parametrize("call", ["sources", "fulltext page"])
def test_an_original_that_cannot_be_read_defers_the_source(
    world: World, account: Account, call: str
) -> None:
    account.failing.add(call)
    before = world.snapshot()
    report = run(world, account)
    assert report["outcome"] == "not_distilled"
    assert f"{call} refused" in report["reason"]
    assert left_alone(world, account, before)


def test_a_wall_in_place_of_the_article_defers_the_source(world: World, account: Account) -> None:
    wall = {"reason": "a login", "verdict": "wall", "quote": ""}
    before = world.snapshot()
    report = run(world, account, checked=(wall, wall))
    assert "a wall" in report["reason"]
    assert left_alone(world, account, before)


def test_a_notebook_that_lost_its_original_is_told_apart(world: World, account: Account) -> None:
    account.holding["nb"] = account.holding["nb"][1:]
    report = run(world, account)
    assert report["outcome"] == "not_distilled"
    assert report["notebook"]["state"] == "lost"


def test_notebooklm_not_opening_defers_the_source(world: World, account: Account) -> None:
    def shut() -> contextlib.AbstractContextManager[NotebookLM]:
        raise NotebookLMUnavailableError("no login")

    report = distil_source(
        SLUG,
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=FakeJudge(),
        doubting=FakeRunner(),
        checking=FakeRunner(),
        open_nblm=shut,
        dry_run=False,
    )
    assert "no login" in report["reason"]


@pytest.mark.parametrize("call", ["fulltext chat", "history"])
def test_a_dialogue_that_cannot_be_read_defers_the_source(
    world: World, account: Account, call: str
) -> None:
    account.failing.add(call)
    before = world.snapshot()
    report = run(world, account)
    assert report["outcome"] == "not_distilled"
    assert f"{call} refused" in report["reason"]
    assert left_alone(world, account, before)


def test_an_account_notebooklm_does_not_give_is_told_and_the_rest_distilled(
    world: World, account: Account
) -> None:
    account.failing.add("summary")
    report = run(world, account)
    assert report["outcome"] == "distilled"
    assert len(report["warnings"]) == 1


def test_the_model_is_shown_the_reading_and_each_held_claim_under_an_id(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    run(world, account, judge=judge)
    first, second = (call["prompt"] for call in judge.calls)
    for shown in (
        "The kernel maps pages",
        "Huge pages cut",
        "Why four?",
        "An account",
        "Page table",
    ):
        assert shown in first
    assert "- (n1) [definition] Page table is a thing. #grounded" in second


UNPLACED = reconciliation(notes=[placed("Page table", "append", ["c1"])])


def test_an_answer_that_drops_a_claim_goes_back_with_the_reason(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(), UNPLACED, reconciliation())
    report = run(world, account, judge=judge)
    assert report["outcome"] == "distilled"
    assert "not accounted for: ['c2', 'c3']" in judge.calls[2]["prompt"]
    first, second = (c for c in report["calls"] if c["purpose"] == "reconcile")
    assert first["refused"] == ["claims not accounted for: ['c2', 'c3']"]
    assert "refused" not in second


def test_an_answer_never_put_right_leaves_everything_as_it_was(
    world: World, account: Account
) -> None:
    before = world.snapshot()
    report = run(world, account, extraction(), UNPLACED, UNPLACED, UNPLACED)
    assert report["outcome"] == "not_distilled"
    assert "not accounted for" in report["reason"]
    assert left_alone(world, account, before)


def test_a_failed_model_call_leaves_everything_as_it_was(world: World, account: Account) -> None:
    before = world.snapshot()
    report = run(world, account, extraction(), "timed out")
    assert "timed out" in report["reason"]
    assert left_alone(world, account, before)


HUGE = placed("Huge page", "create", ["c2", "c3"])
APPEND = placed("Page table", "append", ["c1"])


@pytest.mark.parametrize(
    ("wrong", "why"),
    [
        ({"notes": [APPEND, HUGE | {"tags": ["mem"]}]}, "neither canonical"),
        ({"notes": [APPEND, HUGE | {"tags": []}]}, "needs a tag"),
        ({"notes": [APPEND, HUGE | {"title": "A/B"}]}, "a character a title"),
        ({"notes": [APPEND, HUGE | {"opening": "A `Vec` or Vec<T>."}]}, "not shown as written"),
        ({"notes": [APPEND | {"heading": "What a table is"}, HUGE]}, "share one text"),
        ({"notes": [APPEND | {"title": "Nowhere"}, HUGE]}, "not one of the notes given"),
        (
            {"notes": [APPEND, HUGE | {"relations": [{"kind": "uses", "target": "Nowhere"}]}]},
            "no other note to link to",
        ),
        ({"notes": [APPEND, HUGE, placed("Page table", "append", [])]}, "listed twice"),
        ({"notes": [APPEND, HUGE | {"claims": ["c1", "c2", "c3"]}]}, "more than once: ['c1']"),
        ({"notes": [APPEND, HUGE | {"claims": ["c2", "c3", "c9"]}]}, "no such claim: ['c9']"),
        ({"summary": []}, "says nothing"),
        ({"summary": [{"text": "a %% b", "dialogue": False}]}, "`;` or `%%`"),
        ({"summary": [{"text": "a ![x](https://e.example/p)", "dialogue": False}]}, "as code"),
        ({"merge_candidates": ["Vec<T>"]}, "not shown as written"),
        ({"related": [{"title": "Nowhere", "phrase": "x"}]}, "`related`"),
        ({"new_tags": [{"tag": "mem", "family": "Memory", "reason": "r"}]}, "already names"),
    ],
)
def test_an_answer_that_breaks_a_rule_goes_back_with_the_rule(
    world: World, account: Account, wrong: dict[str, Any], why: str
) -> None:
    judge = FakeJudge(extraction(), reconciliation(**wrong), reconciliation())
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert why in judge.calls[2]["prompt"].split("<problems>")[1]


@pytest.mark.parametrize(
    ("claim", "why"),
    [
        (drawn("Uses Vec<T>."), "not shown as written"),
        (drawn("From nowhere.", grounding="dialogue"), "neither the article's"),
        (drawn("Said.", grounding="dialogue", dialogue="as_stated"), "no gist"),
    ],
)
def test_a_claim_that_breaks_a_rule_goes_back_with_the_rule(
    world: World, account: Account, claim: dict[str, Any], why: str
) -> None:
    wrong = extraction(concepts=[{"name": "Page table", "claims": [claim]}])
    judge = FakeJudge(wrong, extraction(), reconciliation())
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert why in judge.calls[1]["prompt"].split("<problems>")[1]


def test_a_title_the_first_judgment_missed_is_shown_once_a_note_would_double_it(
    world: World, account: Account
) -> None:
    world.concept("Large page").write_text(page_note("Large page"), encoding="utf-8")
    doubled = reconciliation(notes=[APPEND, HUGE | {"title": "large page"}])
    put_right = reconciliation(
        notes=[APPEND, placed("Large page", "append", ["c2", "c3"], heading="Its size")]
    )
    judge = FakeJudge(extraction(), doubled, put_right)
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert '<note title="Large page">' not in judge.calls[1]["prompt"]
    assert '<note title="Large page">' in judge.calls[2]["prompt"]
    assert '<note title="Page table">' not in judge.calls[2]["prompt"]


def test_a_note_already_given_is_not_given_again_where_a_note_would_double_it(
    world: World, account: Account
) -> None:
    doubled = reconciliation(notes=[APPEND, HUGE | {"title": "page table"}])
    judge = FakeJudge(extraction(), doubled, reconciliation())
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert '<note title="Page table">' in judge.calls[1]["prompt"]
    assert "<note " not in judge.calls[2]["prompt"]


def repeating(line: str = "n1") -> dict[str, Any]:
    return reconciliation(
        notes=[HUGE], repeated=[{"claim": "c1", "line": line, "phrase": "the mapping"}]
    )


def test_a_reading_that_repeats_a_note_leaves_its_provenance_there(
    world: World, account: Account
) -> None:
    report = run(world, account, extraction(), repeating())
    text = world.concept("Page table").read_text(encoding="utf-8")
    assert f"/older>\n- [source] How paging works — <{URL}>\n" in text
    assert "maps pages" not in text
    assert [a["title"] for a in report["appended"]] == ["Page table"]
    review = world.review.read_text(encoding="utf-8")
    assert "- `skipped (dup of):` the mapping\n" in review
    assert "- `appended-to:` Page table — provenance only\n" in review


def test_a_grounded_claim_is_no_repeat_of_one_only_a_dialogue_made(
    world: World, account: Account
) -> None:
    said = Claim("definition", "It maps pages.", grounded=False)
    world.concept("Page table").write_text(page_note("Page table", said), encoding="utf-8")
    judge = FakeJudge(extraction(), repeating(), reconciliation())
    run(world, account, judge=judge)
    assert "only a dialogue's" in judge.calls[2]["prompt"]


def test_a_second_pass_over_what_the_first_wrote_changes_no_concept_note(
    world: World, account: Account
) -> None:
    run(world, account)
    world.note.write_text(source(), encoding="utf-8")
    before = {p: p.read_text(encoding="utf-8") for p in world.base.rglob("*.md")}
    # In the order the notes are shown in: Huge page's two claims, then Page table's two.
    repeated = [
        {"claim": claim, "line": line, "phrase": claim}
        for claim, line in (("c1", "n4"), ("c2", "n1"), ("c3", "n2"))
    ]
    report = run(world, account, extraction(), reconciliation(notes=[], repeated=repeated))
    assert report["outcome"] == "distilled"
    assert (report["created"], report["appended"]) == ([], [])
    assert {p: p.read_text(encoding="utf-8") for p in world.base.rglob("*.md")} == before
    assert report["warnings"] == ["the day's review already held a section of this reading"]


def test_every_concept_drawn_gets_its_note_however_many(world: World, account: Account) -> None:
    notes = made(*range(9))
    notes[0]["relations"] = [{"kind": "uses", "target": "Kind 8"}]
    report = run(world, account, kinds(9), reconciliation(notes=notes, related=[]))
    assert report["outcome"] == "distilled", report
    assert [c["title"] for c in report["created"]] == [f"Kind {n}" for n in range(9)]
    assert "[[Kind 8]]" in world.concept("Kind 0").read_text(encoding="utf-8")
    assert fields(world)["distilled_date"]


@pytest.mark.parametrize("held", ["no folder", "a file for a folder", "no text"])
def test_a_review_that_cannot_be_added_to_stops_the_reading_before_it_is_judged(
    world: World, account: Account, held: str
) -> None:
    if held == "no text":
        world.review.write_bytes(b"\xff\xfe\xff")
    else:
        world.review.parent.rmdir()
    if held == "a file for a folder":
        world.review.parent.touch()
    judge = FakeJudge(extraction(), reconciliation())
    report = run(world, account, judge=judge)
    assert (report["outcome"], judge.calls) == ("not_distilled", [])
    assert "review" in report["reason"].lower()


def test_a_note_changed_while_the_model_judged_is_left_and_the_source_stays_ripe(
    world: World, account: Account
) -> None:
    changed = page_note("Page table", Claim("fact", "A hand's edit.", grounded=True))
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: world.concept("Page table").write_text(changed, encoding="utf-8"),
    )
    report = run(world, account, judge=judge)
    assert report["outcome"] == "left_ripe"
    assert [(n["title"], n["action"]) for n in report["not_made"]] == [("Page table", "append")]
    assert world.concept("Page table").read_text(encoding="utf-8") == changed
    assert world.concept("Huge page").exists()
    assert "Page table — append not made" in world.review.read_text(encoding="utf-8")
    assert not fields(world).get("distilled_date")
    assert not account.deleted


def test_a_provenance_line_that_did_not_land_does_not_hold_the_date_back(
    world: World, account: Account
) -> None:
    judge = Judge(
        extraction(),
        repeating(),
        meanwhile=lambda: world.concept("Page table").write_text(
            page_note("Page table", Claim("fact", "An edit.", grounded=True)), encoding="utf-8"
        ),
    )
    report = run(world, account, judge=judge)
    assert report["outcome"] == "distilled"
    assert [n["action"] for n in report["not_made"]] == ["provenance"]


def test_a_review_that_cannot_be_written_holds_the_date_back(
    world: World, account: Account
) -> None:
    judge = Judge(
        extraction(), reconciliation(), meanwhile=lambda: (world.vault / "Reviews").rmdir()
    )
    report = run(world, account, judge=judge)
    assert report["outcome"] == "left_ripe"
    assert not fields(world).get("distilled_date")
    assert not account.deleted
    assert not (world.vault / "Reviews").exists()


def test_a_date_the_note_refuses_keeps_the_notebook(world: World, account: Account) -> None:
    twice = source().replace("distill: true\n", "distill: true\ndistill: true\n")
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: world.note.write_text(twice, encoding="utf-8"),
    )
    report = run(world, account, judge=judge)
    assert report["outcome"] == "left_ripe"
    assert not account.deleted


def test_what_was_left_out_and_what_may_be_one_concept_are_told(
    world: World, account: Account
) -> None:
    told = reconciliation(
        notes=[HUGE],
        left=[{"claims": ["c1"], "phrase": "mapping in general"}],
        merge_candidates=["Page table and Huge page"],
    )
    run(world, account, extraction(), told)
    assert to_check(world) == [
        "`summary:` read the points above",
        "`uncreated candidate:` mapping in general",
        "`uncreated candidate:` memory in general",
        "`merge candidate:` Page table and Huge page",
    ]


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_vault_another_run_holds_has_nothing_written_anywhere(
    world: World, account: Account
) -> None:
    before = world.snapshot()
    with vault_lock(world.vault):
        report = run(world, account)
    assert report["outcome"] == "not_distilled", report
    assert "vault" in report["reason"]
    assert left_alone(world, account, before)


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_second_distillation_does_not_run_beside_the_first(
    world: World, account: Account
) -> None:
    before = world.snapshot()
    with vault_lock(world.base):
        report = run(world, account)
        assert run(world, account, dry_run=True)["outcome"] == "dry_run"
    assert "another distillation is running" in report["reason"]
    assert left_alone(world, account, before)


def test_the_vault_is_not_held_while_the_model_judges(
    world: World, account: Account, lock_is_held: Callable[[Path], bool]
) -> None:
    held: list[bool] = []
    judge = Judge(
        extraction(), reconciliation(), meanwhile=lambda: held.append(lock_is_held(world.vault))
    )
    run(world, account, judge=judge)
    assert held == [False]


@pytest.mark.parametrize(
    "change",
    [{"keep": "true"}, {"distill": "false"}, {"dismiss": "true"}, {"notebooklm_id": "x"}],
)
def test_what_the_reader_changed_during_the_run_keeps_the_notebook(
    world: World, account: Account, change: dict[str, str]
) -> None:
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: world.note.write_text(source(**change), encoding="utf-8"),
    )
    report = run(world, account, judge=judge)
    assert report["outcome"] == "distilled"
    assert report["notebook"]["state"] == "retained"
    assert not account.deleted
    assert fields(world)["notebooklm_id"]


def test_a_notebook_that_could_not_be_deleted_is_still_named_by_its_note(
    world: World, account: Account
) -> None:
    account.failing.add("delete")
    report = run(world, account)
    assert report["outcome"] == "distilled"
    assert report["notebook"]["state"] == "discard_failed"
    assert fields(world)["notebooklm_id"] == "nb"


def test_an_unforeseen_error_from_the_deletion_is_told_as_a_failed_discard(
    world: World, account: Account
) -> None:
    def broken() -> None:
        raise RuntimeError("the connection fell over")

    account.while_deleting = broken
    report = run(world, account)

    assert report["outcome"] == "distilled", report
    assert fields(world)["distilled_date"] == TODAY
    assert report["notebook"] is not None, report
    assert report["notebook"]["state"] == "discard_failed"
    assert "the connection fell over" in report["notebook"]["reason"]


def test_a_note_unreadable_once_stamped_is_told_as_a_failed_discard(
    world: World, account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stamped_then_shut(*args: Any, **kw: Any) -> Any:
        result = upsert(*args, **kw)
        world.note.chmod(0)
        return result

    monkeypatch.setattr("kboat.distill.run.upsert", stamped_then_shut)
    report = run(world, account)
    world.note.chmod(0o644)

    assert report["outcome"] == "distilled", report
    assert fields(world)["distilled_date"] == TODAY
    assert not account.deleted
    assert report["notebook"] is not None, report
    assert report["notebook"]["state"] == "discard_failed"
    assert "Permission denied" in report["notebook"]["reason"]


def test_a_tag_no_vocabulary_holds_is_added_to_it(world: World, account: Account) -> None:
    new = {"tag": "tlb", "family": "Memory", "reason": "translation caches"}
    run(
        world,
        account,
        extraction(),
        reconciliation(notes=[APPEND, HUGE | {"tags": ["memory", "tlb"]}], new_tags=[new]),
    )
    assert "- memory, paging, tlb\n" in world.vocabulary.read_text(encoding="utf-8")
    assert "- tlb\n" in world.concept("Huge page").read_text(encoding="utf-8")


def test_a_days_second_section_leaves_what_stands_there(world: World, account: Account) -> None:
    held = f"---\ntype: review\ndate: {TODAY}\ndone: false\n---\n\n### Another\n\nSource: x\n"
    world.review.write_text(held, encoding="utf-8")
    report = run(world, account)
    text = world.review.read_text(encoding="utf-8")
    assert text.startswith(held)
    assert text.count("\n### ") == 2
    assert report["warnings"] == []


def test_a_section_added_to_a_review_already_done_puts_it_back_on_the_list(
    world: World, account: Account
) -> None:
    held = f"---\ntype: review\ndate: {TODAY}\ndone: true\nmine: kept\n---\n\nmy own words\n"
    world.review.write_text(held, encoding="utf-8")
    run(world, account)
    text = world.review.read_text(encoding="utf-8")
    assert text.startswith(held.replace("done: true", "done: false"))


@pytest.mark.parametrize(
    "held",
    ["my own words\n", "---\ntype: review\n---\n\nmy own words\n", "---\ndone: true\nno end\n"],
)
def test_a_review_with_no_done_to_set_takes_the_section_all_the_same(
    world: World, account: Account, held: str
) -> None:
    world.review.write_text(held, encoding="utf-8")
    assert run(world, account)["outcome"] == "distilled"
    text = world.review.read_text(encoding="utf-8")
    assert text.startswith(held)
    assert "\n### How paging works\n" in text


def test_a_pages_title_shows_whole_in_the_review(world: World, account: Account) -> None:
    title = "Why #tags and %%notes%% in [x]"
    world.note.write_text(source(title=f'"{title}"'), encoding="utf-8")
    run(world, account)
    text = world.review.read_text(encoding="utf-8")
    assert r"### Why \#tags and %\%notes%\% in \[x]" in text


@pytest.mark.parametrize("dollars", ["$$", "$$$", r"\$$"])
def test_a_pages_title_turns_nothing_of_the_review_into_math(
    world: World, account: Account, dollars: str
) -> None:
    title = f"Why {dollars} wrote-this"
    world.note.write_text(source(title=f"'{title}'"), encoding="utf-8")
    run(world, account)
    text = world.review.read_text(encoding="utf-8")
    assert "wrote-this" in text
    # A dollar is live where an even number of backslashes stands before it.
    assert re.findall(r"(?<!\\)(?:\\\\)*\$\$", text) == []


def test_a_pdf_whose_text_does_not_read_defers_the_source(world: World, account: Account) -> None:
    world.note.write_text(source(source_type="pdf"), encoding="utf-8")
    account.holding["nb"] = [Held("page", "pdf", None, "a.pdf")]
    before = world.snapshot()
    report = run(world, account, checked=({"reason": "noise", "verdict": "garbled"},))
    assert "does not read" in report["reason"]
    assert left_alone(world, account, before)


def test_a_note_this_reading_fed_before_is_shown_though_not_asked_for(
    world: World, account: Account
) -> None:
    ours = Claim("fact", "Huge pages cut cache misses.", grounded=False)
    fed = page_note("Cache misses", ours).replace("https://example.com/older", URL)
    world.concept("Cache misses").write_text(fed, encoding="utf-8")
    again = extraction()
    again["concepts"][1]["claims"][1] |= {"grounding": "grounded"}
    # Its own claim, so a repeat even now that the reading is judged to ground it.
    repeated = [{"claim": "c3", "line": "n1", "phrase": "misses"}]
    answer = reconciliation(notes=[APPEND, HUGE | {"claims": ["c2"]}], repeated=repeated)
    judge = FakeJudge(again, answer)
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert '<note title="Cache misses">' in judge.calls[1]["prompt"]
    assert world.concept("Cache misses").read_text(encoding="utf-8") == fed


def test_an_opening_that_holds_more_than_prose_is_left_and_the_claims_added(
    world: World, account: Account
) -> None:
    path = world.concept("Page table")
    text = path.read_text(encoding="utf-8").replace("What Page table is.", "Kinds:\n\n- a\n- b")
    path.write_text(text, encoding="utf-8")
    report = run(
        world,
        account,
        extraction(),
        reconciliation(notes=[APPEND | {"opening": "A table of pages."}, HUGE]),
    )
    assert report["outcome"] == "distilled"
    assert "was not revised" in report["warnings"][0]
    assert "Kinds:" in path.read_text(encoding="utf-8")
    assert "maps pages to frames" in path.read_text(encoding="utf-8")


def test_a_review_name_a_dangling_link_holds_is_not_written_over(
    world: World, account: Account
) -> None:
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: world.review.symlink_to(world.vault / "nowhere.md"),
    )
    assert run(world, account, judge=judge)["outcome"] == "left_ripe"
    assert world.review.is_symlink()


def to_check(world: World) -> list[str]:
    """What the day's review has an unticked box for."""
    lines = world.review.read_text(encoding="utf-8").splitlines()
    return [line.removeprefix("- [ ] ") for line in lines if line.startswith("- [ ] ")]


def review_items(world: World, label: str) -> list[str]:
    """The items of the last line under `label` in the day's review."""
    head = f"- `{label}:` "
    lines = world.review.read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line.startswith(head)][-1].removeprefix(head).split("; ")


def test_a_summary_of_a_source_with_a_quiz_is_left_out_and_on_that_answers_record(
    world: World, account: Account
) -> None:
    world.note.write_text(source(quiz_id="quiz-1"), encoding="utf-8")
    # Whatever it holds: nobody is to read it.
    said = [{"text": "a %% b", "dialogue": False}]
    judge = FakeJudge(extraction(), reconciliation(summary=said))
    report = run(world, account, judge=judge)
    assert (report["outcome"], report["warnings"]) == ("distilled", [])
    assert "a %% b" not in world.review.read_text(encoding="utf-8")
    assert "a %% b" not in "".join(check["prompt"] for check in judge.checks)
    (record,) = [c for c in report["calls"] if c["purpose"] == "reconcile"]
    assert any("summary" in reason for reason in record["refused"])


def test_a_section_with_nothing_to_check_has_no_part_for_it_and_keeps_the_review_done(
    world: World, account: Account
) -> None:
    world.note.write_text(source(quiz_id="quiz-1"), encoding="utf-8")
    held = f"---\ntype: review\ndate: {TODAY}\ndone: true\n---\n"
    world.review.write_text(held, encoding="utf-8")
    run(world, account, extraction(set_aside=[]), reconciliation(summary=[]))
    text = world.review.read_text(encoding="utf-8")
    assert "### How paging works" in text
    assert "To check" not in text
    assert text.startswith(held)


def above_observations(world: World, title: str) -> str:
    return world.concept(title).read_text(encoding="utf-8").split("## Observations")[0]


REVISING = APPEND | {"opening": "A rewritten account of the table."}


@pytest.mark.parametrize(
    "answer",
    [
        {"notes": [REVISING | {"claims": ["c3"]}, HUGE | {"claims": ["c1", "c2"]}]},
        {
            "notes": [REVISING | {"claims": []}, HUGE],
            "repeated": [{"claim": "c1", "line": "n1", "phrase": "the mapping"}],
        },
    ],
    ids=["a dialogue's claim only", "no claim"],
)
def test_an_opening_is_not_rewritten_without_a_grounded_claim(
    world: World, account: Account, answer: dict[str, Any]
) -> None:
    before = above_observations(world, "Page table")

    # The second answer is for a run that sends the first one back.
    kept = [
        note | {"opening": ""} if note["action"] == "append" else note for note in answer["notes"]
    ]
    again = reconciliation(**answer | {"notes": kept})
    report = run(world, account, extraction(), reconciliation(**answer), again)

    assert report["outcome"] == "distilled", report
    assert above_observations(world, "Page table") == before
    assert "opening revised" not in world.review.read_text(encoding="utf-8")
    # Dropped rather than sent back, so no third turn is taken.
    assert [c.get("refused") for c in report["calls"] if c["purpose"] == "reconcile"] == [
        ["'Page table': `opening` given, though the article grounds no claim added"]
    ]


@pytest.mark.parametrize(
    "opening",
    ["What Page table is.", "\n  What Page table is.  \n"],
    ids=["exact", "whitespace around it"],
)
def test_an_opening_given_as_it_stands_is_not_marked_refused(
    world: World, account: Account, opening: str
) -> None:
    assert opening.strip() in above_observations(world, "Page table")
    kept = APPEND | {"opening": opening, "claims": ["c3"]}
    answer = reconciliation(notes=[kept, HUGE | {"claims": ["c1", "c2"]}])

    report = run(world, account, extraction(), answer)

    assert report["outcome"] == "distilled", report
    (record,) = [c for c in report["calls"] if c["purpose"] == "reconcile"]
    assert "refused" not in record


def test_only_the_first_of_an_openings_paragraphs_is_marked_refused(
    world: World, account: Account
) -> None:
    first = "What Page table is."
    page = world.concept("Page table")
    text = page.read_text(encoding="utf-8")
    page.write_text(text.replace(first, f"{first}\n\nWhere it is kept."), encoding="utf-8")
    before = above_observations(world, "Page table")
    assert f"{first}\n\nWhere it is kept." in before
    cut = APPEND | {"opening": first, "claims": ["c3"]}
    answer = reconciliation(notes=[cut, HUGE | {"claims": ["c1", "c2"]}])

    report = run(world, account, extraction(), answer)

    assert report["outcome"] == "distilled", report
    assert above_observations(world, "Page table") == before
    (record,) = [c for c in report["calls"] if c["purpose"] == "reconcile"]
    assert record.get("refused")


TLB = {"tag": "tlb", "family": "Memory", "reason": "translation caches"}


@pytest.mark.parametrize(
    ("answer", "tag"),
    [
        ({"notes": [APPEND | {"tags": ["memory", "paging"]}, HUGE]}, "paging"),
        ({"new_tags": [TLB]}, "tlb"),
        ({"notes": [APPEND | {"tags": ["tlb"]}, HUGE], "new_tags": [TLB]}, "tlb"),
    ],
    ids=["an append's tag", "a new tag no note gives", "a new tag only an append gives"],
)
def test_a_tag_that_is_written_nowhere_is_marked_refused(
    world: World, account: Account, answer: dict[str, Any], tag: str
) -> None:
    vocabulary = world.vocabulary.read_text(encoding="utf-8")

    report = run(world, account, extraction(), reconciliation(**answer))

    assert report["outcome"] == "distilled", report
    assert report["warnings"] == []
    page = world.concept("Page table").read_text(encoding="utf-8")
    assert parse_frontmatter(page)["tags"] == ["memory"]
    assert world.vocabulary.read_text(encoding="utf-8") == vocabulary
    (record,) = [c for c in report["calls"] if c["purpose"] == "reconcile"]
    assert any(tag in reason for reason in record.get("refused", [])), record


@pytest.mark.parametrize(
    "answer",
    [
        {"notes": [APPEND | {"tags": ["memory"]}, HUGE]},
        {"notes": [APPEND, HUGE | {"tags": ["memory", "tlb"]}], "new_tags": [TLB]},
    ],
    ids=["an append's own tag", "a new tag a new note carries"],
)
def test_a_tag_that_loses_nothing_is_not_marked_refused(
    world: World, account: Account, answer: dict[str, Any]
) -> None:
    report = run(world, account, extraction(), reconciliation(**answer))

    assert report["outcome"] == "distilled", report
    (record,) = [c for c in report["calls"] if c["purpose"] == "reconcile"]
    assert "refused" not in record


@pytest.mark.parametrize(
    "written", ["tags: [memory]", "tags: memory"], ids=["a flow list", "a single scalar"]
)
@pytest.mark.parametrize(
    ("tag", "lacked"),
    [("memory", False), ("paging", True)],
    ids=["its own tag", "a tag it lacks"],
)
def test_an_appends_tag_is_told_by_what_the_note_holds_in_any_form(
    world: World, account: Account, written: str, tag: str, lacked: bool
) -> None:
    page = world.concept("Page table")
    text = page.read_text(encoding="utf-8")
    rewritten = text.replace("tags:\n- memory", written)
    assert rewritten != text
    page.write_text(rewritten, encoding="utf-8")
    answer = reconciliation(notes=[APPEND | {"tags": [tag]}, HUGE])

    report = run(world, account, extraction(), answer)

    assert report["outcome"] == "distilled", report
    (record,) = [c for c in report["calls"] if c["purpose"] == "reconcile"]
    if lacked:
        assert any(tag in reason for reason in record.get("refused", [])), record
    else:
        assert "refused" not in record


def test_the_review_says_which_note_had_its_opening_revised(world: World, account: Account) -> None:
    report = run(world, account, extraction(), reconciliation(notes=[REVISING, HUGE]))

    assert all("refused" not in record for record in report["calls"]), report["calls"]
    assert "A rewritten account" in above_observations(world, "Page table")
    (item,) = review_items(world, "appended-to")
    assert item.startswith("Page table")
    assert item.endswith(" — opening revised")


@pytest.mark.parametrize(
    ("wrong", "matter"),
    [
        ({"notes": [HUGE], "left": [{"claims": ["c1"], "phrase": " "}]}, "left"),
        (
            {"notes": [HUGE], "repeated": [{"claim": "c1", "line": "n1", "phrase": ""}]},
            "repeated",
        ),
        ({"notes": [APPEND | {"added": " "}, HUGE]}, "added"),
    ],
)
def test_an_answer_that_leaves_claims_untold_goes_back_with_the_matter(
    world: World, account: Account, wrong: dict[str, Any], matter: str
) -> None:
    judge = FakeJudge(extraction(), reconciliation(**wrong), reconciliation())
    report = run(world, account, judge=judge)
    assert len(judge.calls) == 3, "the answer was accepted"
    assert matter in judge.calls[2]["prompt"].split("<problems>")[1]
    assert report["outcome"] == "distilled"


@pytest.mark.parametrize("text", ["", " \n\t\n"], ids=["empty", "whitespace"])
def test_a_dialogue_that_comes_back_blank_defers_the_source(
    world: World, account: Account, text: str
) -> None:
    account.texts["chat"] = text
    before = world.snapshot()
    report = run(world, account)
    assert report["outcome"] == "not_distilled", report
    assert left_alone(world, account, before)


def test_a_source_note_removed_while_the_model_judged_is_not_made_anew(
    world: World, account: Account
) -> None:
    judge = Judge(extraction(), reconciliation(), meanwhile=world.note.unlink)
    report = run(world, account, judge=judge)
    assert not world.note.exists()
    assert report["outcome"] != "distilled"
    assert not account.deleted


def test_a_source_note_removed_while_the_notebook_was_deleted_is_not_made_anew(
    world: World, account: Account
) -> None:
    account.while_deleting = world.note.unlink
    report = run(world, account)
    assert not world.note.exists()
    assert report["outcome"] == "distilled"
    assert report["notebook"]["reason"] is not None


def test_the_review_tells_an_earlier_passs_claim_from_another_readings(
    world: World, account: Account
) -> None:
    run(world, account)
    world.note.write_text(source(), encoding="utf-8")
    # n3 is the older article's line; n1 and n2 are what the first pass wrote.
    repeated = [
        {"claim": claim, "line": line, "phrase": claim}
        for claim, line in (("c1", "n3"), ("c2", "n1"), ("c3", "n2"))
    ]

    run(world, account, extraction(), reconciliation(notes=[], repeated=repeated))

    assert review_items(world, "skipped (dup of)") == [
        "c1",
        "c2 — already written by an earlier pass",
        "c3 — already written by an earlier pass",
    ]


def test_an_error_nobody_foresaw_is_reported_with_the_calls_made(
    world: World, account: Account
) -> None:
    def broken() -> None:
        raise OSError("the runner's pipe broke")

    report = run(world, account, judge=Judge(extraction(), reconciliation(), meanwhile=broken))
    assert report["outcome"] == "not_distilled"
    assert report["reason"] == "an unexpected error: OSError: the runner's pipe broke"
    assert [c["purpose"] for c in report["calls"]] == ["article", "extract", "check_drawn"]
    assert not account.deleted


def test_two_new_notes_that_differ_only_in_case_go_back_to_the_model(
    world: World, account: Account
) -> None:
    doubled = [APPEND, HUGE | {"claims": ["c2"]}, placed("huge page", "create", ["c3"])]
    judge = FakeJudge(extraction(), reconciliation(notes=doubled), reconciliation())
    report = run(world, account, judge=judge)
    assert len(judge.calls) == 3, "the answer was accepted"
    assert "huge page" in judge.calls[2]["prompt"].split("<problems>")[1].casefold()
    assert report["outcome"] == "distilled"


def test_what_was_asked_to_be_seen_is_kept_to_a_number(world: World, account: Account) -> None:
    titles = [f"Kind {n}" for n in range(21)]
    for title in titles:
        world.concept(title).write_text(page_note(title), encoding="utf-8")
    judge = FakeJudge(extraction(related=titles), extraction(), reconciliation())
    run(world, account, judge=judge)
    assert "more than 20" in judge.calls[1]["prompt"].split("<problems>")[1]


def test_the_review_tells_a_corrected_claim_and_one_the_article_states_too(
    world: World, account: Account
) -> None:
    said = extraction()
    said["concepts"][0]["claims"][0] |= {"dialogue": "as_stated", "gist": "the article has it"}
    said["concepts"][1]["claims"][1] |= {"dialogue": "corrected", "gist": "fewer, not none"}
    run(world, account, said, reconciliation())
    review = world.review.read_text(encoding="utf-8")
    assert "- `kept from dialogue:` none\n" in review
    assert "`corrected from dialogue:` fewer, not none" in to_check(world)


def test_the_vault_is_held_while_the_note_lets_go_of_its_notebook(
    world: World,
    account: Account,
    monkeypatch: pytest.MonkeyPatch,
    lock_is_held: Callable[[Path], bool],
) -> None:
    held: list[bool] = []

    def watched(*args: Any, **kw: Any) -> Any:
        held.append(lock_is_held(world.vault))
        return upsert(*args, **kw)

    monkeypatch.setattr("kboat.distill.run.upsert", watched)
    run(world, account)
    assert held == [True, True]


def test_a_replay_that_only_adds_a_relation_says_no_claim_was_added(
    world: World, account: Account
) -> None:
    run(world, account)
    world.note.write_text(source(), encoding="utf-8")
    before = world.concept("Page table").read_text(encoding="utf-8")
    # In the order the notes are shown in: Huge page's two claims, then Page table's two.
    repeated = [
        {"claim": claim, "line": line, "phrase": claim}
        for claim, line in (("c1", "n4"), ("c2", "n1"), ("c3", "n2"))
    ]
    link = [{"kind": "related_to", "target": "Huge page"}]
    related = placed("Page table", "append", [], heading="", earlier_heading="", added="")
    answer = reconciliation(notes=[related | {"relations": link}], repeated=repeated)

    report = run(world, account, extraction(), answer)

    assert report["outcome"] == "distilled", report
    after = world.concept("Page table").read_text(encoding="utf-8")
    assert after != before
    assert after.replace("- related_to [[Huge page]]\n", "").rstrip() == before.rstrip()
    assert review_items(world, "appended-to") == ["Page table — no claim added"]


def test_a_note_that_could_not_be_created_holds_the_date_back(
    world: World, account: Account
) -> None:
    taken = page_note("Huge page")
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: world.concept("Huge page").write_text(taken, encoding="utf-8"),
    )
    report = run(world, account, judge=judge)
    assert report["outcome"] == "left_ripe", report
    assert [(n["title"], n["action"]) for n in report["not_made"]] == [("Huge page", "create")]
    assert "Huge page — create not made" in world.review.read_text(encoding="utf-8")
    assert not fields(world).get("distilled_date")
    assert not account.deleted


def test_an_unforeseen_error_writing_a_later_note_still_tells_of_the_note_made(
    world: World, account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any, **kw: Any) -> Any:
        raise RuntimeError("the disk fell over")

    monkeypatch.setattr("kboat.distill.run.rewrite", broken)
    report = run(world, account)

    assert world.concept("Huge page").exists()
    assert [c["title"] for c in report["created"]] == ["Huge page"], report
    assert review_items(world, "created") == ["Huge page"]
    assert [(n["title"], n["action"]) for n in report["not_made"]] == [("Page table", "append")]
    assert "the disk fell over" in report["not_made"][0]["why"]
    assert report["outcome"] == "left_ripe"
    assert not fields(world).get("distilled_date")
    assert not account.deleted


def test_a_source_note_naming_a_key_twice_is_not_distilled(world: World, account: Account) -> None:
    doubled = source().replace("keep: false\n", "keep: false\nkeep: false\n")
    world.note.write_text(doubled, encoding="utf-8")
    before = world.snapshot()
    report = run(world, account)
    assert (report["outcome"], report["calls"]) == ("not_distilled", []), report
    assert "names a key twice: keep" in report["reason"]
    assert left_alone(world, account, before)


def test_two_new_notes_sharing_a_new_tag_are_both_made(world: World, account: Account) -> None:
    new = {"tag": "tlb", "family": "Memory", "reason": "translation caches"}
    notes = [
        APPEND,
        HUGE | {"claims": ["c2"], "tags": ["tlb"]},
        placed("Cache misses", "create", ["c3"], tags=["tlb"]),
    ]
    said = extraction()
    said["concepts"].append(
        {"name": "Cache misses", "claims": [said["concepts"][1]["claims"].pop()]}
    )
    report = run(world, account, said, reconciliation(notes=notes, new_tags=[new]))
    assert report["not_made"] == []
    assert [c["title"] for c in report["created"]] == ["Huge page", "Cache misses"]
    assert "- memory, paging, tlb\n" in world.vocabulary.read_text(encoding="utf-8")


def test_a_title_asked_to_be_seen_that_no_note_has_goes_back_with_the_reason(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(related=["Nowhere"]), extraction(), reconciliation())
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert "no existing title: ['Nowhere']" in judge.calls[1]["prompt"].split("<problems>")[1]


def test_a_note_named_as_a_drawn_concept_is_shown_though_not_asked_for(
    world: World, account: Account
) -> None:
    # An answer that writes nothing to the note, so it is taken whether or not the note was shown.
    elsewhere = reconciliation(
        notes=[HUGE], left=[{"claims": ["c1"], "phrase": "paging"}], related=[]
    )
    judge = FakeJudge(extraction(related=[]), elsewhere)
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert '<note title="Page table">' in judge.calls[1]["prompt"]


def test_the_reading_is_said_once_in_the_one_conversation_both_steps_share(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(), UNPLACED, reconciliation())
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert [call["conversation"] for call in judge.calls] == [1, 1, 1]
    first, *later = (call["prompt"] for call in judge.calls)
    for said in (SENTENCE, "Why four?", "An account of paging."):
        assert said in first
        assert not any(said in prompt for prompt in later)
    # What goes back is the reasons alone, since the answer and the notes were said too.
    assert "<claims>" in later[0]
    assert not any(tag in later[1] for tag in ("<claims>", "<note ", "<tag_vocabulary>"))


def test_a_step_may_be_answered_without_the_other_steps_part(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    run(world, account, judge=judge)
    # Required, the notes would have to be written up before the model was given any.
    assert set(judge.calls[0]["schema"]["properties"]) == {"drawn", "placed"}
    assert judge.calls[0]["schema"]["required"] == []


def test_the_conversation_opens_with_the_rules_of_both_steps_and_of_the_text(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(), reconciliation())
    run(world, account, judge=judge)
    for rules in ("# First step: draw the claims", "# Second step: place the claims", UNTRUSTED):
        assert rules in judge.calls[0]["system_prompt"]


def test_claims_placed_before_the_notes_were_given_are_placed_nowhere(
    world: World, account: Account
) -> None:
    early = reconciliation(notes=[placed("Early", "create", ["c1", "c2", "c3"])])
    judge = FakeJudge(early, {"drawn": extraction(), "placed": early}, reconciliation())
    report = run(world, account, judge=judge)
    assert report["outcome"] == "distilled", report
    assert "`drawn`" in judge.calls[1]["prompt"].split("<problems>")[1]
    assert "<notes>" in judge.calls[2]["prompt"]
    assert [c["title"] for c in report["created"]] == ["Huge page"]


NOTHING_DRAWN: dict[str, Any] = {"concepts": [], "related": [], "set_aside": []}
NOTHING_PLACED = reconciliation(notes=[], summary=[], related=[])


def refusals(report: dict[str, Any], purpose: str) -> list[list[str]]:
    return [c.get("refused", []) for c in report["calls"] if c["purpose"] == purpose]


@pytest.mark.parametrize(
    ("purpose", "answers", "unread"),
    [
        (
            "extract",
            ({"drawn": extraction(), "placed": reconciliation()}, reconciliation()),
            "placed",
        ),
        (
            "extract",
            (
                {"drawn": extraction(), "placed": NOTHING_PLACED | {"merge_candidates": ["a, b"]}},
                reconciliation(),
            ),
            "placed",
        ),
        ("reconcile", (extraction(), {"drawn": extraction(), "placed": reconciliation()}), "drawn"),
        (
            "reconcile",
            (
                extraction(),
                {"drawn": NOTHING_DRAWN | {"set_aside": ["more"]}, "placed": reconciliation()},
            ),
            "drawn",
        ),
    ],
    ids=[
        "placed with the claims drawn",
        "one list of placed with the claims drawn",
        "drawn with the claims placed",
        "one list of drawn with the claims placed",
    ],
)
def test_the_other_steps_part_of_an_answer_is_marked_refused(
    world: World,
    account: Account,
    purpose: str,
    answers: tuple[dict[str, Any], ...],
    unread: str,
) -> None:
    report = run(world, account, *answers)

    assert report["outcome"] == "distilled", report
    assert report["warnings"] == []
    assert [c["title"] for c in report["created"]] == ["Huge page"]
    assert [c["purpose"] for c in report["calls"]].count("extract") == 1
    assert [c["purpose"] for c in report["calls"]].count("reconcile") == 1
    (reasons,) = refusals(report, purpose)
    assert any(unread in reason for reason in reasons), report["calls"]


def test_an_unread_part_is_marked_refused_beside_what_else_was(
    world: World, account: Account
) -> None:
    tagged = reconciliation(notes=[APPEND | {"tags": ["paging"]}, HUGE])

    report = run(world, account, extraction(), {"drawn": extraction(), "placed": tagged})

    assert report["outcome"] == "distilled", report
    assert report["warnings"] == []
    (reasons,) = refusals(report, "reconcile")
    for lost in ("drawn", "paging"):
        assert any(lost in reason for reason in reasons), reasons


def test_an_unread_part_of_an_answer_sent_back_is_marked_refused_too(
    world: World, account: Account
) -> None:
    both = {"drawn": extraction(), "placed": UNPLACED}

    report = run(world, account, extraction(), both, reconciliation())

    assert report["outcome"] == "distilled", report
    first, second = refusals(report, "reconcile")
    for lost in ("drawn", "not accounted for"):
        assert any(lost in reason for reason in first), first
    assert second == []


@pytest.mark.parametrize(
    "answers",
    [
        ({"drawn": extraction(), "placed": NOTHING_PLACED}, reconciliation()),
        (extraction(), {"drawn": NOTHING_DRAWN, "placed": reconciliation()}),
    ],
    ids=["placed with the claims drawn", "drawn with the claims placed"],
)
def test_an_other_part_holding_nothing_is_not_marked_refused(
    world: World, account: Account, answers: tuple[dict[str, Any], ...]
) -> None:
    report = run(world, account, *answers)

    assert report["outcome"] == "distilled", report
    assert all("refused" not in record for record in report["calls"]), report["calls"]


def test_claims_drawn_again_where_they_were_to_be_placed_go_back(
    world: World, account: Account
) -> None:
    judge = FakeJudge(extraction(), extraction(), reconciliation())
    assert run(world, account, judge=judge)["outcome"] == "distilled"
    assert "`placed`" in judge.calls[2]["prompt"].split("<problems>")[1]


def test_a_vocabulary_in_no_shape_to_read_defers_the_source(world: World, account: Account) -> None:
    world.vocabulary.write_text("---\ntitle: Tag vocabulary\n---\n\nSoon.\n", encoding="utf-8")
    before = world.snapshot()
    report = run(world, account)
    assert (report["outcome"], report["calls"]) == ("not_distilled", []), report
    assert "knowledge base could not be read" in report["reason"]
    assert left_alone(world, account, before)


class Unvarying(FakeJudge):
    """A model that gives the same two answers as often as it is asked."""

    def __init__(self, extracted: dict[str, Any]) -> None:
        super().__init__()
        self.extracted = extracted
        self.placed = reconciliation(notes=[], related=[])

    def run(self, **kw: Any) -> RunOutput:
        self.answers = [{"drawn": self.extracted, "placed": self.placed}]
        return super().run(**kw)


@pytest.mark.parametrize(
    "concepts",
    [[], [{"name": "Page table", "claims": []}]],
    ids=["no_concept", "concept_without_claims"],
)
def test_a_reading_with_nothing_kept_or_set_aside_keeps_its_notebook(
    world: World, account: Account, concepts: list[dict[str, Any]]
) -> None:
    empty = extraction(concepts=concepts, related=[], set_aside=[])

    report = run(world, account, judge=Unvarying(empty))

    assert account.deleted == [], report


def test_a_reading_with_no_claim_but_a_reason_set_aside_is_distilled(
    world: World, account: Account
) -> None:
    judge = Unvarying(extraction(concepts=[], related=[], set_aside=["memory in general"]))

    report = run(world, account, judge=judge)

    assert (report["outcome"], account.deleted) == ("distilled", ["nb"]), report
    assert "memory in general" in world.review.read_text(encoding="utf-8")


def test_a_written_review_is_not_reported_as_a_vault_left_unwritten(
    world: World, account: Account
) -> None:
    judge = Judge(extraction(), reconciliation(), meanwhile=world.note.unlink)

    report = run(world, account, judge=judge)

    assert (report["outcome"], account.deleted) == ("left_ripe", []), report
    assert report["review"]["path"] == f"Reviews/{TODAY}.md"
    assert world.review.exists()
    assert "vault was not written" not in report["reason"]
    assert "note" in report["reason"] or "gone" in report["reason"]
