"""The daily run: its phases one after another, the log of how each ended, and the one line
to notify."""

import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from typing import Protocol

from kboat.run_report import write_log

from .order import SECONDS, argv, reported, stops
from .phase import Ended, by_hand
from .verdict import ANOMALY, Finding, findings, line

# How long after a failed refresh of the login it is tried once more, since the command
# itself does not try again after a passing failure of the network.
AUTH_RETRY_SECONDS = 60.0


class Launch(Protocol):
    def __call__(self, phase: str, argv: list[str], *, seconds: float) -> Ended: ...


def run(today: str, launch: Launch, *, retry_s: float = AUTH_RETRY_SECONDS) -> str | None:
    """Run the day's phases, log them, and return the line to notify, if any.

    The caller must not hold the vault lock, which the phases take.
    """
    ends: dict[str, Ended] = {}
    try:
        _phases(today, launch, retry_s, ends)
    except BaseException:
        # Whoever stopped the run knows that it did not end, but not how far it had come.
        found = findings(ends)
        _log(today, ends, found, line(found))
        raise
    found = findings(ends)
    notified = line(found)
    if _log(today, ends, found, notified) is None:
        # Nothing else says what the phases left.
        return notified or ANOMALY
    return notified


def _log(
    today: str, ends: dict[str, Ended], found: Sequence[Finding], notified: str | None
) -> str | None:
    record = {
        "today": today,
        "notified": notified,
        "findings": [asdict(finding) for finding in found],
        "not_run": [phase for phase in SECONDS if phase not in ends],
        "phases": [asdict(end) for end in ends.values()],
    }
    if (log := write_log("routine", record)) is not None:
        sys.stderr.write(f"log: {log}\n")
    return log


def _phases(today: str, launch: Launch, retry_s: float, ends: dict[str, Ended]) -> None:
    """Put into `ends` how each phase ended, up to the last or to the one that ends the run."""
    for phase, seconds in SECONDS.items():
        command = argv(phase, today, ends)
        began = time.monotonic()
        try:
            end = launch(phase, command, seconds=seconds)
            if phase == "auth" and stops(end):
                time.sleep(retry_s)
                end = launch(phase, command, seconds=seconds)
        except BaseException:
            took = round(time.monotonic() - began, 1)
            broke = "the run was stopped while it ran"
            ends[phase] = Ended(phase, by_hand(command), None, None, "", broke, took)
            raise
        if (why := _misshapen(end)) is not None:
            broke = f"its report could not be read: {why}"
            end = replace(end, report=None, broke=broke, printed=json.dumps(end.report))
        ends[phase] = end
        sys.stderr.write(f"{phase}: {end.broke or f'exit {end.exit_code}'}, {end.seconds} s\n")
        if stops(end):
            break


def _misshapen(end: Ended) -> str | None:
    """Why the phase's report cannot be read, or None where it can.

    Everything that is read of a report later is read of it here, so that one of another
    shape costs that phase and never the day's log.
    """
    try:
        stops(end)
        ends = {end.phase: end}
        reported(ends)
        findings(ends)
        # JSON may spell half of a surrogate pair, which no file takes.
        json.dumps(end.report, ensure_ascii=False).encode()
    except (LookupError, TypeError, AttributeError, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None
