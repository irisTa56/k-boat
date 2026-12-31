"""One phase as a process of its own: what is kept of its end, and that it ends."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from kboat.routine.order import argv
from kboat.routine.phase import _KILLED_SECONDS, launch

from .limit import LIMIT, pass_limit_once_written, written


@pytest.fixture(autouse=True)
def _hears_sigint() -> Iterator[None]:
    """As `kboat-routine` sets it: a phase of a process that ignores SIGINT, as one a shell
    script starts with `&` does, ignores it too."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_a_report_and_an_exit_are_kept() -> None:
    code = "import sys; print('{\"a\": 1}'); print('told', file=sys.stderr); sys.exit(1)"
    end = launch("refresh", _python(code), seconds=30)
    assert (end.exit_code, end.report, end.stderr, end.broke) == (1, {"a": 1}, "told", None)


@pytest.mark.parametrize("printed", ["not json", "[1]"])
def test_a_stdout_that_is_no_report_breaks_the_phase(printed: str) -> None:
    end = launch("refresh", _python(f"print({printed!r})"), seconds=30)
    assert end.report is None
    assert end.broke is not None


def test_a_phase_that_prints_nothing_has_no_report_and_did_not_break() -> None:
    end = launch("auth", _python("pass"), seconds=30)
    assert (end.exit_code, end.report, end.broke) == (0, None, None)


def test_a_byte_that_is_no_text_does_not_break_the_run() -> None:
    code = "import sys; sys.stderr.buffer.write(b'told \\xff'); print('{}')"
    end = launch("refresh", _python(code), seconds=30)
    assert (end.exit_code, end.report, end.broke) == (0, {}, None)
    assert end.stderr.startswith("told")


def test_the_end_of_a_long_stderr_is_what_is_kept() -> None:
    code = "import sys; sys.stderr.write('first' + 'x' * 100_000 + 'last')"
    end = launch("refresh", _python(code), seconds=30)
    assert end.stderr.endswith("last")
    assert "first" not in end.stderr


def test_the_command_kept_is_what_a_person_types_on_any_day() -> None:
    module = argv("doctor", "2026-12-25")[:-1]
    phase = [*module, "json.tool", "--today", "2026-12-25", "--help"]
    assert launch("refresh", phase, seconds=30).command == "json-tool --help"
    beside = [str(Path(sys.executable)), "-c", "'a b'"]
    assert (
        launch("auth", beside, seconds=30).command
        == f"{Path(sys.executable).name} -c ''\"'\"'a b'\"'\"''"
    )


def test_a_command_that_is_not_there_breaks_the_phase(tmp_path: Path) -> None:
    end = launch("auth", [str(tmp_path / "nothing")], seconds=30)
    assert end.exit_code is None
    assert end.broke is not None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone(pid: int) -> bool:
    until = time.monotonic() + 5
    while _alive(pid):
        if time.monotonic() > until:
            return False
        time.sleep(0.02)
    return True


def _since_written(path: Path) -> float:
    return time.time() - path.stat().st_mtime


def _parent(before: str = "", *, own_session: bool = False) -> str:
    """The code of a phase that starts a child holding the same stdout. The child runs
    `before`, and then names itself in a file."""
    child = (
        f"import os, sys, time; {before}"
        "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
    )
    return (
        "import subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', {child!r}, sys.argv[1]], "
        f"start_new_session={own_session}); time.sleep(60)"
    )


def test_a_phase_is_cut_off_once_its_seconds_have_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An interpreter still starting can swallow the SIGINT, and is then killed.
    monkeypatch.setattr("kboat.routine.phase._GRACE_SECONDS", 0.3)
    end = launch("distill", _python("import time; time.sleep(60)"), seconds=0.2)
    assert end.broke is not None
    assert "cut off" in end.broke
    assert 0.2 <= end.seconds < 30


def test_a_phase_past_its_time_is_cut_off_with_what_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = tmp_path / "pid"
    pass_limit_once_written(monkeypatch, named)
    end = launch("distill", [*_python(_parent()), str(named)], seconds=LIMIT)
    assert _since_written(named) < 10
    assert end.broke is not None
    assert "cut off" in end.broke
    assert _gone(int(named.read_text()))


def test_a_run_that_is_told_to_stop_takes_its_phase_with_it(tmp_path: Path) -> None:
    named = tmp_path / "pid"
    code = (
        "import sys; from kboat.routine.phase import launch, end_phase_when_stopped; end_phase_when_stopped(); "
        f"launch('distill', [sys.executable, '-c', {_parent()!r}, sys.argv[1]], seconds=60)"
    )
    with subprocess.Popen([*_python(code), str(named)]) as routine:
        until = time.monotonic() + 30
        while not written(named):
            assert time.monotonic() < until
            time.sleep(0.02)
        routine.send_signal(signal.SIGTERM)
        assert routine.wait(timeout=30) != 0
    assert _gone(int(named.read_text()))


