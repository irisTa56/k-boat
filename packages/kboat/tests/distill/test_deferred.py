"""The notes the create cap put off, and the pass that makes what the reader left of them."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from kboat.concept.note import Claim
from kboat.frontmatter import parse_frontmatter

from ..fake_runner import FakeRunner
from .test_run import Judge, run
from .world import TODAY, URL, Account, World, drawn, extraction, page_note, placed, reconciliation

LATER = "2026-06-14"
LISTED = "#### Deferred notes\n\n- Kind 5（kind 5）\n- Kind 6（kind 6）\n\n"  # noqa: RUF001
# The notes this source fed are shown in the order of their names, one claim each.
REPEATED = [{"claim": f"c{n + 1}", "line": f"n{n + 1}", "phrase": f"k{n}"} for n in range(5)]


def kinds(count: int) -> dict[str, Any]:
    """An answer drawing one claim of each of `count` concepts."""
    concepts = [
        {"name": f"Kind {n}", "claims": [drawn(f"Kind {n} is a page.")]} for n in range(count)
    ]
    return extraction(concepts=concepts, set_aside=[])


def made(*numbers: int) -> list[dict[str, Any]]:
    return [placed(f"Kind {n}", "create", [f"c{n + 1}"], added=f"kind {n}") for n in numbers]


def finishing(*numbers: int, **fields: Any) -> dict[str, Any]:
    """An answer making those of the last two that `numbers` name, and leaving the other."""
    left = [{"claims": [f"c{n + 1}"], "phrase": f"left {n}"} for n in (5, 6) if n not in numbers]
    whole = {"repeated": REPEATED, "left": left, "related": [], "summary": []}
    return reconciliation(**{"notes": made(*numbers)} | whole | fields)


@pytest.fixture
def account() -> Account:
    return Account()


@pytest.fixture
def world(tmp_path: Path, account: Account) -> World:
    """Where a first pass made five notes of seven and listed the others."""
    world = World(tmp_path)
    report = run(world, account, kinds(7), reconciliation(notes=made(*range(7)), related=[]))
    assert report["outcome"] == "deferred"
    assert LISTED in world.review.read_text(encoding="utf-8")
    return world


def later(world: World) -> str:
    return (world.vault / "Reviews" / f"{LATER}.md").read_text(encoding="utf-8")


def strike(world: World, text: str) -> None:
    held = world.review.read_text(encoding="utf-8")
    assert text in held
    world.review.write_text(held.replace(text, ""), encoding="utf-8")


def test_what_the_reader_left_on_the_list_is_made_and_the_list_taken_out(
    world: World, account: Account
) -> None:
    strike(world, "- Kind 6（kind 6）\n")  # noqa: RUF001
    before = world.review.read_text(encoding="utf-8").replace("read: false", "read: true")
    world.review.write_text(before, encoding="utf-8")

    report = run(world, account, kinds(7), finishing(5), today=LATER)

    assert report["outcome"] == "distilled", report
    assert [c["title"] for c in report["created"]] == ["Kind 5"]
    assert not world.concept("Kind 6").exists()
    assert account.deleted == ["nb"]
    assert parse_frontmatter(world.note.read_text(encoding="utf-8"))["distilled_date"] == LATER
    taken_out = before.replace("#### Deferred notes\n\n- Kind 5（kind 5）\n\n", "")  # noqa: RUF001
    taken_out = taken_out.replace(" (create cap reached, the rest deferred)", "")
    assert world.review.read_text(encoding="utf-8") == taken_out


def test_the_finishing_passs_section_holds_only_what_it_did(world: World, account: Account) -> None:
    strike(world, "- Kind 6（kind 6）\n")  # noqa: RUF001
    run(world, account, kinds(7), finishing(5), today=LATER)
    assert later(world).split("---\n", 2)[2] == (
        f"""
### How paging works

Source: {URL}
Continues: [[Reviews/{TODAY}|{TODAY}]]

#### Basic Memory Report

