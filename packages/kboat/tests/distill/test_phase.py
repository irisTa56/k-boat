"""Behavior tests for the whole phase (`kboat.distill.phase`)."""

import contextlib
import json
import shutil
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.distill.phase import run_phase
from kboat.frontmatter import parse_frontmatter
from kboat.lock import VaultLockedError, vault_lock
from kboat.model_call import RunOutput
from kboat.nblm import Held, NotebookLM, NotebookLMUnavailableError
from kboat.schema import review_link

from ..fake_runner import FakeRunner
from .world import (
    ARTICLE,
    ASIN,
    SLUG,
    TODAY,
    Account,
    FakeJudge,
    World,
    book,
    extraction,
    reconciliation,
    source,
)

LATER_FILED = "aaaaaaaaaaaa"
OTHER_URL = "https://example.com/other"


@pytest.fixture
def world(tmp_path: Path) -> World:
    world = World(tmp_path)
    world.note.write_text(source(quiz_id="quiz-1"), encoding="utf-8")
    return world


@pytest.fixture
def account() -> Account:
    return Account()


def another(world: World, account: Account, slug: str = LATER_FILED, **fields: str) -> Path:
    """A second source, with a notebook of its own."""
    page = Held(f"page {slug}", "web_page", OTHER_URL, "Another page")
    account.holding[f"nb-{slug}"] = [page]
    account.texts[page.id] = account.texts["page"]
    path = world.vault / "Sources" / f"{slug}.md"
    held = {
        "title": "Another page",
        "url": OTHER_URL,
        "filed_date": "2026-06-04",
        "quiz_id": "quiz-2",
    }
    path.write_text(source(**held | {"notebooklm_id": f"nb-{slug}"} | fields), encoding="utf-8")
    return path


def nothing_drawn() -> dict[str, Any]:
    return extraction(concepts=[], related=[])


def nothing_placed() -> dict[str, Any]:
    return reconciliation(notes=[], related=[])


def phase(
    world: World,
    account: Account,
    *judged: dict[str, Any] | str,
    judge: FakeJudge | None = None,
    checks: int = 5,
    unavailable: bool = False,
    closing: Callable[[], object] = lambda: None,
) -> tuple[dict[str, Any], bool]:
    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        if unavailable:
            raise NotebookLMUnavailableError("no session")
        yield account
        closing()

    judge = judge or FakeJudge(*judged)
    return run_phase(
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(*[ARTICLE] * checks),
        open_nblm=opened,
    )


def fields(path: Path) -> dict[str, Any]:
    return parse_frontmatter(path.read_text(encoding="utf-8"))


def outcomes(entries: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(e["slug"], e["outcome"]) for e in entries]


def test_ripe_sources_go_oldest_filed_first_and_then_the_books(
    world: World, account: Account
) -> None:
    other = another(world, account)
    world.book.write_text(book(), encoding="utf-8")

    report, unread = phase(
        world,
        account,
        *(extraction(), reconciliation()),
        *(nothing_drawn(), nothing_placed()),
        *(nothing_drawn(), nothing_placed()),
    )

    assert not unread
    assert outcomes(report["sources"]) == [(SLUG, "distilled"), (LATER_FILED, "distilled")]
    assert outcomes(report["books"]) == [(ASIN, "distilled")]
    assert (report["today"], report["stopped"]) == (TODAY, None)
    assert [fields(p)["distilled_in"] for p in (world.note, other, world.book)] == [
        review_link(TODAY)
    ] * 3
    # Each quiz holds its notebook.
    assert account.deleted == []


def test_a_source_with_no_quiz_yet_is_left_and_the_others_are_distilled(
    world: World, account: Account
) -> None:
    world.note.write_text(source(), encoding="utf-8")
    another(world, account)
    judged = (nothing_drawn(), nothing_placed())
    report, unread = phase(world, account, *judged)
    assert not unread
    assert outcomes(report["sources"]) == [(SLUG, "awaiting_quiz"), (LATER_FILED, "distilled")]


def test_a_source_with_no_notebook_waits_for_no_quiz(world: World, account: Account) -> None:
    world.note.write_text(source(notebooklm_id=""), encoding="utf-8")
    report, _ = phase(world, account)
    assert outcomes(report["sources"]) == [(SLUG, "not_distilled")]


def test_the_order_is_by_filed_date_and_not_by_slug(world: World, account: Account) -> None:
    another(world, account, filed_date="2026-06-01")
    judged = (nothing_drawn(), nothing_placed()) * 2
    report, _ = phase(world, account, *judged)
    assert [e["slug"] for e in report["sources"]] == [LATER_FILED, SLUG]


def test_a_later_source_is_held_against_what_an_earlier_one_wrote(
    world: World, account: Account
) -> None:
    another(world, account)
    judge = FakeJudge(extraction(), reconciliation(), nothing_drawn(), nothing_placed())
    phase(world, account, judge=judge)
    assert "Huge page" not in judge.calls[0]["prompt"].split("</existing_titles>")[0]
    assert "Huge page" in judge.calls[2]["prompt"].split("</existing_titles>")[0]


