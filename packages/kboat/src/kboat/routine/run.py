"""The daily run: its phases one after another, its log, its report, and the one line to
notify."""

import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from kboat.distill.review import stuck
from kboat.doctor.core import checkout
from kboat.io_utils import atomic_write_text
from kboat.lock import VaultLockedError, vault_lock
from kboat.run_report import log_dir, write_log
from kboat.studio.review import section

from .order import SECONDS, argv, stops
from .phase import Ended, by_hand
from .report import compose, put, read_ticks, settle
from .verdict import Finding, findings, line, misnamed, refused

# How long after a failed refresh of the login it is tried once more, since the command
# itself does not try again after a passing failure of the network.
AUTH_RETRY_SECONDS = 60.0

# How long the report waits for a held vault. Another run holds it for minutes at most.
REPORT_WAIT_SECONDS = 300.0


class Launch(Protocol):
    def __call__(self, phase: str, argv: list[str], *, seconds: float) -> Ended: ...


def run(
    vault: Path,
    today: str,
    launch: Launch,
    *,
    wait_s: float = REPORT_WAIT_SECONDS,
    retry_s: float = AUTH_RETRY_SECONDS,
) -> str | None:
    """Run the day's phases, write the log and the report, and return the line to notify, if
    any.

    The caller must not hold the vault lock, which the phases take, and this for the report.
    """
    at = datetime.now().astimezone()
    ends: dict[str, Ended] = {}
    try:
        _phases(today, launch, retry_s, ends)
    except BaseException:
        # Whoever stopped the run knows that it did not end, but not how far it had come. The
        # report could wait for the vault longer than what stops a run waits for its end.
        _log(today, ends, findings(ends), None)
        raise
    found = findings(ends)
    if (why := stuck(vault, today)) is not None:
        found.append(misnamed(why))
    # The log's path stands in the report, so it is written first, and again once what is
    # notified is settled: a run stopped while it waits for the vault notifies nothing.
    log = _log(today, ends, found, None)
    ticks = read_ticks(vault)

    def told(found: Sequence[Finding]) -> str:
        return compose(
            list(ends.values()),
            found,
            _not_run(ends),
            at=f"{at:%H:%M}",
            log=log,
            checkout=checkout(),
            ticks=ticks,
        )

    if (why := _write(vault, today, told(found), wait_s, list(ends.values()))) is not None:
        found = [*found, refused(why)]
        sys.stderr.write(f"{found[-1].text}\n")
        _keep("\n".join([*section(_quizzes(list(ends.values())) or ()), told(found)]), at)
    if log is not None:
        _log(today, ends, found, line(found), over=log)
    return line(found)


def _not_run(ends: dict[str, Ended]) -> list[str]:
    return [phase for phase in SECONDS if phase not in ends]


def _log(
    today: str,
    ends: dict[str, Ended],
    found: Sequence[Finding],
    notified: str | None,
    *,
    over: str | None = None,
) -> str | None:
    """Write the log, in place of the one at `over` if given, and return its path."""
    record = {
        "today": today,
        "notified": notified,
        "findings": [asdict(finding) for finding in found],
        "not_run": _not_run(ends),
        "phases": [asdict(end) for end in ends.values()],
    }
    log = write_log("routine", record, over=over)
    if log is not None and over is None:
        sys.stderr.write(f"log: {log}\n")
    return log


def _phases(today: str, launch: Launch, retry_s: float, ends: dict[str, Ended]) -> None:
    """Put into `ends` how each phase ended, up to the last or to the one that ends the run."""
    for phase, seconds in SECONDS.items():
        command = argv(phase, today)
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
    shape costs that phase and never the day's report.
    """
    try:
        stops(end)
        ends = {end.phase: end}
        section(_quizzes([end]) or ())
        compose([end], findings(ends), [], at="", log=None, checkout=Path())
        # JSON may spell half of a surrogate pair, which no file takes.
        json.dumps(end.report, ensure_ascii=False).encode()
    except (LookupError, TypeError, AttributeError, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _quizzes(ends: Sequence[Ended]) -> list[dict[str, Any]] | None:
    """What the run says of the quizzes, or None where it has none to list and could not look
    into them all."""
    studio = next((e.report for e in ends if e.phase == "studio" and e.report), None)
    if studio is None:
        return None
    partial = studio["stopped"] or studio["anomalies"]
    return None if partial and not section(studio["quizzes"]) else studio["quizzes"]


def _write(
    vault: Path, today: str, report: str, wait_s: float, ends: Sequence[Ended]
) -> str | None:
    """Put the report in the vault, and say why it is not there where it is not.

    The reviews with nothing left to tick are marked too, but in a vault whose preconditions
    do not hold, which takes the report and no other write but the renaming that makes room
    for it.
    """
    try:
        with vault_lock(vault, wait_s=wait_s):
            put(vault, today, report, _quizzes(ends))
            if not any(end.phase == "doctor" and stops(end) for end in ends):
                settle(vault, today)
    except (VaultLockedError, OSError, UnicodeDecodeError) as exc:
        return str(exc)
    return None


def _keep(report: str, at: datetime) -> None:
    path = log_dir() / f"routine-{at:%Y%m%dT%H%M%S.%f}.md"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, report)
    except OSError as exc:
        sys.stderr.write(f"the report was not kept: {exc}\n")
    else:
        sys.stderr.write(f"the report is at {path}\n")
