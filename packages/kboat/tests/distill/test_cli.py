"""The `kboat-distill` command: its report, its log and its exit codes."""

import contextlib
import json
import shutil
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from kboat import judgement
from kboat.distill import __main__ as cli
from kboat.lock import vault_lock
from kboat.nblm import NotebookLM

from ..fake_runner import FakeRunner
from .test_deferred import kinds, made
from .world import (
    ARTICLE,
    ASIN,
    SLUG,
    TODAY,
    Account,
    FakeJudge,
    World,
    book,
    doubts,
    extraction,
    reconciliation,
    source,
)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        yield Account()

    def runner(_command: str, *, model: str = "", **_: object) -> FakeRunner:
        return FakeJudge(extraction(), reconciliation()) if model else FakeRunner(ARTICLE)

    monkeypatch.setattr(cli, "open_notebooklm", opened)
    monkeypatch.setattr(cli, "call_runner", runner)
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("KBOAT_WRITING_GUIDES", raising=False)
    return World(tmp_path)


def call(world: World, *args: str, slug: str = SLUG) -> int:
    paths = ["--vault", str(world.vault), "--knowledge", str(world.base)]
    return cli.main([*paths, "source", slug, "--today", TODAY, *args])


def test_the_printed_report_leaves_the_texts_to_the_log(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert call(world, "--dry-run") == 0
    shown: dict[str, Any] = json.loads(capsys.readouterr().out)
    logged = json.loads(Path(shown["log"]).read_text(encoding="utf-8"))
    assert shown["outcome"] == "dry_run"
    assert [set(note) for note in shown["created"]] == [{"title", "why"}]
    purposes = ["article", "extract", "check_drawn", "reconcile", "check_placed"]
    assert [c["purpose"] for c in shown["calls"]] == purposes
    assert "answer" not in shown["calls"][1]
    assert "## Observations" in logged["created"][0]["text"]
    assert logged["calls"][1]["answer"]["drawn"]["concepts"]


@pytest.mark.parametrize("command", [("source", SLUG), ("book", ASIN), ("run",)])
@pytest.mark.parametrize(
    ("asked", "writer"), [((), "opus"), (("--model", "haiku"), "haiku")], ids=["default", "asked"]
)
def test_what_one_model_writes_sonnet_checks_at_high_effort(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    command: tuple[str, ...],
    asked: tuple[str, ...],
    writer: str,
) -> None:
    world.book.write_text(book(), encoding="utf-8")
    if command == ("run",):
        world.note.write_text(source(distill="false"), encoding="utf-8")
    writing = FakeJudge(extraction(), reconciliation())
    checking = FakeRunner(doubts(), doubts())
    made: dict[tuple[str, str | None, float], FakeRunner] = {
        (writer, None, cli.JUDGING_SECONDS): writing,
        ("sonnet", "high", cli.JUDGING_SECONDS): checking,
        ("haiku", None, judgement.CALL_SECONDS): FakeRunner(ARTICLE),
    }

    def runner(*, model: str, effort: str | None, timeout: float, **_: object) -> FakeRunner:
        return made[model, effort, timeout]

    monkeypatch.setattr(judgement, "SdkRunner", runner)
    monkeypatch.setattr(cli, "call_runner", judgement.call_runner)
    assert whole(world, *command, *asked) == 0
    assert (len(writing.calls), len(writing.checks), len(checking.calls)) == (2, 0, 2)


def test_a_source_that_was_distilled_exits_0_and_names_the_review(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert call(world) == 0
    assert json.loads(capsys.readouterr().out)["review"] == f"Reviews/{TODAY}.md"


def test_a_source_that_was_not_exits_1_with_its_report(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.note.write_text(source(filed_date=TODAY), encoding="utf-8")
    assert call(world) == 1
    assert json.loads(capsys.readouterr().out)["outcome"] == "not_distilled"


def test_a_slug_no_note_stands_at_is_a_usage_error(world: World) -> None:
    with pytest.raises(SystemExit) as exc:
        call(world, slug="nowhere")
    assert exc.value.code == 2


@pytest.mark.parametrize("unread", ["absent", "refused"])
def test_a_sources_folder_that_cannot_be_read_is_reported_not_a_usage_error(
    world: World, capsys: pytest.CaptureFixture[str], unread: str
) -> None:
    folder = world.note.parent
    if unread == "absent":
        shutil.rmtree(folder)
    else:
        folder.chmod(0o000)
    try:
        code = call(world)
    finally:
        if unread == "refused":
            folder.chmod(0o755)

    assert code == 1
    shown: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert (shown["outcome"], shown["calls"]) == ("not_distilled", [])
    assert "Sources" in shown["reason"]


def test_no_knowledge_base_named_is_a_usage_error(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KBOAT_KNOWLEDGE_PATH", raising=False)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--vault", str(world.vault), "source", SLUG])
    assert exc.value.code == 2


def whole(world: World, *command: str) -> int:
    paths = ["--vault", str(world.vault), "--knowledge", str(world.base)]
    return cli.main([*paths, *command, "--today", TODAY])


def test_a_whole_run_prints_what_its_reader_acts_on_and_logs_the_rest(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert whole(world, "run") == 0
    shown: dict[str, Any] = json.loads(capsys.readouterr().out)
    logged = json.loads(Path(shown["log"]).read_text(encoding="utf-8"))
    assert set(shown["lifecycle"]) == {"counts", "ambiguous", "anomalies"}
    assert (shown["stopped"], shown["lifecycle"]["counts"]["ripe"]) == (None, 1)
    (done,) = shown["sources"]
    assert (done["outcome"], done["review"]) == ("distilled", f"Reviews/{TODAY}.md")
    assert all(call["session_id"] and "answer" not in call for call in done["calls"])
    assert {call["model"] for call in done["calls"]} == {"model-1"}
    assert logged["sources"][0]["calls"][1]["answer"]["drawn"]["concepts"]
    assert logged["lifecycle"]["phase_b"]["ripe"][0]["slug"] == SLUG


def test_a_whole_run_exits_0_whatever_became_of_a_source(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "call_runner", lambda *_, **__: FakeJudge("overloaded"))
    assert whole(world, "run") == 0
    assert json.loads(capsys.readouterr().out)["sources"][0]["outcome"] == "not_distilled"


@pytest.mark.parametrize("folder", ["vault/Kindles", "base/concepts"])
def test_a_whole_run_exits_1_with_its_report_where_a_folder_could_not_be_read(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str], folder: str
) -> None:
    shutil.rmtree(tmp_path / folder)
    assert whole(world, "run") == 1
    assert json.loads(capsys.readouterr().out)["lifecycle"]


def test_a_whole_run_refused_the_vault_says_who_holds_it(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("kboat.lock.DEFAULT_WAIT_S", 0.05)
    with vault_lock(world.vault):
        assert whole(world, "run") == 1
    assert json.loads(capsys.readouterr().out)["status"] == "locked"


def test_a_whole_run_that_cannot_lock_prints_nothing_on_stdout(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(world.vault)
    assert whole(world, "run") == 1
    out, err = capsys.readouterr()
    assert (out, "vault lock unavailable" in err) == ("", True)


def test_one_book_is_distilled_by_its_asin(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.book.write_text(book(), encoding="utf-8")
    assert whole(world, "book", ASIN, "--dry-run") == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "dry_run"
    assert whole(world, "book", ASIN) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "distilled"
    with pytest.raises(SystemExit) as exc:
        whole(world, "book", "B000000000")
    assert exc.value.code == 2


def test_a_source_the_cap_left_unfinished_is_no_failure(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def runner(_command: str, *, model: str = "", **_: object) -> FakeRunner:
        placed = reconciliation(notes=made(*range(6)), related=[])
        return FakeJudge(kinds(6), placed) if model else FakeRunner(ARTICLE)

    monkeypatch.setattr(cli, "call_runner", runner)
    assert call(world) == 0
    assert json.loads(capsys.readouterr().out)["outcome"] == "deferred"