def test_one_source_that_fails_leaves_the_others_to_be_distilled(
    world: World, account: Account
) -> None:
    another(world, account)
    report, unread = phase(world, account, "overloaded", nothing_drawn(), nothing_placed())
    assert outcomes(report["sources"]) == [(SLUG, "not_distilled"), (LATER_FILED, "distilled")]
    assert not unread


def test_an_unforeseen_error_in_one_leaves_the_others_to_be_distilled(
    world: World, account: Account
) -> None:
    class Breaking(FakeJudge):
        def run(self, **kw: Any) -> RunOutput:
            if not self.calls:
                self.calls.append(kw)
                raise RuntimeError("broken pipe")
            return super().run(**kw)

    another(world, account)
    report, _ = phase(world, account, judge=Breaking(nothing_drawn(), nothing_placed()))
    assert outcomes(report["sources"]) == [(SLUG, "not_distilled"), (LATER_FILED, "distilled")]
    assert "broken pipe" in report["sources"][0]["reason"]


def test_a_source_whose_note_is_gone_by_its_turn_is_reported(
    world: World, account: Account
) -> None:
    other = another(world, account)
    chat = account.history

    def reading(notebook_id: str) -> tuple[tuple[str, str], ...]:
        other.unlink()
        return chat(notebook_id)

    account.history = reading
    report, _ = phase(world, account, extraction(), reconciliation())
    assert outcomes(report["sources"]) == [(SLUG, "distilled"), (LATER_FILED, "not_distilled")]
    assert LATER_FILED in report["sources"][1]["reason"]


def test_the_cooldown_clock_is_kept_and_its_counts_reported(world: World, account: Account) -> None:
    world.note.write_text(source(filed_date=""), encoding="utf-8")
    twofold = another(world, account, keep="true", dismiss="true", distill="false")
    report, _ = phase(world, account)
    assert fields(world.note)["filed_date"] == TODAY
    assert report["lifecycle"]["counts"]["filed_stamped"] == 1
    assert [a["slug"] for a in report["lifecycle"]["ambiguous"]] == [twofold.stem]
    assert (report["sources"], report["discards"], report["books"]) == ([], [], [])


def dismissed(world: World, **more: str) -> None:
    world.note.write_text(source(distill="false", dismiss="true", **more), encoding="utf-8")


def test_a_dismissed_sources_notebook_is_discarded_and_nothing_judged(
    world: World, account: Account
) -> None:
    dismissed(world)
    report, _ = phase(world, account)
    assert account.deleted == ["nb"]
    assert fields(world.note)["notebooklm_id"] is None
    assert report["discards"] == [
        {"slug": SLUG, "title": "How paging works", "state": "discarded", "reason": None}
    ]
    assert report["sources"] == []


def test_a_dismissed_source_in_its_cooldown_keeps_its_notebook(
    world: World, account: Account
) -> None:
    dismissed(world, filed_date="2026-06-08")
    report, _ = phase(world, account)
    assert (report["discards"], account.deleted) == ([], [])


def test_a_disposition_changed_while_the_run_went_on_keeps_the_notebook(
    world: World, account: Account
) -> None:
    dismissed(world, filed_date="2026-06-01")
    # Sources go by slug, so this one is not the first.
    late = another(world, account, "ffffffffffff", distill="false", dismiss="true")
    kept = late.read_text(encoding="utf-8").replace("keep: false", "keep: true")
    account.while_deleting = lambda: late.write_text(kept, encoding="utf-8")

    report, _ = phase(world, account)

    assert account.deleted == ["nb"]
    assert [d["state"] for d in report["discards"]] == ["discarded", "retained"]


def test_a_note_unread_by_the_time_of_its_discard_is_not_told_as_changed(
    world: World, account: Account
) -> None:
    dismissed(world)
    late = another(world, account, "ffffffffffff", distill="false", dismiss="true")
    account.while_deleting = lambda: late.chmod(0)
    try:
        report, _ = phase(world, account)
    finally:
        late.chmod(0o644)
    assert account.deleted == ["nb"]
    told = report["discards"][1]
    assert told["state"] == "discard_failed"
    assert "could not be read" in told["reason"]


def test_a_discard_that_fails_is_reported_and_the_note_still_names_the_notebook(
    world: World, account: Account
) -> None:
    dismissed(world)
    account.failing.add("delete")
    report, _ = phase(world, account)
    assert report["discards"][0]["state"] == "discard_failed"
    assert fields(world.note)["notebooklm_id"] == "nb"


def test_without_notebooklm_the_books_are_still_distilled(world: World, account: Account) -> None:
    dismissed(world)
    another(world, account)
    world.book.write_text(book(), encoding="utf-8")
    report, _ = phase(world, account, nothing_drawn(), nothing_placed(), unavailable=True)
    assert report["discards"][0]["state"] == "discard_failed"
    assert "no session" in report["discards"][0]["reason"]
    assert outcomes(report["sources"]) == [(LATER_FILED, "not_distilled")]
    assert outcomes(report["books"]) == [(ASIN, "distilled")]


