"""Behavior tests for the reader's writing guides (`kboat.distill.guides`)."""

import contextlib
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from kboat.distill import __main__ as cli
from kboat.distill.phase import run_phase
from kboat.distill.run import distil_book, distil_source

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


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def judge() -> FakeJudge:
    return FakeJudge(extraction(), reconciliation())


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


def test_a_guide_is_put_in_what_the_model_is_told(
    world: World, judge: FakeJudge, tmp_path: Path
) -> None:
    guide = tmp_path / "guide.md"
    guide.write_text("Say it plainly.\n", encoding="utf-8")
    assert distil(world, judge, guide)["outcome"] == "distilled"
    assert "Say it plainly." in judge.calls[0]["system_prompt"]


def test_a_guide_loses_its_frontmatter_and_the_guides_keep_their_order(
    world: World, judge: FakeJudge, tmp_path: Path
) -> None:
    first, second = tmp_path / "first.md", tmp_path / "second.md"
    first.write_text("---\nname: skill-name\n---\n\nThe first.\n", encoding="utf-8")
    second.write_text("The second.\n", encoding="utf-8")
    distil(world, judge, first, second)
    told = judge.calls[0]["system_prompt"]
    assert "skill-name" not in told
    assert told.index("The first.") < told.index("The second.")


def test_without_a_guide_the_model_is_told_of_none(world: World, judge: FakeJudge) -> None:
    assert distil(world, judge)["guides"] == []
    assert "writing_guide" not in judge.calls[0]["system_prompt"]


def test_the_report_tells_which_wording_of_each_guide_was_followed(
    world: World, judge: FakeJudge, tmp_path: Path
) -> None:
    guide = tmp_path / "guide.md"
    guide.write_text("Say it plainly.\n", encoding="utf-8")
    digest = hashlib.sha256(guide.read_bytes()).hexdigest()
    assert distil(world, judge, guide)["guides"] == [{"path": str(guide), "sha256": digest}]


@pytest.mark.parametrize("held", [None, b"", b"---\nname: x\n---\n", b"\xff\xfe"])
def test_a_guide_that_cannot_be_followed_leaves_the_source_as_it_was(
    world: World, judge: FakeJudge, tmp_path: Path, held: bytes | None
) -> None:
    guide = tmp_path / "guide.md"
    if held is not None:
        guide.write_bytes(held)
    before = world.snapshot()
    report = distil(world, judge, guide)
    assert (report["outcome"], report["notebook"]) == ("not_distilled", None)
    assert str(guide) in report["reason"]
    assert (world.snapshot(), judge.calls) == (before, [])


def test_a_book_is_written_by_the_guides_too(
    world: World, judge: FakeJudge, tmp_path: Path
) -> None:
    world.book.write_text(book(), encoding="utf-8")
    guide = tmp_path / "guide.md"
    guide.write_text("Say it plainly.\n", encoding="utf-8")
    report = distil_book(
        ASIN,
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        doubting=judge,
        guides=[guide],
    )
    assert report["outcome"] == "distilled"
    told = judge.calls[0]["system_prompt"]
    # The lead gives way to what is above it, so nothing of K-Boat's may come after it.
    own, lead, guides = told.partition("# How the reader wants it written")
    assert "This reading is a book." in own and lead
    assert guides.endswith("\n<writing_guide>\nSay it plainly.\n</writing_guide>\n")


def test_a_guide_that_cannot_be_read_stops_the_phase_after_the_clock(
    world: World, judge: FakeJudge, tmp_path: Path
) -> None:
    world.note.write_text(source(distill="false", dismiss="true"), encoding="utf-8")
    undated = world.note.with_name("ffffffffffff.md")
    undated.write_text(source(filed_date=""), encoding="utf-8")
    account = Account()
    report, unread = run_phase(
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(ARTICLE),
        open_nblm=lambda: contextlib.nullcontext(account),
        guides=[tmp_path / "gone.md"],
    )
    assert unread
    assert "gone.md" in report["stopped"]
    assert f"filed_date: {TODAY}" in undated.read_text(encoding="utf-8")
    assert (report["sources"], account.deleted, judge.calls) == ([], [], [])


