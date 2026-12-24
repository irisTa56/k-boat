"""The daily run: its phases one after another, and the log of how each ended."""

import json
import sys
import time
from dataclasses import asdict, replace
from typing import Protocol

from kboat.run_report import write_log

from .order import SECONDS, argv, reported, stops
from .phase import Ended

# How long after a failed refresh of the login it is tried once more, since the command
# itself does not try again after a passing failure of the network.
AUTH_RETRY_SECONDS = 60.0


class Launch(Protocol):
    def __call__(self, phase: str, argv: list[str], *, seconds: float) -> Ended: ...


def run(today: str, launch: Launch, *, retry_s: float = AUTH_RETRY_SECONDS) -> str | None:
    """Run the day's phases and return the path of the log, or None where it was not written.

    The caller must not hold the vault lock, which the phases take.
    """
    ends = _phases(today, launch, retry_s)
    not_run = [phase for phase in SECONDS if phase not in ends]
    phases = [asdict(end) for end in ends.values()]
    return write_log("routine", {"today": today, "not_run": not_run, "phases": phases})


def _phases(today: str, launch: Launch, retry_s: float) -> dict[str, Ended]:
    """How each phase ended, up to the last or to the one that ends the run."""
    ends: dict[str, Ended] = {}
    for phase, seconds in SECONDS.items():
        command = argv(phase, today, ends)
        end = launch(phase, command, seconds=seconds)
        if phase == "auth" and stops(end):
            time.sleep(retry_s)
            end = launch(phase, command, seconds=seconds)
        if (why := _misshapen(end)) is not None:
            broke = f"its report could not be read: {why}"
            end = replace(end, report=None, broke=broke, printed=json.dumps(end.report))
        ends[phase] = end
        sys.stderr.write(f"{phase}: {end.broke or f'exit {end.exit_code}'}, {end.seconds} s\n")
        if stops(end):
            break
    return ends


def _misshapen(end: Ended) -> str | None:
    """Why the phase's report cannot be read, or None where it can.

    Everything that is read of a report later is read of it here, so that one of another
    shape costs that phase and never the day's log.
    """
    try:
        stops(end)
        reported({end.phase: end})
        # JSON may spell half of a surrogate pair, which no file takes.
        json.dumps(end.report, ensure_ascii=False).encode()
    except (LookupError, TypeError, AttributeError, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None
