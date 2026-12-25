"""Behavior tests for giving an earlier source its missing description."""

from datetime import date
from typing import Any

import pytest

from kboat.frontmatter import parse_frontmatter
from kboat.ingest.backfill import Backfill, Filled, backfill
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
