"""Behavior tests for giving an earlier source its missing description."""

from datetime import date
from typing import Any

import pytest

from kboat.frontmatter import parse_frontmatter
from kboat.ingest.backfill import Backfill, Filled, backfill, backfill_all
from kboat.judgement import Calls
from kboat.lifecycle.core import compute_plan
from kboat.lifecycle.load import load_sources
from kboat.lock import vault_lock
from kboat.nblm import Held

from .world import SLUG, URL, World

PAGE = Held("src-1", "web_page", URL, "Old")
DIALOGUE = Held("src-2", "gemini_chat", None, "A talk")


def _fill(world: World) -> Backfill:
    """Backfill the one source that wants it."""
    sources, _, _ = load_sources(world.vault)
    (source,) = compute_plan(sources, date(2026, 12, 19)).needs_summary
    return backfill(
        source,
        vault=world.vault,
        today="2026-12-19",
        nblm=world.nblm,
        calls=Calls(world),
        stored={s.notebooklm_id for s in sources if s.notebooklm_id},
    )


def _other_source(world: World) -> None:
    (world.vault / "Sources" / "other.md").write_text(
        "---\ntype: source\nnotebooklm_id: nb-other\nsummary: s\ntopics:\n  - t\n---\n"
    )


def _note(world: World) -> dict[str, Any]:
    note = world.note()
    assert note is not None
    return note


