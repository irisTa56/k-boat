"""The judge-and-write loop the code-driven runs share (issue #275).

A run judges each of its units on a bounded pool of threads and writes each
disposition on the calling thread, which owns the seen-store connection, as its
judgment arrives. What a unit is, how it is judged and what its disposition writes
are the caller's; this module owns the order, the stops, and the report.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from feed_filter.judge import JudgeResult
from feed_filter.vault import VaultError, VaultRepeatedKeyError
from kboat.json_text import display_text
from kboat.lock import VaultLockedError
from kboat.write import BadInputError

# How many judgments failing in a row stop a code-driven run (``run-articles``,
# ``run-forum``). One failed judgment is written for a human as "judging failed", but
# an outage (a usage limit, a broken login) fails every call alike, and writing those
# would record a whole run's candidates with no verdict; a streak stops the run with
# them left unrecorded instead. A run with fewer candidates than the streak stops
# when all of them fail, since nothing in it shows the judge working.
JUDGE_ERROR_STREAK = 3


@dataclass
class RunState:
    """What a run has done so far, kept outside the loop so a run cut short still has it."""

    records: dict[int, dict[str, Any]] = field(default_factory=dict)
    results: dict[int, JudgeResult] = field(default_factory=dict)
    stopped: str | None = None


def judge_and_write[U](
    units: Sequence[U],
    *,
    judge: Callable[[U], JudgeResult],
    act: Callable[[U, JudgeResult], dict[str, Any]],
    unwritten: Callable[[U, JudgeResult | None], dict[str, Any]],
    concurrency: int,
    state: RunState,
) -> None:
    """Judge every unit and write each disposition, filling ``state`` as it goes.

    ``act`` writes one disposition and returns its record, whose ``outcome`` is
    ``"write_failed"``, with the cause in ``write.error``, for a failure that will
    recur. That stops the run, as ``JUDGE_ERROR_STREAK`` judgments failing in a row
    do, and as every judgment failing does in a run with fewer units than that;
    ``state.stopped`` then names why, and each unit not yet written gets
    ``unwritten``'s record.
    """
    pool = ThreadPoolExecutor(max_workers=concurrency)
    futures: dict[Future[JudgeResult], int] = {}

    def write(indices: list[int]) -> str | None:
        """Write each disposition in turn; the error that stops the run, if one does."""
        for i in indices:
            state.records[i] = act(units[i], state.results[i])
            if state.records[i]["outcome"] == "write_failed":
                return state.records[i]["write"]["error"]
        return None

    try:
        futures = {pool.submit(_absorbed, judge, u): i for i, u in enumerate(units)}
        # Failed judgments wait here until a later one succeeds: a streak of them is
        # an outage rather than trouble with those units, and stops the run before a
        # "judging failed" note marks each of them seen for good. A run with fewer
        # units than the streak stops when every one of them fails, since it has no
        # success to tell trouble with its units from an outage.
        threshold = min(JUDGE_ERROR_STREAK, len(units))
        streak: list[int] = []
        for future in as_completed(futures):
            i = futures[future]
            state.results[i] = future.result()
            if state.results[i].verdict is None:
                streak.append(i)
                if len(streak) >= threshold:
                    failed = (
                        "every judgment failed"
                        if len(streak) == len(units)
                        else f"{len(streak)} judgments failed in a row"
                    )
                    state.stopped = f"{failed}, the last with: {state.results[i].error}"
                    break
                continue
            state.stopped = write([*streak, i])
            streak = []
            if state.stopped is not None:
                break
        else:
            state.stopped = write(streak)
    finally:
        # On every way out, the judgments not yet started are not paid for; the ones
        # under way are waited for, so their records can name their sessions.
        pool.shutdown(wait=True, cancel_futures=True)
        for future, i in futures.items():
            if i not in state.results and future.done() and not future.cancelled():
                state.results[i] = future.result()
    for i, u in enumerate(units):
        if i not in state.records:
            state.records[i] = unwritten(u, state.results.get(i))


def _absorbed[U](judge: Callable[[U], JudgeResult], unit: U) -> JudgeResult:
    try:
        return judge(unit)
    except Exception as exc:  # noqa: BLE001 — the per-unit absorb boundary
        # One unit's failure is that unit's error, not the run's; the type name
        # matters, since an unexpected exception's str() is often empty.
        return JudgeResult(None, display_text(f"{type(exc).__name__}: {exc}"), None, None)


def guarded_write(entry: dict[str, Any], write: Callable[[], object]) -> bool:
    """Run one note write; on a refusal, set ``entry``'s outcome and return False.

    The unit is then left unrecorded, for the next run to gather again.
    """
    try:
        write()
    except VaultLockedError:
        # The holder finishes, so the next run's write goes through.
        entry["outcome"] = "locked"
    except VaultRepeatedKeyError as exc:
        # It concerns this one note and waits on a human deleting the line not meant.
        entry["outcome"] = "repeated_key"
        entry["write"] = {"path": exc.record["path"], "keys": exc.record["keys"]}
    except (VaultError, OSError, BadInputError) as exc:
        # Any other refusal, or the disk, fails the next write the same way.
        entry["outcome"] = "write_failed"
        entry["write"] = {"error": f"{type(exc).__name__}: {exc}"}
    else:
        return True
    return False


def new_log(log_dir: Path, name: str) -> Path:
    """Where a run named ``name`` writes its report."""
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{name}-{int(time.time())}.json"


def write_report[U](
    log: Path,
    state: RunState,
    units: Sequence[U],
    unwritten: Callable[[U, JudgeResult | None], dict[str, Any]],
    *,
    complete: bool,
    outcomes: Sequence[str],
    extra: dict[str, Any],
) -> dict[str, Any]:
    """Build the run's report from ``state``, write it to ``log``, and return it.

    Called even when the run is cut short, so the calls already paid for and their
    session ids survive; ``complete`` says whether every unit has a record.
    """
    entries = [
        state.records[i] if i in state.records else unwritten(units[i], state.results[i])
        for i in sorted(state.records.keys() | state.results.keys())
    ]
    report = {
        "complete": complete,
        "log": str(log),
        "stopped": state.stopped,
        "entries": entries,
        **extra,
        "totals": {
            "entries": len(entries),
            **{o: sum(1 for e in entries if e["outcome"] == o) for o in outcomes},
            "cost_usd": round(sum(e["cost_usd"] or 0.0 for e in entries), 6),
        },
    }
    log.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report
