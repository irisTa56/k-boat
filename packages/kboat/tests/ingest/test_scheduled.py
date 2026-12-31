"""Behavior tests for the unattended queue run: when it starts, and what it notifies."""

import json
import signal
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kboat.ingest import scheduled
from kboat.ingest.__main__ import START_WITHIN_SECONDS, main
from kboat.ingest.run import Outcome
from kboat.repos.catalogue import CATALOGUED
from kboat.repos.catalogue import Outcome as Catalogued
from kboat.routine.phase import _STOPS, Ended

LINE = scheduled.NOT_READY
DESCRIBED = {"notebooklm_id": "nb-1", "summary": "s", "topics": ["t"]}


@pytest.fixture(autouse=True)
def _undone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Undo what the command sets for its process: the vault's path and signal handlers."""
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", "elsewhere")
    before = {stop: signal.getsignal(stop) for stop in _STOPS}
    yield
    for stop, handler in before.items():
        signal.signal(stop, handler)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    (tmp_path / "Queue").mkdir()
    return tmp_path


@pytest.fixture
def waiting(vault: Path) -> Path:
    """A vault whose queue holds a capture."""
    (vault / "Queue" / "kboat-queue-1.md").write_text("[x](https://example.com/a)\n")
    return vault


def _ended(phase: str, exit_code: int | None = 0, report: Any = None, broke: Any = None) -> Ended:
    return Ended(phase, f"run {phase}", exit_code, report, "it said why", broke, 1.0)


def _entry(outcome: str, **more: Any) -> dict[str, Any]:
    note = {"note": DESCRIBED} if outcome == "ingested" else {}
    return {"outcome": outcome, "capture": "removed", "evidence": note, **more}


def _report(**changed: Any) -> dict[str, Any]:
    return {"captures": [], "repos": [], "anomalies": [], "log": "/l/i.json", **changed}


class _Launcher:
    """Ends each process as the test says, and well where it says nothing."""

    def __init__(self, *ends: Ended) -> None:
        self.ends = list(ends)
        self.launched: list[tuple[str, list[str], float]] = []

    def __call__(self, phase: str, argv: list[str], *, seconds: float) -> Ended:
        self.launched.append((phase, argv, seconds))
        for end in self.ends:
            if end.phase == phase:
                self.ends.remove(end)
                return end
        return _ended(phase, report=None if phase == "auth" else _report())


def _run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    vault: Path,
    *ends: Ended,
) -> tuple[int, str, _Launcher]:
    """The exit status, what was printed to notify, and what was started."""
    launcher = _Launcher(*ends)
    monkeypatch.setattr(scheduled, "launch", launcher)
    monkeypatch.setattr(scheduled, "AUTH_RETRY_SECONDS", 0)
    code = main(["run-scheduled", "--vault", str(vault), "--today", "2026-12-31"])
    return code, capsys.readouterr().out, launcher


def test_an_empty_queue_starts_nothing(monkeypatch, capsys, vault: Path) -> None:
    code, line, launcher = _run(monkeypatch, capsys, vault)
    assert (code, line, launcher.launched) == (0, "", [])


def test_a_capture_put_aside_earlier_starts_nothing(monkeypatch, capsys, vault: Path) -> None:
    (vault / "Queue" / "Failed").mkdir()
    (vault / "Queue" / "Failed" / "kboat-queue-1.md").write_text("[x](https://example.com/a)")
    code, line, launcher = _run(monkeypatch, capsys, vault)
    assert (code, line, launcher.launched) == (0, "", [])


def test_a_waiting_capture_is_ingested_under_a_fresh_login(
    monkeypatch, capsys, waiting: Path
) -> None:
    code, line, launcher = _run(monkeypatch, capsys, waiting)
    assert (code, line) == (0, "")
    (auth, login, _), (ingest, queue, seconds) = launcher.launched
    assert (auth, login[1:3], ingest) == ("auth", ["auth", "refresh"], "ingest")
    python = [sys.executable, "-P", "-m"]
    assert queue == [*python, "kboat.ingest", "queue", "--today", "2026-12-31"]
    # The rest is for the last source the queue run starts.
    assert seconds / 2 <= START_WITHIN_SECONDS <= seconds * 2 / 3


