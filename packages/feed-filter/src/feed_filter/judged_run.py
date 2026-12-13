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

from feed_filter.config import JUDGE_ERROR_STREAK
from feed_filter.json_text import display_text
from feed_filter.judge import JudgeResult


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
    do; ``state.stopped`` then names why, and each unit not yet written gets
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
        # "judging failed" note marks each of them seen for good.
        streak: list[int] = []
        for future in as_completed(futures):
            i = futures[future]
            state.results[i] = future.result()
            if state.results[i].verdict is None:
                streak.append(i)
                if len(streak) >= JUDGE_ERROR_STREAK:
                    state.stopped = (
                        f"{len(streak)} judgments failed in a row, the last with: "
                        f"{state.results[i].error}"
                    )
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