# Deaf to each signal that asks a process to end.
_DEAF = (
    "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "signal.signal(signal.SIGINT, signal.SIG_IGN); "
)


@pytest.mark.parametrize("deaf_phase", [False, True], ids=["what it started", "and the phase"])
def test_what_will_not_end_when_asked_is_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deaf_phase: bool
) -> None:
    monkeypatch.setattr("kboat.routine.phase._GRACE_SECONDS", 0.3)
    named = tmp_path / "pid"
    pass_limit_once_written(monkeypatch, named)
    code = _parent(_DEAF)
    if deaf_phase:
        code = _DEAF + code
    end = launch("distill", [*_python(code), str(named)], seconds=LIMIT)
    assert _since_written(named) < 10
    assert end.broke is not None
    assert _gone(int(named.read_text()))


def test_what_a_phase_cut_off_had_printed_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = tmp_path / "said"
    pass_limit_once_written(monkeypatch, said)
    code = (
        "import sys, time; print('said', flush=True); "
        "print('where', file=sys.stderr, flush=True); "
        "open(sys.argv[1], 'w').write('said'); time.sleep(60)"
    )
    end = launch("distill", [*_python(code), str(said)], seconds=LIMIT)
    assert end.broke is not None
    assert "cut off" in end.broke
    assert end.printed == "said\n"
    assert end.stderr.startswith("where")


def test_a_process_that_left_the_phase_s_group_does_not_hold_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kboat.routine.phase._GRACE_SECONDS", 0.3)
    # What the run is held for in production, since the test's own wait is shorter.
    assert _KILLED_SECONDS < 10
    monkeypatch.setattr("kboat.routine.phase._KILLED_SECONDS", 0.2)
    named = tmp_path / "pid"
    waits = pass_limit_once_written(monkeypatch, named)
    code = "print('said \u00e9', flush=True); " + _parent(own_session=True)
    end = launch("distill", [*_python(code), str(named)], seconds=LIMIT)
    os.kill(int(named.read_text()), signal.SIGKILL)
    assert _since_written(named) < 10
    # By value, since the tests that wait out a grace would pass with a shorter one too.
    assert waits == [0.3, 0.2]
    assert end.broke is not None
    assert "cut off" in end.broke
    assert end.printed == "said \u00e9\n"


# Says in one file that it is at work, and in another that it cleaned up after itself, which
# takes it a moment and which it does only where it is asked to end.
_TIDY = """\
import sys, time
from pathlib import Path

try:
    Path(sys.argv[1]).write_text("at work")
    time.sleep(60)
except KeyboardInterrupt:
    time.sleep(0.2)
    Path(sys.argv[2]).write_text("cleaned up")
"""


def test_a_phase_past_its_time_gets_to_clean_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_work, cleaned = tmp_path / "at-work", tmp_path / "cleaned"
    pass_limit_once_written(monkeypatch, at_work)
    end = launch("distill", [*_python(_TIDY), str(at_work), str(cleaned)], seconds=LIMIT)
    assert end.broke is not None
    assert "cut off" in end.broke
    assert at_work.exists()
    assert cleaned.exists()


def test_a_phase_that_says_much_as_it_cleans_up_gets_to_the_end_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kboat.routine.phase._GRACE_SECONDS", 20)
    at_work, cleaned = tmp_path / "at-work", tmp_path / "cleaned"
    pass_limit_once_written(monkeypatch, at_work)
    # More than a pipe holds unread.
    says_much = _TIDY.replace("time.sleep(0.2)", "print('x' * 1_000_000, flush=True)")
    assert says_much != _TIDY
    launch("distill", [*_python(says_much), str(at_work), str(cleaned)], seconds=LIMIT)
    assert cleaned.exists()


def test_a_phase_of_a_run_that_is_told_to_stop_gets_to_clean_up(tmp_path: Path) -> None:
    at_work, cleaned = tmp_path / "at-work", tmp_path / "cleaned"
    code = (
        "import sys; from kboat.routine.phase import launch, end_phase_when_stopped; end_phase_when_stopped(); "
        f"launch('distill', [sys.executable, '-c', {_TIDY!r}, *sys.argv[1:]], seconds=60)"
    )
    with subprocess.Popen([*_python(code), str(at_work), str(cleaned)]) as routine:
        until = time.monotonic() + 30
        while not written(at_work):
            assert time.monotonic() < until
            time.sleep(0.02)
        routine.send_signal(signal.SIGTERM)
        assert routine.wait(timeout=30) != 0
    assert cleaned.exists()
