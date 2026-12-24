"""What is left of a run that is stopped part way, of a phase that could not look, and of
where a phase takes its code from."""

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
from kboat.routine.phase import Ended, launch
from kboat.routine.run import run

from .world import QUIET, Launcher, distilled, ended, filled

TODAY = "2026-12-25"
_GRACE = 2.5

# `kboat-routine` as a terminal starts it, its first two phases ending at once and its third
# running what the test gives.
_ROUTINE = f"""
import signal, sys

signal.signal(signal.SIGHUP, signal.HANGUP)

import kboat.routine.phase
from kboat.routine import __main__ as cli

kboat.routine.phase._GRACE_SECONDS = {_GRACE}
real = cli.launch
code, at_work, asked, cleaned = sys.argv[1:5]


def stood_in(phase, argv, *, seconds):
    if phase in ("doctor", "auth"):
        report = {QUIET!r}[phase] | {{"mark": "ended-" + phase}}
        quick = f"import json; print(json.dumps({{report!r}}))"
        return real(phase, [sys.executable, "-c", quick], seconds=30)
    return real(phase, [sys.executable, "-c", code, at_work, asked, cleaned], seconds=60)


cli.launch = stood_in
raise SystemExit(cli.main(sys.argv[5:]))
"""

# A phase that takes a moment to clean up once it is asked to end.
_TIDY = """
import os, sys, time
from pathlib import Path

at_work, asked, cleaned = map(Path, sys.argv[1:])
try:
    at_work.with_suffix(".part").write_text(str(os.getpid()))
    at_work.with_suffix(".part").rename(at_work)
    time.sleep(30)
finally:
    asked.write_text("asked")
    time.sleep(1.5)
    cleaned.write_text("cleaned up")
"""

# A phase that no signal asking it to end reaches.
_DEAF = """
import os, signal, sys, time
from pathlib import Path

for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(signum, signal.SIG_IGN)
at_work = Path(sys.argv[1])
at_work.with_suffix(".part").write_text(str(os.getpid()))
at_work.with_suffix(".part").rename(at_work)
time.sleep(30)
"""


# A phase that ends by itself after a moment.
_BRIEF = """
import os, sys, time
from pathlib import Path

at_work, asked, cleaned = map(Path, sys.argv[1:])
at_work.with_suffix(".part").write_text(str(os.getpid()))
at_work.with_suffix(".part").rename(at_work)
time.sleep(0.5)
cleaned.write_text("ran to its end")
"""


class _Routine:
    def __init__(self, tmp_path: Path, code: str, hangup: str) -> None:
        self.logs = tmp_path / "logs"
        self.at_work = tmp_path / "at-work"
        self.asked = tmp_path / "asked"
        self.cleaned = tmp_path / "cleaned"
        (tmp_path / "vault").mkdir()
        self.stderr = tmp_path / "stderr"
        command = [sys.executable, "-c", _ROUTINE.replace("HANGUP", hangup), code]
        command += [str(self.at_work), str(self.asked), str(self.cleaned)]
        command += ["--vault", str(tmp_path / "vault"), "--today", TODAY]
        with self.stderr.open("wb") as stderr:
            self.process = subprocess.Popen(
                command,
                env=os.environ | {"KBOAT_LOG_DIR": str(self.logs)},
                stdout=subprocess.DEVNULL,
                stderr=stderr,
            )

    def until(self, path: Path) -> None:
        end = time.monotonic() + 10
        while not path.exists():
            assert time.monotonic() < end, f"{path.name} never came"
            time.sleep(0.02)

    def exit(self) -> int:
        try:
            return self.process.wait(timeout=_GRACE + 8)
        except subprocess.TimeoutExpired:
            pytest.fail("the command did not exit")

    def phase_alive(self) -> bool:
        # A moment for a phase that has ended to be reaped, far short of its clean-up.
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

    def make(code: str, *, hangup: str = "SIG_DFL") -> _Routine:
        started.append(_Routine(tmp_path, code, hangup))
        started[-1].until(started[-1].at_work)
        return started[-1]

    yield make
    for routine in started:
        routine.kill()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT], ids=["sigterm", "ctrl-c"])
def test_a_run_stopped_part_way_leaves_a_log(
    start: Callable[..., _Routine], signum: signal.Signals
) -> None:
    routine = start(_TIDY)
    routine.process.send_signal(signum)
    assert routine.exit() != 0

    logs = list(routine.logs.glob("routine-*.json"))
    assert logs, "no log was written"
    kept = json.dumps([json.loads(log.read_text(encoding="utf-8")) for log in logs])
    for told in ("ended-doctor", "ended-auth", "ingest", "refresh", "validate"):
        assert told in kept


def test_a_run_stopped_part_way_says_where_its_log_is(start: Callable[..., _Routine]) -> None:
    routine = start(_TIDY)
    routine.process.send_signal(signal.SIGTERM)
    assert routine.exit() != 0

    (log,) = routine.logs.glob("routine-*.json")
    assert f"log: {log}" in routine.stderr.read_text(encoding="utf-8").splitlines()


def test_a_run_started_with_hangups_ignored_goes_on_past_one(
    start: Callable[..., _Routine],
) -> None:
    routine = start(_BRIEF, hangup="SIG_IGN")
    routine.process.send_signal(signal.SIGHUP)

    assert routine.exit() == 0
    assert routine.cleaned.exists()


