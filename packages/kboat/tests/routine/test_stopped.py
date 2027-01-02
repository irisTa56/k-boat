"""What is left of a run that is stopped part way, and where a phase takes its code from."""

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from kboat.routine.order import argv
from kboat.routine.phase import launch

from .world import QUIET

TODAY = "2026-12-25"
# Longer than a phase that ends when asked takes to, however busy the machine.
_AMPLE = 30.0
_ASKING = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

# `kboat-routine` as a terminal starts it, its first two phases ending at once and its third
# running what the test gives.
_ROUTINE = f"""
import signal, sys

signal.signal(signal.SIGHUP, signal.HANGUP)

import kboat.routine.phase
from kboat.routine import __main__ as cli

kboat.routine.phase._GRACE_SECONDS = float(sys.argv[5])
real = cli.launch
code, at_work, asked, cleaned = sys.argv[1:5]


def stood_in(phase, argv, *, seconds):
    if phase == "sync":
        return real(phase, [sys.executable, "-c", ""], seconds=30)
    if phase in ("doctor", "auth"):
        report = {QUIET!r}[phase] | {{"mark": "ended-" + phase}}
        quick = f"import json; print(json.dumps({{report!r}}))"
        return real(phase, [sys.executable, "-c", quick], seconds=30)
    return real(phase, [sys.executable, "-c", code, at_work, asked, cleaned], seconds=60)


cli.launch = stood_in
raise SystemExit(cli.main(sys.argv[6:]))
"""

# A phase that takes `CLEANING` seconds to clean up once it is asked to end.
_TIDY = """
import os, sys, time
from pathlib import Path

at_work, asked, cleaned = map(Path, sys.argv[1:])
try:
    at_work.with_suffix(".part").write_text(str(os.getpid()))
    at_work.with_suffix(".part").rename(at_work)
    time.sleep(60)
except KeyboardInterrupt:
    asked.write_text("asked")
    time.sleep(CLEANING)
    cleaned.write_text("cleaned up")
"""


def _tidy(cleaning: float) -> str:
    return _TIDY.replace("CLEANING", str(cleaning))


# A phase that notes a signal asking it to end, and goes on.
_DEAF = """
import os, signal, sys, time
from pathlib import Path

at_work, asked = map(Path, sys.argv[1:3])
for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(signum, lambda signum, frame: asked.write_text("asked"))
at_work.with_suffix(".part").write_text(str(os.getpid()))
at_work.with_suffix(".part").rename(at_work)
time.sleep(60)
"""


# A phase that ends by itself once the test has written `asked`.
_BRIEF = """
import os, sys, time
from pathlib import Path

at_work, asked, cleaned = map(Path, sys.argv[1:])
at_work.with_suffix(".part").write_text(str(os.getpid()))
at_work.with_suffix(".part").rename(at_work)
while not asked.exists():
    time.sleep(0.01)
cleaned.write_text("ran to its end")
"""


class _Routine:
    def __init__(self, tmp_path: Path, code: str, hangup: str, grace: float) -> None:
        self.logs = tmp_path / "logs"
        self.at_work = tmp_path / "at-work"
        self.asked = tmp_path / "asked"
        self.cleaned = tmp_path / "cleaned"
        self.reviews = tmp_path / "vault" / "Reviews"
        self.reviews.mkdir(parents=True)
        self.stderr = tmp_path / "stderr"
        command = [sys.executable, "-c", _ROUTINE.replace("HANGUP", hangup), code]
        command += [str(self.at_work), str(self.asked), str(self.cleaned), str(grace)]
        command += ["--vault", str(tmp_path / "vault"), "--today", TODAY]
        with self.stderr.open("wb") as stderr:
            self.process = subprocess.Popen(
                command,
                env=os.environ | {"KBOAT_LOG_DIR": str(self.logs)},
                stdout=subprocess.DEVNULL,
                stderr=stderr,
            )

    def until(self, path: Path) -> None:
        end = time.monotonic() + 30
        while not path.exists():
            assert time.monotonic() < end, f"{path.name} never came"
            time.sleep(0.02)

    def exit(self) -> int:
        try:
            # Short of what a phase nobody ends sleeps for.
            return self.process.wait(timeout=40)
        except subprocess.TimeoutExpired:
            pytest.fail("the command did not exit")

    def phase_alive(self) -> bool:
        # A moment for a phase that has ended to be reaped, short of its clean-up.
        end = time.monotonic() + 0.3
        while time.monotonic() < end:
            try:
                os.kill(int(self.at_work.read_text()), 0)
            except ProcessLookupError:
                return False
            time.sleep(0.02)
        return True

    def kill(self) -> None:
        self.process.kill()
        self.process.wait(timeout=5)
        if self.at_work.exists():
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(int(self.at_work.read_text()), signal.SIGKILL)


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Callable[..., _Routine]]:
    started: list[_Routine] = []

    def make(code: str, *, hangup: str = "SIG_DFL", grace: float = _AMPLE) -> _Routine:
        started.append(_Routine(tmp_path, code, hangup, grace))
        started[-1].until(started[-1].at_work)
        return started[-1]

    yield make
    for routine in started:
        routine.kill()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT], ids=["sigterm", "ctrl-c"])