@pytest.fixture
def commanded(world: World, judge: FakeJudge, monkeypatch: pytest.MonkeyPatch) -> World:
    def runner(_command: str, *, model: str = "", **_: object) -> FakeRunner:
        return judge if model else FakeRunner(ARTICLE)

    monkeypatch.setattr(cli, "open_notebooklm", lambda: contextlib.nullcontext(Account()))
    monkeypatch.setattr(cli, "call_runner", runner)
    monkeypatch.setenv("KBOAT_LOG_DIR", str(world.vault.parent / "logs"))
    # The whole phase leaves a source that has no quiz.
    world.note.write_text(source(quiz_id="quiz-1"), encoding="utf-8")
    return world


@pytest.mark.parametrize("command", [["run"], ["source", SLUG], ["book", ASIN]])
def test_every_command_takes_the_guides_the_setting_names(
    commanded: World,
    judge: FakeJudge,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    if command[0] == "book":
        commanded.book.write_text(book(), encoding="utf-8")
    home = commanded.vault.parent
    (home / "one.md").write_text("The first.", encoding="utf-8")
    (home / "two words.md").write_text("The second.", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KBOAT_WRITING_GUIDES", f"~/one.md:{home / 'two words.md'}")
    paths = ["--vault", str(commanded.vault), "--knowledge", str(commanded.base)]
    assert cli.main([*paths, *command, "--today", TODAY]) == 0
    told = judge.calls[0]["system_prompt"]
    assert "The first." in told and "The second." in told
    shown = json.loads(capsys.readouterr().out)
    logged = json.loads(Path(shown["log"]).read_text(encoding="utf-8"))
    entry = lambda r: r["sources"][0] if command[0] == "run" else r  # noqa: E731
    assert "guides" not in entry(shown)
    assert len(entry(logged)["guides"]) == 2


@pytest.mark.parametrize("command", [["run"], ["source", SLUG]])
def test_a_guide_under_a_home_that_cannot_be_found_is_told_as_unread(
    commanded: World,
    judge: FakeJudge,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    # The slash after `~` is missing, so what follows reads as the name of a user.
    mistyped = "~.claude/rules/x.md"
    monkeypatch.setenv("KBOAT_WRITING_GUIDES", mistyped)
    if command == ["run"]:
        commanded.note.write_text(source(filed_date=""), encoding="utf-8")
    paths = ["--vault", str(commanded.vault), "--knowledge", str(commanded.base)]
    assert cli.main([*paths, *command, "--today", TODAY]) == 1
    shown = json.loads(capsys.readouterr().out)
    if command == ["run"]:
        assert mistyped in shown["stopped"]
        assert f"filed_date: {TODAY}" in commanded.note.read_text(encoding="utf-8")
    else:
        assert shown["outcome"] == "not_distilled"
        assert mistyped in shown["reason"]
    assert judge.calls == []


@pytest.mark.parametrize("value", [None, ""])
def test_a_setting_left_out_or_empty_names_no_guide(
    commanded: World, judge: FakeJudge, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("KBOAT_WRITING_GUIDES", raising=False)
    else:
        monkeypatch.setenv("KBOAT_WRITING_GUIDES", value)
    paths = ["--vault", str(commanded.vault), "--knowledge", str(commanded.base)]
    assert cli.main([*paths, "source", SLUG, "--today", TODAY]) == 0
    assert "writing_guide" not in judge.calls[0]["system_prompt"]


def test_the_phase_gives_the_guides_for_a_book_as_well(
    world: World, judge: FakeJudge, tmp_path: Path
) -> None:
    world.note.write_text(source(filed_date=TODAY), encoding="utf-8")
    world.book.write_text(book(), encoding="utf-8")
    guide = tmp_path / "guide.md"
    guide.write_text("Say it plainly.\n", encoding="utf-8")
    report, _ = run_phase(
        vault=world.vault,
        knowledge=world.base,
        today=TODAY,
        judging=judge,
        doubting=judge,
        checking=FakeRunner(),
        open_nblm=lambda: contextlib.nullcontext(Account()),
        guides=[guide],
    )
    assert [b["outcome"] for b in report["books"]] == ["distilled"]
    assert "Say it plainly." in judge.calls[0]["system_prompt"]