- `created:` Kind 5
- `appended-to:` none
- `related in KB:` none
- `kept from dialogue:` none
- `corrected from dialogue:` none
- `skipped (dup of):` none
- `uncreated candidates:` left 6
- `merge candidates:` none
"""
    )


@pytest.mark.parametrize(
    "gone",
    ["- Kind 5（kind 5）\n- Kind 6（kind 6）\n", LISTED],  # noqa: RUF001
)
def test_a_list_emptied_or_taken_out_by_the_reader_makes_nothing_more(
    world: World, account: Account, gone: str
) -> None:
    strike(world, gone)
    report = run(world, account, kinds(7), finishing(), today=LATER)
    assert (report["outcome"], report["created"]) == ("distilled", [])
    assert "Deferred notes" not in world.review.read_text(encoding="utf-8")


def test_an_answer_that_does_not_keep_to_the_list_goes_back(world: World, account: Account) -> None:
    strike(world, "- Kind 6（kind 6）\n")  # noqa: RUF001
    judge = FakeRunner(kinds(5), kinds(7), finishing(5, 6), finishing(5))
    report = run(world, account, judge=judge, today=LATER)
    assert report["outcome"] == "distilled"
    assert all("<approved>\nKind 5\n</approved>" in call["prompt"] for call in judge.calls)
    assert "'Kind 5'" in judge.calls[1]["prompt"].split("<problems>")[1]
    assert "'Kind 6'" in judge.calls[3]["prompt"].split("<problems>")[1]


def test_an_answer_that_leaves_a_listed_note_out_goes_back(world: World, account: Account) -> None:
    judge = FakeRunner(kinds(7), finishing(5), finishing(5, 6))
    assert run(world, account, judge=judge, today=LATER)["outcome"] == "distilled"
    assert "'Kind 6'" in judge.calls[2]["prompt"].split("<problems>")[1]


def test_a_pass_that_did_not_finish_leaves_the_list_for_the_next(
    world: World, account: Account
) -> None:
    taken = page_note("Kind 6", Claim("fact", "Another's.", grounded=True))
    judge = Judge(
        kinds(7),
        finishing(5, 6),
        meanwhile=lambda: world.concept("Kind 6").write_text(taken, encoding="utf-8"),
    )
    report = run(world, account, judge=judge, today=LATER)
    assert report["outcome"] == "left_ripe"
    assert LISTED in world.review.read_text(encoding="utf-8")

    # Kind 6 has a note by now, and so asks for no other.
    again = finishing(
        repeated=[*REPEATED, {"claim": "c6", "line": "n6", "phrase": "k5"}],
        left=[],
        notes=[placed("Kind 6", "append", ["c7"], earlier_heading="Another's")],
    )
    report = run(world, account, kinds(7) | {"related": ["Kind 6"]}, again, today="2026-06-15")
    assert report["outcome"] == "distilled", report
    assert "Deferred notes" not in world.review.read_text(encoding="utf-8")


def test_the_list_can_be_finished_the_same_day(world: World, account: Account) -> None:
    report = run(world, account, kinds(7), finishing(5, 6))
    assert (report["outcome"], report["warnings"]) == ("distilled", [])
    text = world.review.read_text(encoding="utf-8")
    assert "Deferred notes" not in text
    assert text.count(f"Source: {URL}\n") == 2


def test_another_sources_list_is_left_alone(world: World, account: Account) -> None:
    held = world.review.read_text(encoding="utf-8")
    others = held.replace(URL, "https://example.com/other")
    world.review.write_text(others, encoding="utf-8")
    answer = reconciliation(notes=[], repeated=REPEATED, related=[])
    report = run(world, account, kinds(5), answer, today=LATER)
    assert report["outcome"] == "distilled"
    assert world.review.read_text(encoding="utf-8") == others
    assert "#### Summary" in later(world)


def test_reviews_that_cannot_be_read_defer_the_source(world: World, account: Account) -> None:
    (world.vault / "Reviews" / "2026-06-13.md").write_bytes(b"\xff\xfe\xff")
    before = {p: p.read_bytes() for p in world.vault.rglob("*.md")}
    report = run(world, account, today=LATER)
    assert report["outcome"] == "not_distilled"
    assert "review" in report["reason"]
    assert {p: p.read_bytes() for p in world.vault.rglob("*.md")} == before
    assert not account.deleted


def test_a_list_longer_than_the_cap_is_made_whole(tmp_path: Path, account: Account) -> None:
    world = World(tmp_path / "long")
    run(world, account, kinds(11), reconciliation(notes=made(*range(11)), related=[]))
    answer = finishing(notes=made(*range(5, 11)), left=[])
    report = run(world, account, kinds(11), answer, today=LATER)
    assert report["outcome"] == "distilled", report
    assert [c["title"] for c in report["created"]] == [f"Kind {n}" for n in range(5, 11)]


def test_a_note_that_could_not_be_made_joins_the_list(tmp_path: Path, account: Account) -> None:
    world = World(tmp_path / "failed")
    taken = page_note("Kind 0", Claim("fact", "Another's.", grounded=True))
    judge = Judge(
        kinds(7),
        reconciliation(notes=made(*range(7)), related=[]),
        meanwhile=lambda: world.concept("Kind 0").write_text(taken, encoding="utf-8"),
    )
    assert run(world, account, judge=judge)["outcome"] == "left_ripe"
    world.concept("Kind 0").unlink()
    text = world.review.read_text(encoding="utf-8")
    assert "#### Deferred notes\n\n- Kind 0（kind 0）\n- Kind 5（kind 5）\n- Kind 6" in text  # noqa: RUF001


@pytest.mark.parametrize("gone", ["", LISTED])
def test_a_list_dealt_with_does_not_bind_a_later_distillation(
    world: World, account: Account, gone: str
) -> None:
    if gone:
        strike(world, gone)
    answer = finishing() if gone else finishing(5, 6)
    assert run(world, account, kinds(7), answer, today=LATER)["outcome"] == "distilled"
    assert "create cap" not in world.review.read_text(encoding="utf-8")


def test_a_section_the_skills_own_pass_wrote_holds_no_list(tmp_path: Path) -> None:
    world = World(tmp_path / "old")
    world.review.write_text(
        f"### T\n\nSource: {URL}\n\n- `created:` A (create cap reached)\n", encoding="utf-8"
    )
    assert run(world, Account(), today=LATER)["outcome"] == "distilled"
    assert "#### Summary" in later(world)


def test_a_list_that_cannot_be_taken_out_stops_nothing_else(world: World, account: Account) -> None:
    judge = Judge(
        kinds(7), finishing(5, 6), meanwhile=lambda: world.review.write_bytes(b"\xff\xfe\xff")
    )
    report = run(world, account, judge=judge, today=LATER)
    assert (report["outcome"], account.deleted) == ("distilled", ["nb"])
    assert [w for w in report["warnings"] if world.review.name in w]


def test_a_vault_without_its_reviews_is_not_one_without_a_list(
    world: World, account: Account
) -> None:
    shutil.rmtree(world.vault / "Reviews")
    judge = FakeRunner()
    report = run(world, account, judge=judge, today=LATER)
    assert report["outcome"] == "not_distilled"
    assert "Reviews" in report["reason"]
    assert not judge.calls


@pytest.mark.parametrize("line", ["* {}", "+ {}", "  - {}", "{}", "- [ ] {}"])
def test_a_line_whose_bullet_changed_is_still_on_the_list(
    world: World, account: Account, line: str
) -> None:
    held = world.review.read_text(encoding="utf-8")
    for note in ("Kind 5（kind 5）", "Kind 6（kind 6）"):  # noqa: RUF001
        held = held.replace(f"- {note}", line.format(note))
    world.review.write_text(held, encoding="utf-8")
    report = run(world, account, kinds(7), finishing(5, 6), today=LATER)
    assert [c["title"] for c in report["created"]] == ["Kind 5", "Kind 6"]


def test_a_review_that_could_not_be_written_is_no_mere_deferral(
    tmp_path: Path, account: Account
) -> None:
    world = World(tmp_path / "unwritten")
    judge = Judge(
        kinds(7),
        reconciliation(notes=made(*range(7)), related=[]),
        meanwhile=lambda: shutil.rmtree(world.review.parent),
    )
    assert run(world, account, judge=judge)["outcome"] == "left_ripe"


def test_a_listed_note_may_take_a_claim_of_a_concept_that_has_its_own(
    world: World, account: Account
) -> None:
    said = kinds(7)
    walks = [drawn("A table is walked."), drawn("Kind 5 walks it.")]
    said["concepts"].append({"name": "Page table", "claims": walks})
    notes = made(5, 6)
    notes[0]["claims"] = ["c6", "c9"]
    notes.append(placed("Page table", "append", ["c8"], heading="Its walk"))
    judge = FakeRunner(said, finishing(notes=notes, left=[]))
    report = run(world, account, judge=judge, today=LATER)
    assert len(judge.calls) == 2, "the answer was sent back"
    assert report["outcome"] == "distilled"