@pytest.mark.parametrize("unread", ["absent", "refused", "no vocabulary"])
def test_a_knowledge_base_that_cannot_be_read_stops_all_but_the_clock(
    world: World, account: Account, unread: str
) -> None:
    dismissed(world)
    another(world, account)
    unfiled = another(world, account, "bbbbbbbbbbbb", filed_date="")
    world.book.write_text(book(), encoding="utf-8")
    concepts = world.base / "concepts"
    if unread == "absent":
        shutil.rmtree(concepts)
    elif unread == "refused":
        concepts.chmod(0o000)
    else:
        world.vocabulary.unlink()
    try:
        report, stopped = phase(world, account)
    finally:
        if unread == "refused":
            concepts.chmod(0o755)

    assert stopped
    assert "the knowledge base could not be read" in report["stopped"]
    assert (report["discards"], report["sources"], report["books"]) == ([], [], [])
    assert account.deleted == []
    assert fields(unfiled)["filed_date"] == TODAY


@pytest.mark.parametrize("folder", ["Sources", "Kindles"])
def test_a_folder_that_cannot_be_read_is_reported_and_the_other_dealt_with(
    world: World, account: Account, folder: str
) -> None:
    world.book.write_text(book(), encoding="utf-8")
    shutil.rmtree(world.vault / folder)
    report, unread = phase(world, account, nothing_drawn(), nothing_placed())
    assert unread
    assert [a["path"] for a in report["lifecycle"]["anomalies"]] == [folder]
    read = report["books"] if folder == "Sources" else report["sources"]
    assert [e["outcome"] for e in read] == ["distilled"]


def test_a_vault_another_run_holds_is_left_alone(
    world: World, account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kboat.lock.DEFAULT_WAIT_S", 0.05)
    before = world.snapshot()
    with vault_lock(world.vault), pytest.raises(VaultLockedError):
        phase(world, account)
    assert (world.snapshot(), account.deleted) == (before, [])


def test_notes_basic_memory_has_not_indexed_are_named_but_not_those_of_this_run(
    world: World, account: Account
) -> None:
    indexed = world.concept("Indexed")
    text = world.concept("Page table").read_text(encoding="utf-8")
    indexed.write_text(text.replace("---\n", "---\npermalink: a/indexed\n", 1), encoding="utf-8")
    report, _ = phase(world, account, extraction(), reconciliation())
    assert "Huge page" in [c["title"] for c in report["sources"][0]["created"]]
    assert report["unindexed"] == ["concepts/Page table.md"]


@pytest.mark.parametrize("unread", ["absent", "refused"])
def test_a_reviews_folder_that_cannot_be_read_is_reported_for_the_whole_run(
    world: World, account: Account, unread: str
) -> None:
    unfiled = another(world, account, filed_date="")
    reviews = world.vault / "Reviews"
    if unread == "absent":
        reviews.rmdir()
    else:
        reviews.chmod(0o000)
    try:
        report, stopped = phase(world, account)
    finally:
        if unread == "refused":
            reviews.chmod(0o755)

    assert stopped
    # The entry of one source or book says nothing of the run as a whole.
    whole = {k: v for k, v in report.items() if k not in ("discards", "sources", "books")}
    assert "Reviews" in json.dumps(whole)
    assert account.deleted == []
    assert fields(unfiled)["filed_date"] == TODAY


def test_an_unforeseen_error_in_a_discard_leaves_the_rest_of_the_phase_to_go_on(
    world: World,
) -> None:
    class Breaking(Account):
        def delete_notebook(self, notebook_id: str) -> None:
            if notebook_id == "nb":
                raise RuntimeError("broken pipe")
            super().delete_notebook(notebook_id)

    account = Breaking()
    dismissed(world)
    another(world, account, distill="false", dismiss="true")
    ripe = another(world, account, "cccccccccccc")

    report, _ = phase(world, account, nothing_drawn(), nothing_placed())

    assert [(d["slug"], d["state"]) for d in report["discards"]] == [
        (SLUG, "discard_failed"),
        (LATER_FILED, "discarded"),
    ]
    assert "broken pipe" in report["discards"][0]["reason"]
    assert outcomes(report["sources"]) == [(ripe.stem, "distilled")]
    assert fields(ripe)["distilled_in"] == review_link(TODAY)


def test_an_unforeseen_error_on_closing_after_the_discards_keeps_what_was_done(
    world: World, account: Account
) -> None:
    closed: list[None] = []

    def break_first() -> None:
        closed.append(None)
        # The first client closed is the one the discards were made with.
        if len(closed) == 1:
            raise RuntimeError("broken pipe")

    dismissed(world)
    ripe = another(world, account, "cccccccccccc")

    report, _ = phase(world, account, nothing_drawn(), nothing_placed(), closing=break_first)

    assert [(d["slug"], d["state"]) for d in report["discards"]] == [(SLUG, "discarded")]
    assert outcomes(report["sources"]) == [(ripe.stem, "distilled")]
    assert fields(ripe)["distilled_in"] == review_link(TODAY)
