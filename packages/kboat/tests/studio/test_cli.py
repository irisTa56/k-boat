"""Behavior tests for the command (`kboat.studio.__main__`)."""

import contextlib
import json
import shlex
from collections.abc import Generator
from pathlib import Path

import pytest

from kboat import judgement
from kboat.nblm import NotebookLM, NotebookLMUnavailableError
from kboat.routine import order
from kboat.routine.phase import MODULE, by_hand
from kboat.studio import __main__ as cli

from ..distill.world import SLUG, TODAY, World
from ..fake_runner import FakeRunner
from .test_phase import Studio, faults


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(cli, "call_runner", lambda *_, **__: FakeRunner(faults()))
    return World(tmp_path)


def main(world: World) -> int:
    return cli.main(["--vault", str(world.vault), "run", "--check", "--today", TODAY])


# What the model says is wrong, which gives an answer away.
WHAT = "The right answer is the second choice."


def daily_args() -> list[str]:
    """What the daily run gives the command, after the module's name."""
    return order.argv("studio", TODAY, {})[len(MODULE) + 1 :]


def typed_args() -> list[str]:
    """What a person gives the command as the review shows it, after the script's name."""
    return shlex.split(by_hand(order.argv("studio", TODAY, {})))[1:]


def run_finding_a_fault(world: World, args: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(cli, "call_runner", lambda *_, **__: FakeRunner(faults((1, WHAT))))
    monkeypatch.setattr(cli, "open_notebooklm", lambda: contextlib.nullcontext(Studio()))
    return cli.main(["--vault", str(world.vault), *args])


def test_the_command_as_a_person_types_it_prints_no_words_on_a_fault(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_finding_a_fault(world, typed_args(), monkeypatch) == 0

    printed = capsys.readouterr()
    assert [e["slug"] for e in json.loads(printed.out)["quizzes"]] == [SLUG]
    assert WHAT not in printed.out + printed.err


def test_the_command_the_daily_run_starts_prints_what_is_wrong(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_finding_a_fault(world, daily_args(), monkeypatch) == 0

    [entry] = json.loads(capsys.readouterr().out)["quizzes"]
    assert [f["what"] for f in entry["check"]["faults"]] == [WHAT]


def test_a_run_prints_its_report_and_logs_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "open_notebooklm", lambda: contextlib.nullcontext(Studio()))

    assert main(world) == 0

    shown = json.loads(capsys.readouterr().out)
    assert [(e["slug"], e["outcome"]) for e in shown["quizzes"]] == [(SLUG, "made")]
    logged = json.loads(Path(shown.pop("log")).read_text(encoding="utf-8"))
    [call] = logged["quizzes"][0].pop("calls")
    assert call["answer"] == faults()
    [cut] = shown["quizzes"][0].pop("calls")
    assert (cut["purpose"], "answer" in cut) == ("check_quiz", False)
    assert logged == shown


def test_sonnet_checks_a_quiz_at_high_effort(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    checking = FakeRunner(faults())
    made: dict[tuple[str, str | None, float], FakeRunner] = {("sonnet", "high", 300): checking}

    def runner(*, model: str, effort: str | None, timeout: float, **_: object) -> FakeRunner:
        return made[model, effort, timeout]

    monkeypatch.setattr(judgement, "SdkRunner", runner)
    monkeypatch.setattr(cli, "call_runner", judgement.call_runner)
    monkeypatch.setattr(cli, "open_notebooklm", lambda: contextlib.nullcontext(Studio()))

    assert main(world) == 0
    assert len(checking.calls) == 1


def test_a_run_that_could_not_open_notebooklm_exits_1_with_its_report(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextlib.contextmanager
    def closed() -> Generator[NotebookLM]:
        raise NotebookLMUnavailableError("no session")
        yield

    monkeypatch.setattr(cli, "open_notebooklm", closed)

    assert main(world) == 1
    assert "no session" in json.loads(capsys.readouterr().out)["stopped"]


def test_a_run_that_could_not_read_the_reviews_folder_exits_1_with_its_report(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "open_notebooklm", lambda: contextlib.nullcontext(Studio()))
    (world.vault / "Reviews").rmdir()

    assert main(world) == 1
    anomalies = json.loads(capsys.readouterr().out)["anomalies"]
    assert [a["path"] for a in anomalies] == ["Reviews"]


def test_a_run_that_could_not_read_one_review_exits_0_and_names_it(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "open_notebooklm", lambda: contextlib.nullcontext(Studio()))
    (world.vault / "Reviews" / "2026-06-05.md").write_bytes(b"\xff")

    assert main(world) == 0
    anomalies = json.loads(capsys.readouterr().out)["anomalies"]
    assert [a["path"] for a in anomalies] == ["Reviews/2026-06-05.md"]
