"""Replay a finished forum run's judgments through the code-driven judge.

A forum run records each Rule-A verdict on its topic (``forum_watch``) and each
Rule-B verdict on its post (``forum_post_seen``), but neither the text it judged
nor the topic's title or URL, so a replay fetches those from the forum again and
judges them here, to compare the two on the same inputs as nearly as the forum
still allows (issue #275). A replay writes nothing to the seen-store, the
registry, the site-health counter or the vault.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from feed_filter import forum_store
from feed_filter.discourse import (
    ForumPost,
    ForumTopic,
    latest_feed_url,
    parse_topic,
    topic_id_from_url,
    topic_json_url,
)
from feed_filter.feeds import Entry, parse_feed
from feed_filter.fetch import FetchError, fetch
from feed_filter.forum_pipeline import topic_url_of
from feed_filter.judge import JudgeResult, PostTask, TopicTask, judge_post, judge_topic
from feed_filter.sites import SiteConfig
from kboat.model_call import Runner


def latest_entries(site: SiteConfig, client: httpx.Client) -> tuple[dict[int, Entry], str | None]:
    """The forum's ``latest.rss`` entries by topic id, or why it could not be read."""
    assert site.forum_url is not None
    try:
        result = fetch(latest_feed_url(site.forum_url), client=client)
    except FetchError as exc:
        return {}, str(exc)
    entries: dict[int, Entry] = {}
    for entry in parse_feed(result.content, result.final_url, sort=False):
        tid = topic_id_from_url(entry.canonical_url)
        if tid is not None:
            entries.setdefault(tid, entry)
    return entries, None