def test_a_hangup_has_the_phase_clean_up_and_end(start: Callable[..., _Routine]) -> None:
    routine = start(_TIDY)
    routine.process.send_signal(signal.SIGHUP)
    assert routine.exit() != 0

    assert routine.cleaned.exists()
    assert not routine.phase_alive()


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["sigint", "sigterm"])
def test_a_second_signal_does_not_cut_the_phase_s_grace_short(
    start: Callable[..., _Routine], signum: signal.Signals
) -> None:
    routine = start(_TIDY)
    routine.process.send_signal(signum)
    routine.until(routine.asked)
    routine.process.send_signal(signum)
    assert routine.exit() != 0

    assert routine.cleaned.exists()
    assert not routine.phase_alive()


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["sigint", "sigterm"])
def test_a_second_signal_still_ends_a_phase_that_ignores_them(
    start: Callable[..., _Routine], signum: signal.Signals
) -> None:
    routine = start(_DEAF)
    routine.process.send_signal(signum)
    time.sleep(0.5)
    routine.process.send_signal(signum)
    assert routine.exit() != 0

    assert not routine.phase_alive()


def _health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: Ended) -> list[str]:
    """The health phase's command after a phase ended as `end`."""
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    launcher = Launcher(end)
    assert run(TODAY, launcher, retry_s=0) is not None
    return dict(launcher.launched)["notebooks"]


_FAILED = {"state": "failed", "reason": "it broke"}
_FLAGS = {"ingest": "--backfill", "distill": "--distill", "pick": "--pick"}
_UNREAD = {"slug": "s", "outcome": "not_read", "why": "it could not be looked into"}


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(ended("distill", 1, stopped="why"), id="distill stopped"),
        pytest.param(
            ended("distill", sources=[distilled("not_distilled", notebook=None)]),
            id="distill never looked",
        ),
        pytest.param(
            ended("distill", sources=[distilled("not_distilled", notebook=_FAILED)]),
            id="distill s look failed",
        ),
        pytest.param(ended("pick", 1, stopped="why"), id="pick stopped"),
        pytest.param(ended("pick", notebooklm="why"), id="pick without NotebookLM"),
        pytest.param(ended("ingest", backfill=[filled("retry")]), id="ingest backfill to retry"),
        pytest.param(
            ended("ingest", backfill=[filled("needs_human")]), id="ingest backfill needs a human"
        ),
        pytest.param(ended("pick", reads=[_UNREAD]), id="pick could not look into a read"),
    ],
)
def test_a_phase_that_could_not_look_is_not_said_to_have_found_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: Ended
) -> None:
    assert _FLAGS[end.phase] not in _health(tmp_path, monkeypatch, end)


_LOST = {"state": "lost", "reason": "empty"}
_NAMED = {"slug": "ffffffffffff", "state": "gone", "reason": "why"}


@pytest.mark.parametrize(
    ("end", "slug"),
    [
        pytest.param(
            ended(
                "distill",
                1,
                stopped="why",
                sources=[distilled("not_distilled", notebook=_LOST)],
            ),
            "dddddddddddd",
            id="distill stopped",
        ),
        pytest.param(
            ended(
                "distill",
                sources=[
                    distilled("not_distilled", notebook=_LOST),
                    distilled("not_distilled", slug="abababababab", notebook=None),
                ],
            ),
            "dddddddddddd",
            id="distill beside one never looked at",
        ),
        pytest.param(
            ended("pick", 1, stopped="why", notebooks=[_NAMED]),
            "ffffffffffff",
            id="pick stopped",
        ),
        pytest.param(
            ended("pick", notebooklm="why", notebooks=[_NAMED]),
            "ffffffffffff",
            id="pick without NotebookLM",
        ),
        pytest.param(
            ended("ingest", backfill=[filled("lost"), filled("retry")]),
            "cccccccccccc",
            id="ingest beside one to retry",
        ),
        pytest.param(
            ended("pick", reads=[_UNREAD], notebooks=[_NAMED]),
            "ffffffffffff",
            id="pick beside a read not looked into",
        ),
    ],
)
def test_what_such_a_phase_did_name_is_still_passed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: Ended, slug: str
) -> None:
    command = _health(tmp_path, monkeypatch, end)
    assert command[command.index(_FLAGS[end.phase]) + 1] == slug


@pytest.mark.parametrize("outcome", ["distilled", "deferred"])
def test_a_distillation_that_looked_and_lost_nothing_says_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    end = ended("distill", sources=[distilled(outcome, notebook=None)])
    command = _health(tmp_path, monkeypatch, end)
    assert command[command.index("--distill") + 1] == "none"


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(ended("ingest", backfill=[filled("filled")]), id="ingest"),
        pytest.param(
            ended("pick", reads=[{"slug": "s", "outcome": "read", "why": None}]), id="pick"
        ),
    ],
)
def test_a_phase_that_looked_into_all_of_them_and_lost_nothing_says_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, end: Ended
) -> None:
    command = _health(tmp_path, monkeypatch, end)
    assert command[command.index(_FLAGS[end.phase]) + 1] == "none"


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

    end = launch("doctor", argv("doctor", TODAY, {}), seconds=30)

    assert not ran.exists()
    assert end.command == "kboat-doctor"
    assert end.report is not None


def test_a_phase_is_cut_off_though_a_process_that_left_its_session_holds_its_output(
    tmp_path: Path,
) -> None:
    named = tmp_path / "pid"
    phase = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
        "start_new_session=True); "
        "open(sys.argv[1], 'w').write(str(p.pid)); time.sleep(30)"
    )
    # In a process of its own, so that a wait without limit can be given up on.
    code = (
        "import sys, kboat.routine.phase as p; p._GRACE_SECONDS = 1; "
        f"end = p.launch('distill', [sys.executable, '-c', {phase!r}, sys.argv[1]], seconds=1.5); "
        "print(end.broke)"
    )
    command = [sys.executable, "-c", code, str(named)]
    try:
        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as routine:
            try:
                out, _ = routine.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                routine.kill()
                pytest.fail("`launch` did not return")
        assert "cut off" in out
    finally:
        if named.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(named.read_text()), signal.SIGKILL)
