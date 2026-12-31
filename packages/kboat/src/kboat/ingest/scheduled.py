"""The unattended queue run, which a scheduler starts every few minutes.

It ends at once where no capture waits, before it asks anything of NotebookLM, so a login
that no longer works or a network that is down fails a run only where that keeps a capture
from being read. Otherwise it refreshes the login and starts `kboat-ingest queue`, each a
process under a time limit, since one that hangs would keep the scheduler from starting
the next run.

What it notifies is a fixed line, as nothing off a page may reach a notification. Each
capture is tried once (`kboat.ingest.drain`), so one is notified once. One that cannot be
taken out of the queue fails the run instead, since every later run meets it again and a
scheduler notifies a failure that lasts once.

A file in the queue that is no capture, or that could not be read, is not notified here:
`kboat-validate` tells of the first, and the age of the queue of the second.
"""

import sys
import time
from pathlib import Path
from typing import Any

from kboat.ingest.run import UNSETTLED, Outcome
from kboat.queue.captures import list_captures
from kboat.repos.catalogue import CATALOGUED
from kboat.repos.catalogue import Outcome as Catalogued
from kboat.routine.order import argv
from kboat.routine.phase import MODULE, Ended, launch
from kboat.routine.run import AUTH_RETRY_SECONDS
from kboat.schema import QUEUE_DIR

# The line to notify where a capture did not become something to read.
NOT_READY = "a capture is not ready to read — check the kboat-ingest log of this time"

_AUTH_SECONDS = 300
# How long the queue run may take. It stops starting more sources well before.
_QUEUE_SECONDS = 3600

_READY = (Outcome.INGESTED, Outcome.ALREADY_INGESTED)
# The same two values for a source and for a repository.
_UNSETTLED = UNSETTLED | {Catalogued.RETRY, Catalogued.NEEDS_HUMAN}


class RunFailedError(Exception):
    """The run could not take up the queue, or did not end; the message says why."""


def run(vault: Path, today: str) -> str | None:
    """Ingest what waits in the queue, and return the line to notify, if any.

    The processes it starts take the vault from `OBSIDIAN_VAULT_PATH`. The caller must not
    hold the vault lock, which the queue run takes.
    """
    listing, unread = list_captures(vault, QUEUE_DIR)
    if unread:
        raise RunFailedError(f"the queue could not be read: {listing['anomalies']}")
    if not listing["files"]:
        return None
    _refresh_login(today)
    queue = [*MODULE, "kboat.ingest", "queue", "--today", today]
    end = launch("ingest", queue, seconds=_QUEUE_SECONDS)
    if end.broke is not None or end.report is None or end.exit_code != 0:
        raise RunFailedError(_why(end))
    try:
        entries = [*end.report["captures"], *end.report["repos"]]
        stuck = [e["path"] for e in entries if e["capture"] == "stuck"]
        ready = _all_ready(end.report)
        log = end.report["log"]
    except (LookupError, TypeError, AttributeError) as exc:
        raise RunFailedError(f"its report could not be read: {type(exc).__name__}: {exc}") from exc
    sys.stderr.write(f"log: {log}\n")
    if not ready:
        return NOT_READY
    if stuck:
        raise RunFailedError(f"could not be taken out of the queue: {', '.join(stuck)}")
    return None


def _refresh_login(today: str) -> None:
    """Refresh the login, trying once more, since the command itself does not after a
    passing failure of the network."""
    command = argv("auth", today)
    end = launch("auth", command, seconds=_AUTH_SECONDS)
    if _failed(end):
        time.sleep(AUTH_RETRY_SECONDS)
        end = launch("auth", command, seconds=_AUTH_SECONDS)
    if _failed(end):
        raise RunFailedError(_why(end))


def _failed(end: Ended) -> bool:
    return end.exit_code != 0 or end.broke is not None


def _why(end: Ended) -> str:
    unread = (end.report or {}).get("anomalies", "")
    return f"{end.command}: {end.broke or f'exited {end.exit_code}'}\n{unread}\n{end.stderr}"


def _all_ready(report: dict[str, Any]) -> bool:
    """Whether every capture became what it was captured for, but for those not to be told
    of here."""
    return all(_is_passed_over(e) or _is_ready_source(e) for e in report["captures"]) and all(
        _is_passed_over(e) or e["outcome"] in CATALOGUED for e in report["repos"]
    )


def _is_passed_over(entry: dict[str, Any]) -> bool:
    """Whether it fails the run instead, or no note settled it and it is left to the next
    run or was taken out of the queue by someone else."""
    unsettled = entry["outcome"] in _UNSETTLED
    return entry["capture"] == "stuck" or (unsettled and entry["capture"] in ("kept", "absent"))


def _is_ready_source(entry: dict[str, Any]) -> bool:
    if entry["outcome"] not in _READY:
        return False
    # Without its description it can be read, and recall and the daily pick cannot find it.
    return entry["outcome"] != Outcome.INGESTED or "summary" in entry["evidence"]["note"]
