"""The article run's judge-and-write half, driven from code (issue #275).

``new-entries`` gathers; this module judges each gathered entry through the
code-driven judge and writes its disposition, as the ``kboat-feed-run`` skill's
orchestrator does with subagents and ``remind`` / ``mark-seen``.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from feed_filter.config import JUDGE_ERROR_STREAK
from feed_filter.json_text import display_text
from feed_filter.judge import JudgeResult, JudgeTask, Runner, judge
from feed_filter.seen import record
from feed_filter.sites import SiteConfig
from feed_filter.vault import VaultError, VaultRepeatedKeyError, write_feed_note
from kboat.canonical import canonical_url
from kboat.lock import VaultLockedError
from kboat.write import BadInputError

# What became of a candidate, in the order the report's totals count them.
OUTCOMES = (
    "kept",
    "walled",
    "dropped",
    "error_fallback",
    "locked",
    "repeated_key",
    "write_failed",
    "not_written",
)


@dataclass(frozen=True)
class Candidate:
    """One gathered entry, with the feed body the gather found for it, if any."""

    site_id: str
    url: str
    title: str | None
    kind: str
    body: str | None


def run_articles(
    conn: sqlite3.Connection,
    candidates: list[Candidate],
    sites: dict[str, SiteConfig],
    *,
    criteria: str,
    runner: Runner,
    vault: Path,
    today: str,
    log_dir: Path,
    concurrency: int,
    site_status: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Judge every candidate and write each disposition; return the run's report.

    The run stops, leaving every candidate not yet written unseen, on a write
    failure that will recur or on ``JUDGE_ERROR_STREAK`` judgments failing in a row;
    ``stopped`` then names why.

    ``site_status`` is the gather's per-site status, carried into the report as
    ``sites`` so the log holds the whole run.
    """
    records: dict[int, dict[str, Any]] = {}
    results: dict[int, JudgeResult] = {}
    stopped: str | None = None
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"run-articles-{int(time.time())}.json"
    complete = False

    def write(indices: list[int]) -> str | None:
        """Write each disposition in turn; the error that stops the run, if one does."""
        for i in indices:
            records[i] = _act(conn, candidates[i], results[i], vault=vault, today=today)
            if records[i]["outcome"] == "write_failed":
                return records[i]["write"]["error"]
        return None

    try:
        pool = ThreadPoolExecutor(max_workers=concurrency)
        futures: dict[Future[JudgeResult], int] = {}
        try:
            futures = {
                pool.submit(_judge, c, sites[c.site_id], criteria, runner): i
                for i, c in enumerate(candidates)
            }
            # Failed judgments wait here until a later one succeeds: a streak of them
            # is an outage rather than trouble with those entries, and stops the run
            # before a "judging failed" note marks each of them seen for good.
            streak: list[int] = []
            # Each disposition is written on this thread, which owns the seen-store
            # connection, as its judgment arrives.
            for future in as_completed(futures):
                i = futures[future]
                results[i] = future.result()
                if results[i].verdict is None:
                    streak.append(i)
                    if len(streak) >= JUDGE_ERROR_STREAK:
                        stopped = (
                            f"{len(streak)} judgments failed in a row, the last with: "
                            f"{results[i].error}"
                        )
                        break
                    continue
                stopped = write([*streak, i])
                streak = []
                if stopped is not None:
                    break
            else:
                stopped = write(streak)
        finally:
            # On every way out, the judgments not yet started are not paid for; the
            # ones under way are waited for, so their records can name their sessions.
            pool.shutdown(wait=True, cancel_futures=True)
            for future, i in futures.items():
                if i not in results and future.done() and not future.cancelled():
                    results[i] = future.result()
        for i, c in enumerate(candidates):
            if i not in records:
                records[i] = _unwritten(c, results.get(i))
        complete = True
    finally:
        # Written even when the run is cut short, so the calls already paid for and
        # their session ids survive; ``complete`` says whether every candidate has a
        # record.
        entries = [
            records[i] if i in records else _unwritten(candidates[i], results[i])
            for i in sorted(records.keys() | results.keys())
        ]
        report = {
            "complete": complete,
            "log": str(log),
            "stopped": stopped,
            "entries": entries,
            "sites": list(site_status),
            "totals": {
                "entries": len(entries),
                **{o: sum(1 for e in entries if e["outcome"] == o) for o in OUTCOMES},
                "cost_usd": round(sum(e["cost_usd"] or 0.0 for e in entries), 6),
            },
        }
        log.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def _unwritten(c: Candidate, result: JudgeResult | None) -> dict[str, Any]:
    """The record of a candidate a stopped run left unseen, for the next run to gather."""
    return _record(c, result or JudgeResult(None, None, None, None), "not_written")


