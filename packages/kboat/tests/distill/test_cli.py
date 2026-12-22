"""The `kboat-distill` command: its report, its log and its exit codes."""

import contextlib
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.distill import __main__ as cli
from kboat.distill.run import distil_source
from kboat.nblm import NotebookLM

from ..fake_runner import FakeRunner
from .world import ARTICLE, SLUG, TODAY, Account, World, extraction, reconciliation, source


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        yield Account()

    def runner(_command: str, *, model: str = "", timeout: float = 0) -> FakeRunner:
        return FakeRunner(extraction(), reconciliation()) if model else FakeRunner(ARTICLE)

    monkeypatch.setattr(cli, "open_notebooklm", opened)
    monkeypatch.setattr(cli, "call_runner", runner)
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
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
    assert [c["purpose"] for c in shown["calls"]] == ["article", "extract", "reconcile"]
    assert "answer" not in shown["calls"][1]
    assert "## Observations" in logged["created"][0]["text"]
    assert logged["calls"][1]["answer"]["concepts"]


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


def test_no_knowledge_base_named_is_a_usage_error(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KBOAT_KNOWLEDGE_PATH", raising=False)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--vault", str(world.vault), "source", SLUG])
    assert exc.value.code == 2


def test_a_note_is_approved_by_a_title_it_can_carry(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    approved: list[list[str]] = []

    def watched(*args: Any, **kw: Any) -> dict[str, Any]:
        approved.append(kw["approved"])
        return distil_source(*args, **kw)

    monkeypatch.setattr(cli, "distil_source", watched)
    assert call(world, "--create", "Huge page", "--create", "Page table") == 0
    assert approved == [["Huge page", "Page table"]]
    with pytest.raises(SystemExit) as exc:
        call(world, "--create", "A/B")
    assert exc.value.code == 2
    assert "A/B" in capsys.readouterr().err