def test_a_run_stopped_part_way_leaves_a_log(
    start: Callable[..., _Routine], signum: signal.Signals
) -> None:
    routine = start(_tidy(0.1))
    routine.process.send_signal(signum)
    assert routine.exit() != 0

    (log,) = routine.logs.glob("routine-*.json")
    kept = json.loads(log.read_text(encoding="utf-8"))
    phases = {e["phase"]: e for e in kept["phases"]}
    assert list(phases) == ["doctor", "auth", "refresh"]
    assert kept["not_run"] == [
        *("studio", "distill", "pick", "notebooks", "validate"),
    ]
    for phase in ("doctor", "auth"):
        assert phases[phase]["report"]["mark"] == f"ended-{phase}"
    assert "stopped" in phases["refresh"]["broke"]
    # A report could wait for the vault past the time a stop is given.
    assert list(routine.reviews.iterdir()) == []


def test_a_run_stopped_part_way_says_where_its_log_is(start: Callable[..., _Routine]) -> None:
    routine = start(_tidy(0.1))
    routine.process.send_signal(signal.SIGTERM)
    assert routine.exit() != 0

    (log,) = routine.logs.glob("routine-*.json")
    assert f"log: {log}" in routine.stderr.read_text(encoding="utf-8").splitlines()


def test_a_run_started_with_hangups_ignored_goes_on_past_one(
    start: Callable[..., _Routine],
) -> None:
    routine = start(_BRIEF, hangup="SIG_IGN")
    routine.process.send_signal(signal.SIGHUP)
    routine.asked.write_text("sent")

    assert routine.exit() == 0
    assert routine.cleaned.exists()


def test_a_hangup_has_the_phase_clean_up_and_end(start: Callable[..., _Routine]) -> None:
    routine = start(_tidy(0.5))
    routine.process.send_signal(signal.SIGHUP)
    assert routine.exit() != 0

    assert routine.cleaned.exists()
    assert not routine.phase_alive()


# Slow, since the phase's clean-up below has to outlast a run that is ended at once.
@pytest.mark.slow
@pytest.mark.parametrize("signum", _ASKING, ids=lambda s: s.name.lower())
def test_a_second_signal_does_not_cut_the_phase_s_grace_short(
    start: Callable[..., _Routine], signum: signal.Signals
) -> None:
    # Long enough for a run that a second SIGINT ends to be gone before the phase is done. One
    # that a second SIGTERM or SIGHUP ends waits for the phase, so only the test below tells.
    routine = start(_tidy(1.0))
    routine.process.send_signal(signum)
    routine.until(routine.asked)
    routine.process.send_signal(signum)
    assert routine.exit() != 0

    assert routine.cleaned.exists()
    assert not routine.phase_alive()


@pytest.mark.parametrize("signum", _ASKING, ids=lambda s: s.name.lower())
def test_a_second_signal_still_ends_a_phase_that_ignores_them(
    start: Callable[..., _Routine], signum: signal.Signals
) -> None:
    routine = start(_DEAF, grace=0.5)
    routine.process.send_signal(signum)
    # On a busy machine the phase may be killed before it notes the first signal.
    end = time.monotonic() + 30
    while not routine.asked.exists() and routine.process.poll() is None:
        assert time.monotonic() < end, "the phase was never asked to end"
        time.sleep(0.02)
    routine.process.send_signal(signum)
    assert routine.exit() != 0

    assert not routine.phase_alive()


def test_a_phase_takes_no_code_from_the_directory_the_run_started_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("vault", "knowledge", "stray"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("KBOAT_KNOWLEDGE_PATH", str(tmp_path / "knowledge"))
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    ran = tmp_path / "ran"
    (tmp_path / "stray" / "json.py").write_text(f"open({str(ran)!r}, 'w').write('ran')\n")
    monkeypatch.chdir(tmp_path / "stray")

    end = launch("doctor", argv("doctor", TODAY), seconds=30)

    assert not ran.exists()
    assert end.command == "kboat-doctor"
    assert end.report is not None
