"""Replay a finished run's article judgments through the code-driven judge.

Each production run records every entry it judged in the seen-store with its
outcome (``kept``), so a run's inputs and verdicts can be read back afterwards and
judged again here, to compare the two on the same inputs (issue #275). A replay
writes nothing to the seen-store, the registry, the site-health counter or the
vault, so it never competes with a production run for an entry.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from feed_filter.browser import close_browser
from feed_filter.feeds import Entry
from feed_filter.judge import JudgeTask, judge
from feed_filter.pipeline import fetch_site
from feed_filter.sites import SiteConfig
from kboat.model_call import Runner


def _decided_rows(
    conn: sqlite3.Connection, site_ids: list[str], since: int, until: int
) -> list[tuple[str, str, str | None, int]]:
    """The window's decided rows: a snapshot (``kept`` NULL) was never judged."""
    marks = ",".join("?" * len(site_ids))
    return conn.execute(
        f"SELECT canonical_url, site_id, title, kept FROM seen "
        f"WHERE kept IS NOT NULL AND seen_at BETWEEN ? AND ? AND site_id IN ({marks}) "
        f"ORDER BY seen_at, canonical_url",
        (since, until, *site_ids),
    ).fetchall()


def feed_entries(
    sites: list[SiteConfig], client: httpx.Client
) -> tuple[dict[str, Entry], dict[str, str]]:
    """Each feed site's current entries by canonical URL, and the sites that failed.

    No run keeps a feed's bodies, so the feed is fetched again; an entry that has
    since dropped off it, a scrape site's entry, and every
    entry of a feed that fails to load are judged from their page instead.
    """
    entries: dict[str, Entry] = {}
    errors: dict[str, str] = {}
    try:
        for site in sites:
            if site.feed_url is None:
                continue
            outcome = fetch_site(site, client=client)
            if outcome.error is not None:
                errors[site.id] = outcome.error
            for entry in outcome.entries:
                entries[str(entry.canonical_url)] = entry
    finally:
        # A ``requires_browser`` fetch leaves Playwright's sync API running an event
        # loop on this thread until the browser closes, and the judge's SDK call
        # cannot start its own beside it, so the browser is shut before any judging.
        close_browser()
    return entries, errors


def feed_body(entries: dict[str, Entry], url: str) -> str | None:
    """The body the feed gives ``url``, or None where the judge must read the page."""
    entry = entries.get(url)
    return entry.summary if entry is not None and entry.summary else None


def judge_entry(
    site: SiteConfig,
    url: str,
    title: str | None,
    *,
    body: str | None,
    criteria: str,
    runner: Runner,
) -> dict[str, Any]:
    """Judge one entry of ``site`` and return its record; nothing is written."""
    task = JudgeTask(
        site_id=site.id,
        url=url,
        title=title,
        kind="feed" if site.feed_url is not None else "scrape",
        selection_override=site.selection,
        body=body,
    )
    result = judge(task, criteria=criteria, runner=runner)
    return {
        "site_id": site.id,
        "url": url,
        "verdict": asdict(result.verdict) if result.verdict is not None else None,
        "body_source": "feed" if body is not None else "page",
        "error": result.error,
        "session_id": result.session_id,
        "cost_usd": result.cost_usd,
    }


def replay(
    conn: sqlite3.Connection,
    sites: list[SiteConfig],
    *,
    since: int,
    until: int,
    criteria: str,
    runner: Runner,
    client: httpx.Client,
    log_dir: Path,
) -> dict[str, Any]:
    """Judge again every article entry a run decided between ``since`` and ``until``.

    The report is also written to a file under ``log_dir``, which it names as ``log``,
    so a session reading it later finds the whole record, the SDK session ids included;
    a replay cut short still writes what it judged, with ``complete`` false.
    """
    by_id = {s.id: s for s in sites if s.kind != "forum"}
    rows = _decided_rows(conn, list(by_id), since, until)
    fed, feed_errors = feed_entries([by_id[i] for i in sorted({r[1] for r in rows})], client)
    entries: list[dict[str, Any]] = []
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / f"replay-{since}-{until}-{int(time.time())}.json"
    complete = False
    try:
        for url, site_id, title, kept in rows:
            site = by_id[site_id]
            # The stored title is the earlier judge's output, while a run shows its
            # judge the feed's title and a scrape entry none; the stored one stands in
            # only for a feed entry that has since dropped off the feed.
            shown_title = (
                fed[url].title if url in fed else title if site.feed_url is not None else None
            )
            entry = judge_entry(
                site, url, shown_title, body=feed_body(fed, url), criteria=criteria, runner=runner
            )
            production_kept = kept == 1
            verdict = entry["verdict"]
            entry["production_kept"] = production_kept
            entry["agree"] = (
                None if verdict is None else (verdict["keep"] or verdict["wall"]) == production_kept
            )
            entries.append(entry)
        complete = True
    finally:
        # Written even when judging is cut short, so the calls already paid for and
        # their session ids survive; ``complete`` says whether the window was finished.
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
