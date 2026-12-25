"""What a run says it told a person: a page's words quiet nothing, and a stopped run told
nothing."""

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from kboat.distill.run import distil_book, distil_source
from kboat.lock import VaultLockedError, vault_lock
from kboat.routine.phase import Ended
from kboat.routine.run import run
from kboat.routine.verdict import judge

from ..distill import world as reading
from ..fake_runner import FakeRunner
from .world import Launcher, capture, distilled, ended

TODAY = "2026-12-25"
REFUSAL = str(VaultLockedError({"pid": 1, "started": "2026-12-25T06:00:00", "path": "/v/lock"}))


def _reading(kind: str, reason: str) -> Ended:
    return ended("distill", 0, **{kind: [distilled("not_distilled", reason=reason)]})


@pytest.mark.parametrize("kind", ["sources", "books"])
@pytest.mark.parametrize(
    "reason",
    [
        pytest.param(
            "a wall, not the article: the page only says 'this vault is locked by its owner'",
            id="words of the refusal",
        ),
        pytest.param(
            "a wall, not the article: the vault was not written: vault is locked by pid 1",
            id="a whole refusal copied",
        ),
    ],
)
def test_a_page_s_words_do_not_pass_for_a_held_lock(kind: str, reason: str) -> None:
    [found] = judge(_reading(kind, reason))
    assert found.notify


@pytest.mark.parametrize("kind", ["sources", "books"])
@pytest.mark.parametrize(
    "told",
    [
        "another distillation is running",
        "the vault was not written",
        "stopped after the review was written",
    ],
)
def test_a_reading_a_held_lock_refused_is_quiet(kind: str, told: str) -> None:
    [found] = judge(_reading(kind, f"{told}: {REFUSAL}"))
    assert not found.notify


@pytest.mark.usefixtures("brief_lock_wait")
@pytest.mark.parametrize("kind", ["sources", "books"])
def test_a_distillation_that_meets_a_held_vault_as_it_writes_is_quiet(
    tmp_path: Path, kind: str
) -> None:
    world = reading.World(tmp_path)
    world.book.write_text(reading.book(), encoding="utf-8")
    judging = reading.FakeJudge(reading.extraction(), reading.reconciliation())
    given: dict[str, Any] = {
        "vault": world.vault,
        "knowledge": world.base,
        "today": reading.TODAY,
        "judging": judging,
        "doubting": judging,
    }
    before = world.snapshot()
    with vault_lock(world.vault):
        if kind == "books":
            report = distil_book(reading.ASIN, **given)
        else:
            report = distil_source(
                reading.SLUG,
                **given,
                checking=FakeRunner(reading.ARTICLE),
                open_nblm=lambda: contextlib.nullcontext(reading.Account()),
            )
    # The model judged, so the refusal is the write's.
    assert (report["outcome"], bool(judging.calls)) == ("not_distilled", True), report
    assert world.snapshot() == before

    [found] = judge(ended("distill", 0, **{kind: [report]}))

    assert not found.notify, found.text


def test_a_run_that_is_stopped_logs_that_nothing_was_notified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    launcher = Launcher(ended("ingest", captures=[capture("needs_human")]))

    def stopped(phase: str, argv: list[str], *, seconds: float) -> Ended:
        if phase == "distill":
            raise SystemExit(143)
        return launcher(phase, argv, seconds=seconds)

    with pytest.raises(SystemExit):
        run(tmp_path, TODAY, stopped, retry_s=0)

    [log] = (tmp_path / "logs").glob("routine-*.json")
    kept: dict[str, Any] = json.loads(log.read_text(encoding="utf-8"))
    assert [(f["phase"], f["notify"]) for f in kept["findings"]] == [
        ("ingest", True),
        # The one the run was stopped in.
        ("distill", True),
    ]
    assert kept["notified"] is None


def _log_of(tmp_path: Path) -> dict[str, Any]:
    [log] = (tmp_path / "logs").glob("routine-*.json")
    return json.loads(log.read_text(encoding="utf-8"))


@pytest.mark.parametrize("stop", [SystemExit(143), KeyboardInterrupt()], ids=["exit", "interrupt"])
def test_a_run_stopped_while_waiting_for_the_vault_logs_that_nothing_was_notified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: BaseException
) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))

    def waiting(vault: Path, *, wait_s: float) -> None:
        raise stop

    monkeypatch.setattr("kboat.routine.run.vault_lock", waiting)
    with pytest.raises(type(stop)):
        run(tmp_path, TODAY, Launcher(ended("ingest", captures=[capture("needs_human")])))

    assert _log_of(tmp_path)["notified"] is None


@pytest.mark.parametrize("taken", [True, False], ids=["report written", "report refused"])
def test_a_run_that_ends_logs_the_line_it_notified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    if taken:
        (tmp_path / "Reviews").mkdir()
    launcher = Launcher(ended("ingest", captures=[capture("needs_human")]))

    told = run(tmp_path, TODAY, launcher, wait_s=0.01, retry_s=0)

    assert told is not None
    assert (tmp_path / "Reviews" / f"{TODAY}.md").exists() is taken
    assert _log_of(tmp_path)["notified"] == told