def test_a_source_gets_the_description_it_lacked(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    world.nblm.earlier = {"nb-0": (DIALOGUE, PAGE)}

    done = _fill(world)

    assert (done.slug, done.title, done.outcome) == (SLUG, "Old", Filled.FILLED)
    assert (_note(world)["summary"], _note(world)["topics"]) == ("要約です。", ["Gleam"])


def test_a_description_already_there_is_kept(world: World) -> None:
    world.put_note(notebooklm_id="nb-0", summary="前の要約。")
    world.nblm.earlier = {"nb-0": (PAGE,)}

    assert _fill(world).outcome is Filled.FILLED
    assert (_note(world)["summary"], _note(world)["topics"]) == ("前の要約。", ["Gleam"])


@pytest.mark.parametrize(
    ("fields", "held"),
    [
        ({"source_type": "pdf"}, Held("src-1", "pdf", None, "x.pdf")),
        # A rescued page was uploaded as text under the note's title.
        ({}, Held("src-1", "pasted_text", None, "Old")),
        ({}, Held("src-1", "web_page", URL + "?utm_source=x", "Renamed")),
        # NotebookLM types some pages its own way.
        ({}, Held("src-1", "youtube", URL, "Renamed")),
    ],
)
def test_the_original_is_told_by_what_the_note_says_of_it(
    world: World, fields: dict[str, str], held: Held
) -> None:
    world.put_note(notebooklm_id="nb-0", **fields)
    world.nblm.earlier = {"nb-0": (DIALOGUE, held)}

    assert _fill(world).outcome is Filled.FILLED


@pytest.mark.parametrize("held", [(), (DIALOGUE,), (Held("s", "gemini_chat", None, "Old"),)])
def test_a_notebook_holding_no_page_or_file_has_lost_its_original(
    world: World, held: tuple[Held, ...]
) -> None:
    world.put_note(notebooklm_id="nb-0")
    world.nblm.earlier = {"nb-0": held}

    assert _fill(world).outcome is Filled.LOST


@pytest.mark.parametrize(
    "held",
    [
        (Held("s", "web_page", "https://example.com/other", "Other"),),
        (Held("s", "unknown", None, "Other"),),
        (PAGE, Held("s", "web_page", URL, "Old")),
        # What an add that failed leaves, carrying the note's own URL.
        (Held("s", "web_page", URL, "Old", failed=True),),
    ],
)
def test_a_listing_the_rule_cannot_settle_is_reported_as_such(
    world: World, held: tuple[Held, ...]
) -> None:
    world.put_note(notebooklm_id="nb-0")
    world.nblm.earlier = {"nb-0": held}

    done = _fill(world)

    assert done.outcome is Filled.AMBIGUOUS
    assert held[0].title in (done.reason or "")


def test_a_notebook_no_longer_listed_is_gone(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    _other_source(world)
    world.nblm.earlier = {"nb-other": ()}

    assert _fill(world).outcome is Filled.GONE


@pytest.mark.parametrize("cause", ["another account", "only id", "listing fails", "still listed"])
def test_a_failure_that_settles_nothing_is_tried_again(world: World, cause: str) -> None:
    world.put_note(notebooklm_id="nb-0")
    if cause != "only id":
        _other_source(world)
    if cause == "another account":
        world.nblm.earlier = {"nb-stranger": ()}
    elif cause == "listing fails":
        world.nblm.failing = {"sources", "notebooks"}
    elif cause == "still listed":
        world.nblm.earlier = {"nb-0": (), "nb-other": ()}
        world.nblm.failing = {"sources"}

    done = _fill(world)

    assert done.outcome is Filled.RETRY
    assert done.reason


@pytest.mark.parametrize("failing", ["guide", "describe"])
def test_a_guide_that_failed_writes_nothing_and_is_tried_again(world: World, failing: str) -> None:
    world.put_note(notebooklm_id="nb-0", summary="前の要約。")
    world.nblm.earlier = {"nb-0": (PAGE,)}
    world.nblm.failing = {failing}
    world.answers["describe"] = "overloaded"
    before = (world.vault / "Sources" / f"{SLUG}.md").read_text()

    assert _fill(world).outcome is Filled.RETRY
    assert (world.vault / "Sources" / f"{SLUG}.md").read_text() == before


def test_a_vault_another_run_holds_is_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.put_note(notebooklm_id="nb-0")
    world.nblm.earlier = {"nb-0": (PAGE,)}
    monkeypatch.setattr("kboat.lock.DEFAULT_WAIT_S", 0.0)

    with vault_lock(world.vault):
        done = _fill(world)

    assert done.outcome is Filled.RETRY


def test_a_note_deleted_meanwhile_is_not_made_again(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    path = world.vault / "Sources" / f"{SLUG}.md"
    real = world.nblm.guide

    def guide(notebook_id: str, source_id: str) -> Any:
        path.unlink()
        return real(notebook_id, source_id)

    world.nblm.earlier = {"nb-0": (PAGE,)}
    world.nblm.guide = guide

    assert _fill(world).outcome is Filled.NEEDS_HUMAN
    assert not path.exists()


def test_the_rest_of_the_note_is_kept(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    world.nblm.earlier = {"nb-0": (PAGE,)}

    _fill(world)

    text = (world.vault / "Sources" / f"{SLUG}.md").read_text()
    assert text.endswith("my words\n")
    assert parse_frontmatter(text)["title"] == "Old"


# Every source at once


def _fill_all(world: World) -> tuple[dict[str, Any], bool]:
    return backfill_all(world.vault, today="2026-12-19", nblm=world.nblm, runner=world)


def test_every_source_that_lacks_its_description_is_filled(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    _other_source(world)
    world.nblm.earlier = {"nb-0": (PAGE,)}

    report, unread = _fill_all(world)

    (done,) = report["backfill"]
    assert (done["slug"], done["outcome"]) == (SLUG, "filled")
    assert [c["purpose"] for c in done["calls"]] == ["describe"]
    assert (report["anomalies"], unread) == ([], False)
    assert _note(world)["summary"] == "要約です。"


def test_a_source_whose_note_names_a_key_twice_is_left_for_a_person(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    path = world.vault / "Sources" / f"{SLUG}.md"
    path.write_text(path.read_text().replace("title: Old", "title: Old\ntitle: Older"))

    (done,) = _fill_all(world)[0]["backfill"]

    assert (done["slug"], done["outcome"]) == (SLUG, "needs_human")
    assert "title" in done["reason"]


def test_one_source_that_breaks_costs_only_itself(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")

    def broken() -> Any:
        raise RuntimeError("a bug")

    world.nblm.notebooks = broken

    (done,) = _fill_all(world)[0]["backfill"]

    assert done["outcome"] == "needs_human"
    assert "a bug" in done["reason"]


def test_sources_that_cannot_be_read_are_said_to_be(world: World) -> None:
    (world.vault / "Sources").rmdir()

    report, unread = _fill_all(world)

    assert unread is True
    assert [a["path"] for a in report["anomalies"]] == ["Sources"]


def test_a_source_whose_notebook_is_gone_is_told_from_the_ones_that_stand(world: World) -> None:
    world.put_note(notebooklm_id="nb-gone")
    _other_source(world)
    world.nblm.earlier = {"nb-other": ()}

    report, _ = _fill_all(world)

    assert [(b["slug"], b["outcome"]) for b in report["backfill"]] == [(SLUG, "gone")]