def _record(c: Candidate, result: JudgeResult, outcome: str) -> dict[str, Any]:
    v = result.verdict
    return {
        "site_id": c.site_id,
        "url": c.url,
        "outcome": outcome,
        "verdict": asdict(v) if v is not None else None,
        "error": result.error,
        "session_id": result.session_id,
        "cost_usd": result.cost_usd,
        "write": None,
    }


def _judge(c: Candidate, site: SiteConfig, criteria: str, runner: Runner) -> JudgeResult:
    task = JudgeTask(
        site_id=c.site_id,
        url=c.url,
        title=c.title,
        kind=c.kind,
        selection_override=site.selection,
        body=c.body,
    )
    try:
        return judge(task, criteria=criteria, runner=runner)
    except Exception as exc:  # noqa: BLE001 — the per-entry absorb boundary
        # One entry's failure is that entry's error, not the run's; the type name
        # matters, since an unexpected exception's str() is often empty.
        return JudgeResult(None, display_text(f"{type(exc).__name__}: {exc}"), None, None)


def _act(
    conn: sqlite3.Connection, c: Candidate, result: JudgeResult, *, vault: Path, today: str
) -> dict[str, Any]:
    """Write ``c``'s disposition and return its record, ``outcome`` naming what happened."""
    v = result.verdict
    entry = _record(c, result, "")
    cu = canonical_url(c.url)
    if v is not None and not (v.wall or v.keep):
        record(conn, cu, c.site_id, v.title or None, kept=0)
        entry["outcome"] = "dropped"
        return entry
    if v is None:
        # Never-lost over never-duplicated: an entry the judge could not judge is
        # handed to a human once rather than left to be judged again or dropped.
        title, summary, wall, outcome = (
            c.title or "",
            f"judging failed: {result.error}",
            False,
            "error_fallback",
        )
    elif v.wall:
        # A wall is decided before keep or drop: the page shown was a gate rather than
        # the article, and the gate's title is worse for a human than the URL a blank
        # title falls back to.
        title, summary, wall, outcome = "", v.summary, True, "walled"
    else:
        title, summary, wall, outcome = v.title, v.summary, False, "kept"
    try:
        write_feed_note(
            vault,
            cu,
            title=title,
            feed_kind="article",
            site_id=c.site_id,
            summary=summary,
            wall=wall,
            today=today,
        )
    except VaultLockedError:
        # The holder finishes: the entry stays unseen for the next run to gather again.
        entry["outcome"] = "locked"
        return entry
    except VaultRepeatedKeyError as exc:
        # It concerns this one note and waits on a human deleting the line not meant.
        entry["outcome"] = "repeated_key"
        entry["write"] = {"path": exc.record["path"], "keys": exc.record["keys"]}
        return entry
    except (VaultError, OSError, BadInputError) as exc:
        # Any other refusal, or the disk, fails the next write the same way.
        entry["outcome"] = "write_failed"
        entry["write"] = {"error": f"{type(exc).__name__}: {exc}"}
        return entry
    # Recorded only once the note landed, so an entry whose note was not written is
    # gathered again rather than lost.
    record(conn, cu, c.site_id, title or None, kept=1)
    entry["outcome"] = outcome
    return entry
