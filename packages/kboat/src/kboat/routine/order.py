"""The day's phases: their order, how each is started, and which ends the run."""

import os
import sys
from collections.abc import Callable
from typing import Any

from kboat.lock import UNAVAILABLE

from .phase import Ended

# The phases in order, with how many seconds each may take before it is cut off. Each is far
# past what one takes, since a phase that is cut off leaves its work to the next day.
SECONDS = {
    "doctor": 300,
    "auth": 300,
    "ingest": 3600,
    "refresh": 1800,
    "distill": 4 * 3600,
    "pick": 3600,
    "notebooks": 3600,
    "validate": 600,
}

# The states of a notebook that the health phase is to look into.
LOST = ("lost", "ambiguous", "gone")


def argv(phase: str, today: str, ends: dict[str, Ended]) -> list[str]:
    """The command of `phase`, given how the phases before it ended."""

    def module(name: str, *args: str) -> list[str]:
        return [sys.executable, "-m", f"kboat.{name}", *args]

    dated = ("--today", today)
    match phase:
        case "doctor":
            return module("doctor")
        case "auth":
            # Beside this interpreter, whatever the PATH holds.
            cli = os.path.join(os.path.dirname(sys.executable), "notebooklm")
            return [cli, "auth", "refresh", "--verify", "--quiet"]
        case "ingest":
            return module("ingest", "queue", *dated)
        case "refresh":
            return module("repos", "refresh", *dated)
        case "distill":
            return module("distill", "run", *dated)
        case "pick":
            return module("pick", "run", *dated)
        case "notebooks":
            return module("notebooks", "health", *reported(ends))
        case _:
            return module("validate", "--stats", *dated)


def reported(ends: dict[str, Ended]) -> list[str]:
    """What the earlier phases found of the notebooks, each as the health phase's flag.

    A phase that gave no report is left out, which the health phase's own report then says:
    `none` is a phase that looked and found nothing.
    """
    named: dict[str, Callable[[dict[str, Any]], list[str]]] = {
        "ingest": lambda r: [e["slug"] for e in r["backfill"] if e["outcome"] in LOST],
        "distill": lambda r: [
            e["slug"] for e in r["sources"] if (e["notebook"] or {}).get("state") in LOST
        ],
        "pick": lambda r: [e["slug"] for e in r["notebooks"]],
    }
    flags = {"ingest": "--backfill", "distill": "--distill", "pick": "--pick"}
    args: list[str] = []
    for phase, slugs in named.items():
        end = ends.get(phase)
        if end is None or end.report is None or locked(end):
            continue
        args += [flags[phase], ",".join(slugs(end.report)) or "none"]
    return args


def locked(end: Ended) -> bool:
    """Whether the phase printed the record of a refused lock in place of its report."""
    return end.report is not None and end.report.get("status") == "locked"


def stops(end: Ended) -> bool:
    """Whether no later phase can work after this one."""
    if end.phase in ("doctor", "auth"):
        return end.exit_code != 0 or end.broke is not None
    if end.report is None:
        return "vault lock unavailable" in end.stderr
    if (written := end.report.get("written")) and written.get("status") == "lock_unavailable":
        return True
    entries = [*end.report.get("captures", ()), *end.report.get("repos", ())]
    return any(
        e.get("outcome") == "needs_human" and UNAVAILABLE in (e.get("reason") or "")
        for e in entries
    )