class TopicCache:
    """Each topic's JSON, fetched and read at most once per replay, or why it could not be."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client
        self._got: dict[tuple[str, int], tuple[ForumTopic, list[ForumPost]] | str] = {}

    def get(self, site: SiteConfig, topic_id: int) -> tuple[ForumTopic, list[ForumPost]] | str:
        key = (site.id, topic_id)
        if key not in self._got:
            assert site.forum_url is not None
            try:
                result = fetch(topic_json_url(site.forum_url, topic_id), client=self._client)
            except FetchError as exc:
                self._got[key] = str(exc)
            else:
                topic, posts = parse_topic(result.content)
                # ``parse_topic`` answers a body that is no topic (an HTML page served
                # with 200) with an empty topic rather than raising; Discourse ids
                # start at 1, so id 0 is that answer.
                self._got[key] = (
                    (topic, posts)
                    if topic.id != 0
                    else f"topic {topic_id}'s JSON could not be read"
                )
        return self._got[key]


def _record(site: SiteConfig, rule: str, topic_id: int, **kw: Any) -> dict[str, Any]:
    return {"site_id": site.id, "rule": rule, "topic_id": topic_id, **kw}


def _judged(result: JudgeResult) -> dict[str, Any]:
    return {
        "verdict": asdict(result.verdict) if result.verdict is not None else None,
        "error": result.error,
        "session_id": result.session_id,
        "cost_usd": result.cost_usd,
    }


def judge_forum_topic(
    site: SiteConfig,
    topic_id: int,
    *,
    latest: dict[int, Entry],
    topics: TopicCache,
    criteria: str,
    runner: Runner,
) -> dict[str, Any]:
    """Judge one topic's opening post under Rule A and return its record.

    The run read the opening post off ``latest.rss``, so a topic still listed there
    is judged from it; one that has dropped off is judged from its topic JSON.
    """
    assert site.forum_url is not None
    entry = latest.get(topic_id)
    if entry is not None:
        url, title, op_text, source = (
            str(entry.canonical_url),
            entry.title or "",
            entry.summary,
            "feed",
        )
    else:
        got = topics.get(site, topic_id)
        if isinstance(got, str):
            return _unjudged(site, "A", topic_id, None, got)
        topic, posts = got
        url = topic_url_of(site.forum_url, topic_id, topic.slug)
        title = topic.title
        op_text = next((p.text for p in posts if p.number == 1 and p.text), None)
        source = "topic_json"
    task = TopicTask(
        site_id=site.id,
        topic_url=url,
        title=title,
        op_text=op_text,
        forum_subject=site.forum_subject,
        selection_override=site.selection,
    )
    result = judge_topic(task, criteria=criteria, runner=runner)
    return _record(
        site, "A", topic_id, post_id=None, topic_url=url, source=source, **_judged(result)
    )


def judge_forum_post(
    site: SiteConfig,
    topic_id: int,
    post_id: int,
    *,
    topics: TopicCache,
    criteria: str,
    runner: Runner,
) -> dict[str, Any]:
    """Judge one popular post under Rule B, from its topic JSON, and return its record.

    The run judged the post's text off the same JSON, so only its like count may
    have moved since.
    """
    assert site.forum_url is not None
    got = topics.get(site, topic_id)
    if isinstance(got, str):
        return _unjudged(site, "B", topic_id, post_id, got)
    topic, posts = got
    post = next((p for p in posts if p.id == post_id), None)
    if post is None:
        return _unjudged(
            site, "B", topic_id, post_id, f"post {post_id} is not in topic {topic_id}'s JSON"
        )
    url = topic_url_of(site.forum_url, topic_id, topic.slug)
    task = PostTask(
        site_id=site.id,
        topic_url=url,
        title=topic.title,
        post_number=post.number,
        like_count=post.like_count,
        text=post.text,
        selection_override=site.selection,
    )
    result = judge_post(task, criteria=criteria, runner=runner)
    return _record(
        site,
        "B",
        topic_id,
        post_id=post_id,
        topic_url=url,
        source="topic_json",
        **_judged(result),
    )


def _unjudged(
    site: SiteConfig, rule: str, topic_id: int, post_id: int | None, error: str
) -> dict[str, Any]:
    """The record of a candidate whose input could not be fetched again."""
    return _record(
        site,
        rule,
        topic_id,
        post_id=post_id,
        topic_url=None,
        source=None,
        verdict=None,
        error=error,
        session_id=None,
        cost_usd=None,
    )


def replay_forum(
    conn: sqlite3.Connection,
    sites: list[SiteConfig],
    *,
    since: int,
    until: int,
    criteria: str,
    op_runner: Runner,
    post_runner: Runner,
    client: httpx.Client,
    log_dir: Path,
) -> dict[str, Any]:
    """Judge again every forum verdict a run recorded between ``since`` and ``until``.

    Rule A goes to ``op_runner`` and Rule B to ``post_runner``, as the run splits the
    models. The report is also written under ``log_dir``, which it names as ``log``;
    a replay cut short still writes what it judged, with ``complete`` false.
    """
    by_id = {s.id: s for s in sites if s.kind == "forum"}
    topics = forum_store.judged_topics(conn, list(by_id), since, until)
    posts = forum_store.seen_posts(conn, list(by_id), since, until)
    latest: dict[str, dict[int, Entry]] = {}
    feed_errors: dict[str, str] = {}
    # Only Rule A reads ``latest.rss``, so only its sites fetch it.
    for site_id in sorted({t[0] for t in topics}):
        latest[site_id], error = latest_entries(by_id[site_id], client)
        if error is not None:
            feed_errors[site_id] = error
    cache = TopicCache(client)
    entries: list[dict[str, Any]] = []
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"replay-forum-{since}-{until}-{int(time.time())}.json"
    complete = False
    try:
        for site_id, topic_id, kept in topics:
            entry = judge_forum_topic(
                by_id[site_id],
                topic_id,
                latest=latest[site_id],
                topics=cache,
                criteria=criteria,
                runner=op_runner,
            )
            _compare(entry, kept)
            entries.append(entry)
        for site_id, topic_id, post_id, kept in posts:
            entry = judge_forum_post(
                by_id[site_id],
                topic_id,
                post_id,
                topics=cache,
                criteria=criteria,
                runner=post_runner,
            )
            _compare(entry, kept)
            entries.append(entry)
        complete = True
    finally:
        report = {
            "window": {"since": since, "until": until},
            "complete": complete,
            "log": str(log),
            "entries": entries,
            "feed_errors": feed_errors,
            "totals": {
                "entries": len(entries),
                "agreed": sum(1 for e in entries if e["agree"] is True),
                "disagreed": sum(1 for e in entries if e["agree"] is False),
                "errors": sum(1 for e in entries if e["error"] is not None),
                "cost_usd": round(sum(e["cost_usd"] or 0.0 for e in entries), 6),
            },
        }
        log.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def _compare(entry: dict[str, Any], kept: int) -> None:
    production_kept = kept == 1
    verdict = entry["verdict"]
    entry["production_kept"] = production_kept
    entry["agree"] = None if verdict is None else verdict["keep"] == production_kept
