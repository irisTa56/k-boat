"""The report of a run, kept whole in a log, and printed short where the run calls a model.

Whoever started such a run answers for it from the printed report, so that holds each
unit's outcome and its calls' session ids and models; the log adds each call's answer and
cost, and its `refused` where code did not take the answer (`kboat.judgement`).
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from kboat.io_utils import atomic_write_text


def emit(name: str, report: dict[str, Any], shown: dict[str, Any]) -> None:
    """Log the whole `report` under `name` and print `shown`, the same with its calls cut
    short, with the log's path as `log`."""
    log = write_log(name, report)
    json.dump({**shown, "log": log}, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def short(entry: dict[str, Any]) -> dict[str, Any]:
    """`entry` with each of its `calls` cut to what finds it again."""
    calls = [{k: c[k] for k in ("purpose", "session_id", "model", "error")} for c in entry["calls"]]
    return {**entry, "calls": calls}


def broke(exc: Exception) -> str:
    """The `reason` of a unit that ended in an error its code does not know."""
    return f"an unexpected error: {type(exc).__name__}: {exc}"


def log_dir() -> Path:
    """Where the logs are kept."""
    override = os.environ.get("KBOAT_LOG_DIR")
    # `Path.expanduser` raises for a user it does not know, and the run is done by now.
    return Path(os.path.expanduser(override)) if override else Path.home() / ".k-boat" / "logs"


def write_log(name: str, report: dict[str, Any], *, over: str | None = None) -> str | None:
    """Write the full report to a file of its own, or in place of the log at `over`, and
    return its path, if that worked."""
    made = log_dir() / f"{name}-{datetime.now().astimezone():%Y%m%dT%H%M%S.%f}.json"
    path = Path(over) if over else made
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    except OSError as exc:
        # The run is done, so a log that could not be written does not fail it here.
        sys.stderr.write(f"log not written: {exc}\n")
        return None
    return str(path)
