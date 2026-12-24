"""One phase of the daily run, as a process of its own under a time limit.

A process rather than a call, since the scheduler starts no second run while one goes on:
a phase that hangs inside this one would end every later day's run too, and nothing can
cut a thread off.
"""

import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from types import FrameType
from typing import Any

# How long what is cut off has to clean up before it is killed. Taking back a source it had
# added to a notebook is several requests.
_GRACE_SECONDS = 60
# How much of a phase's stderr is kept, from its end.
_STDERR_CHARS = 4000


@dataclass(frozen=True)
class Ended:
    """How one phase ended."""

    phase: str
    # The command, to run by hand.
    command: str
    # None where it did not end by itself.
    exit_code: int | None
    # The JSON object it printed, or None where it printed nothing.
    report: dict[str, Any] | None
    stderr: str
    # Why it did not run its course, or what it printed is no report; None where neither.
    broke: str | None
    seconds: float
    # What it printed where that is no report, for the log.
    printed: str | None = None


def stop_on_sigterm() -> None:
    """Have a SIGTERM raise `SystemExit`, so that `launch` ends the phase it is in, and that
    phase able to clean up whatever started this process."""

    def leave(signum: int, frame: FrameType | None) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, leave)
    # A process started with SIGINT ignored hands that on to its phases, which then would not
    # hear `_cut_off`; one with a handler hands on the default.
    signal.signal(signal.SIGINT, signal.default_int_handler)


def launch(phase: str, argv: list[str], *, seconds: float) -> Ended:
    """Run `argv` to its end, or cut it off with all it started once `seconds` have passed.

    What a phase takes from the environment is this process's own.
    """
    started = time.monotonic()
    command = _by_hand(argv)

    def ended(
        exit_code: int | None,
        report: dict[str, Any] | None,
        stderr: str,
        broke: str | None,
        printed: str | None = None,
    ) -> Ended:
        took = round(time.monotonic() - started, 1)
        return Ended(phase, command, exit_code, report, stderr, broke, took, printed)

    try:
        # A session of its own, whose id is its group's, to signal the phase whole.
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return ended(None, None, "", f"could not be started: {exc}")
    with process:
        try:
            out, err = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            out, err = _cut_off(process)
            return ended(None, None, _tail(err), f"cut off after {seconds:.0f} s", out or None)
        except BaseException:
            _cut_off(process)
            raise
    report, broke = _read(out)
    return ended(process.returncode, report, _tail(err), broke, out if broke else None)


def _cut_off(process: subprocess.Popen[str]) -> tuple[str, str]:
    """End the phase and everything it started, and return what it had printed.

    SIGINT, since Python raises it in the main thread and so runs what cleans up, where a
    SIGTERM ends the process at once. What the phase does in other threads has only the
    grace to end in.
    """
    _signal(process, signal.SIGINT)
    # Read meanwhile, since a phase that fills a pipe waits for its reader.
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.communicate(timeout=_GRACE_SECONDS)
    # Whatever outlived the phase would hold its output open.
    _signal(process, signal.SIGKILL)
    return process.communicate()


def _signal(process: subprocess.Popen[str], signum: int) -> None:
    # macOS answers EPERM for a group that holds only a process not yet reaped.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signum)


def _read(out: str) -> tuple[dict[str, Any] | None, str | None]:
    if not out.strip():
        return None, None
    try:
        report = json.loads(out)
    except ValueError as exc:
        return None, f"what it printed is not JSON: {exc}"
    if not isinstance(report, dict):
        return None, "what it printed is not a report"
    return report, None


def _tail(text: str) -> str:
    return text.strip()[-_STDERR_CHARS:]


def _by_hand(argv: list[str]) -> str:
    """`argv` as a person types it: a console script by its name, a module by its script's.

    The run's day is left out, since the command may be run on a later one.
    """
    if "--today" in argv:
        at = argv.index("--today")
        argv = argv[:at] + argv[at + 2 :]
    if argv[:2] == [sys.executable, "-m"]:
        return shlex.join([argv[2].replace(".", "-"), *argv[3:]])
    return shlex.join([os.path.basename(argv[0]), *argv[1:]])
