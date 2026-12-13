"""The forum run's judge-and-write half, driven from code (issue #275).

``forum-new`` gathers; this module judges each gathered candidate through the
code-driven judge and writes its disposition, as the ``kboat-forum-run`` skill's
orchestrator does with subagents, ``forum-remind`` and ``forum-mark-seen``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from feed_filter.config import DEFAULT_POLL_OFFSETS_DAYS
from feed_filter.forum_store import finalize_poll, record_post, set_op_verdict
from feed_filter.judge import (
    JudgeResult,
    PostTask,
    Runner,
    TopicTask,
    judge_post,
    judge_topic,
)
from feed_filter.judged_run import (
    RunState,
    guarded_write,
    judge_and_write,
    new_log,
    write_report,
)
from feed_filter.sites import SiteConfig
from feed_filter.vault import write_feed_note
from kboat.canonical import canonical_url

# What became of a unit, in the order the report's totals count them.
OUTCOMES = (
    "kept",
    "dropped",
    "error_fallback",
    "locked",
    "repeated_key",
    "write_failed",
    "not_written",
)
# The outcomes that record a disposition, after which the unit is not gathered again.
_WRITTEN = frozenset({"kept", "dropped", "error_fallback"})


@dataclass(frozen=True)
class ForumUnit:
    """One judgment: a topic's opening post under Rule A, or one post under Rule B."""

    site_id: str
    topic_id: int
    topic_url: str
    title: str
    rule: Literal["A", "B"]
    op_text: str | None = None
    post_id: int | None = None
    post_number: int | None = None
    like_count: int | None = None
    text: str | None = None


@dataclass(frozen=True)
class Poll:
    """A polled topic's entry in ``forum-new``'s ``polls`` worklist."""

    site_id: str
    topic_id: int
    like_count: int


def run_forum(
    conn: sqlite3.Connection,
    units: list[ForumUnit],
    polls: list[Poll],
    sites: dict[str, SiteConfig],
    *,
    criteria: str,
    topic_runner: Runner,
    post_runner: Runner,
    vault: Path,
    today: str,
    log_dir: Path,
    concurrency: int,
    site_status: Sequence[Mapping[str, Any]] = (),
    discourse_fetches: int = 0,
) -> dict[str, Any]:
    """Judge every unit and write each disposition; return the run's report."""
    state = RunState()
    log = new_log(log_dir, "run-forum")
    complete = False
    finalized = 0
    try:
        judge_and_write(
            units,
            judge=lambda u: _judge(
                u, sites[u.site_id], criteria, topic_runner if u.rule == "A" else post_runner
            ),
            act=lambda u, result: _act(conn, u, result, vault=vault, today=today),
            unwritten=_unwritten,
            concurrency=concurrency,
            state=state,
        )
        # Last for each topic, after every unit of it is written: a topic advanced
        # before then is not polled again for the posts left unwritten.
        unfinished = {
            (u.site_id, u.topic_id)
            for i, u in enumerate(units)
            if state.records[i]["outcome"] not in _WRITTEN
        }
        for poll in polls:
            if (poll.site_id, poll.topic_id) in unfinished:
                continue
            site = sites[poll.site_id]
            offsets = (
                site.poll_offsets_days
                if site.poll_offsets_days is not None
                else DEFAULT_POLL_OFFSETS_DAYS
            )
            finalize_poll(conn, poll.site_id, poll.topic_id, poll.like_count, offsets)
            finalized += 1
        complete = True
    finally:
        report = write_report(
            log,
            state,
            units,
            _unwritten,
            complete=complete,
            outcomes=OUTCOMES,
            extra={
                "polls_finalized": finalized,
                "sites": list(site_status),
                "discourse_fetches": discourse_fetches,
            },
        )
    return report


def _unwritten(u: ForumUnit, result: JudgeResult | None) -> dict[str, Any]:
    return _record(u, result or JudgeResult(None, None, None, None), "not_written")


def _record(u: ForumUnit, result: JudgeResult, outcome: str) -> dict[str, Any]:
    v = result.verdict
    return {
        "site_id": u.site_id,
        "rule": u.rule,
        "topic_id": u.topic_id,
        "post_id": u.post_id,
        "topic_url": u.topic_url,
        "outcome": outcome,
        "verdict": asdict(v) if v is not None else None,
        "error": result.error,
        "session_id": result.session_id,
        "cost_usd": result.cost_usd,
        "write": None,
    }


def _judge(u: ForumUnit, site: SiteConfig, criteria: str, runner: Runner) -> JudgeResult:
    if u.rule == "B":
        assert u.post_number is not None and u.like_count is not None and u.text is not None
        post = PostTask(
            site_id=u.site_id,
            topic_url=u.topic_url,
            title=u.title,
            post_number=u.post_number,
            like_count=u.like_count,
            text=u.text,
            selection_override=site.selection,
        )
        return judge_post(post, criteria=criteria, runner=runner)
    task = TopicTask(
        site_id=u.site_id,
        topic_url=u.topic_url,
        title=u.title,
        op_text=u.op_text,
        forum_subject=site.forum_subject,
        selection_override=site.selection,
    )
    return judge_topic(task, criteria=criteria, runner=runner)


def _act(
    conn: sqlite3.Connection, u: ForumUnit, result: JudgeResult, *, vault: Path, today: str
) -> dict[str, Any]:
    """Write ``u``'s disposition and return its record, ``outcome`` naming what happened."""
    v = result.verdict
    entry = _record(u, result, "")
    if v is not None and not v.keep:
        _record_axis(conn, u, kept=0)
        entry["outcome"] = "dropped"
        return entry
    if v is None:
        # Never-lost over never-duplicated: a unit the judge could not judge is
        # handed to a human once rather than left to be judged again or dropped.
        summary, outcome = f"judging failed: {result.error}", "error_fallback"
    else:
        summary, outcome = v.summary, "kept"
    # The topic's own title rather than the judge's: both rules' keeps of one topic
    # write the same note, which should not change its title with each.
    if not guarded_write(
        entry,
        lambda: write_feed_note(
            vault,
            canonical_url(u.topic_url),
            title=u.title,
            feed_kind="forum",
            site_id=u.site_id,
            summary=summary,
            wall=False,
            today=today,
        ),
    ):
        return entry
    # Recorded only once the note landed, so a unit whose note was not written is
    # gathered again rather than lost.
    _record_axis(conn, u, kept=1)
    entry["outcome"] = outcome
    return entry


def _record_axis(conn: sqlite3.Connection, u: ForumUnit, *, kept: int) -> None:
    """Record ``u``'s disposition on its own rule's axis, and only there.

    Rule A owns the topic's interest verdict, Rule B each post's seen; a Rule-A
    verdict marks no post seen, so the opening post can still be judged under Rule
    B once it gains likes.
    """
    if u.rule == "A":
        set_op_verdict(conn, u.site_id, u.topic_id, kept=kept)
    else:
        assert u.post_id is not None
        record_post(conn, u.site_id, u.topic_id, u.post_id, kept=kept)