def test_a_queue_that_cannot_be_read_is_a_failure(monkeypatch, capsys, tmp_path: Path) -> None:
    code, line, launcher = _run(monkeypatch, capsys, tmp_path)
    assert (code, line, launcher.launched) == (1, "", [])


def test_a_login_that_fails_once_is_tried_again(monkeypatch, capsys, waiting: Path) -> None:
    code, _, launcher = _run(monkeypatch, capsys, waiting, _ended("auth", 1))
    assert code == 0
    assert [phase for phase, _, _ in launcher.launched] == ["auth", "auth", "ingest"]


def test_a_login_no_longer_good_leaves_the_queue_as_it_is(
    monkeypatch, capsys, waiting: Path
) -> None:
    ends = [_ended("auth", 1), _ended("auth", 1)]
    code, line, launcher = _run(monkeypatch, capsys, waiting, *ends)
    assert (code, line) == (1, "")
    assert [phase for phase, _, _ in launcher.launched] == ["auth", "auth"]


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(_ended("ingest", 1), id="no report"),
        pytest.param(_ended("ingest", None, broke="cut off after 3600 s"), id="cut off"),
        pytest.param(_ended("ingest", 1, _report()), id="the queue gone meanwhile"),
        pytest.param(_ended("ingest", 0, {"captures": None}), id="another shape"),
    ],
)
def test_an_ingest_that_did_not_run_its_course_is_a_failure(
    monkeypatch, capsys, waiting: Path, end: Ended
) -> None:
    code, line, _ = _run(monkeypatch, capsys, waiting, end)
    assert (code, line) == (1, "")


@pytest.mark.parametrize("outcome", Outcome)
def test_a_capture_is_notified_unless_its_source_can_be_read(
    monkeypatch, capsys, waiting: Path, outcome: Outcome
) -> None:
    settled = outcome not in (Outcome.RETRY, Outcome.NEEDS_HUMAN)
    entry = _entry(outcome.value, capture="removed" if settled else "failed")
    code, line, _ = _run(
        monkeypatch, capsys, waiting, _ended("ingest", 0, _report(captures=[entry]))
    )
    ready = outcome in (Outcome.INGESTED, Outcome.ALREADY_INGESTED)
    assert (code, line) == (0, "" if ready else f"{LINE}\n")


@pytest.mark.parametrize("outcome", Catalogued)
def test_a_repository_is_notified_unless_its_note_was_written(
    monkeypatch, capsys, waiting: Path, outcome: Catalogued
) -> None:
    entry = _entry(outcome.value, capture="removed" if outcome in CATALOGUED else "failed")
    _, line, _ = _run(monkeypatch, capsys, waiting, _ended("ingest", 0, _report(repos=[entry])))
    assert line == ("" if outcome in CATALOGUED else f"{LINE}\n")


@pytest.mark.parametrize(
    ("report", "told"),
    [
        # The next run takes it.
        pytest.param(_report(captures=[_entry("retry", capture="kept")]), False, id="kept"),
        # The next run takes it too, but nothing it does will take it out of the queue.
        pytest.param(_report(captures=[_entry("ingested", capture="stuck")]), True, id="stuck"),
        pytest.param(
            _report(captures=[_entry("ingested", evidence={"note": {"notebooklm_id": "nb"}})]),
            True,
            id="no description",
        ),
        pytest.param(
            _report(anomalies=[{"path": "Queue/x.md", "error": "not a capture name"}]),
            True,
            id="a file that is no capture",
        ),
    ],
)
def test_what_is_notified_besides_the_outcomes(
    monkeypatch, capsys, waiting: Path, report: dict[str, Any], told: bool
) -> None:
    _, line, _ = _run(monkeypatch, capsys, waiting, _ended("ingest", 0, report))
    assert line == (f"{LINE}\n" if told else "")


def test_a_page_s_words_reach_the_log_alone(monkeypatch, capsys, waiting: Path) -> None:
    entry = _entry("blocked", reason="a page's words", url="https://example.com/a")
    monkeypatch.setattr(
        scheduled, "launch", _Launcher(_ended("ingest", 0, _report(captures=[entry])))
    )
    assert main(["run-scheduled", "--vault", str(waiting)]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"{LINE}\n"
    assert "/l/i.json" in captured.err
    assert json.dumps(entry) not in captured.err
