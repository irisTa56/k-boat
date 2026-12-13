"""Behavior tests for replaying a finished run's judgments (``replay``).

The seen-store and the registry are real (tmp); the network is an httpx
``MockTransport`` and the model a fake runner, the two things outside the system.
"""

import contextlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from _fake_playwright import FakeContext, FakeResponse, install_fake_playwright

from feed_filter import browser
from feed_filter.judge import RunOutput
from feed_filter.replay import replay
from feed_filter.seen import open_db, record, snapshot
from feed_filter.sites import SiteConfig
from kboat.canonical import canonical_url

FIXTURES = Path(__file__).parent / "fixtures"
FEED = SiteConfig(id="ex", name="Example", feed_url="https://example.com/feed.xml")
FIRST = "https://example.com/posts/first"
SECOND = "https://example.com/posts/second"


@dataclass
class FakeRunner:
    keep_urls: set[str]
    prompts: list[str] = field(default_factory=list)
    bodies: list[str | None] = field(default_factory=list)

    def run(self, *, system_prompt: str, prompt: str, full_body: str | None) -> RunOutput:
        self.prompts.append(prompt)
        self.bodies.append(full_body)
        keep = any(u in prompt for u in self.keep_urls)
        return RunOutput(
            structured={"keep": keep, "wall": False, "title": "t", "reason": "r"},
            session_id=f"s-{len(self.prompts)}",
            cost_usd=0.01,
            error=None,
        )


def _client(handler: Callable[[httpx.Request], httpx.Response] | None = None) -> httpx.Client:
    def serve_feed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=(FIXTURES / "rss.xml").read_bytes())

    return httpx.Client(transport=httpx.MockTransport(handler or serve_feed))


def _replay(db: Path, runner: FakeRunner, **kw: Any) -> dict[str, Any]:
    now = int(time.time())
    with contextlib.closing(open_db(db)) as conn, _client() as client:
        return replay(
            conn,
            [FEED],
            since=now - 60,
            until=now + 60,
            criteria="# criteria",
            runner=runner,
            client=client,
            log_dir=kw.get("log_dir", db.parent / "logs"),
        )


def test_each_decided_entry_of_the_window_is_judged_again_and_compared(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)
        record(conn, canonical_url(SECOND), "ex", "Second Post", 0)
        snapshot(conn, "ex", [canonical_url("https://example.com/posts/old")])
    runner = FakeRunner(keep_urls={SECOND})

    report = _replay(db, runner)

    by_url = {e["url"]: e for e in report["entries"]}
    assert set(by_url) == {FIRST, SECOND}
    assert by_url[FIRST]["production_kept"] is True
    assert by_url[FIRST]["verdict"]["keep"] is False
    assert by_url[FIRST]["agree"] is False
    assert by_url[SECOND]["production_kept"] is False
    assert by_url[SECOND]["agree"] is False
    assert report["totals"] == {
        "entries": 2,
        "agreed": 0,
        "disagreed": 2,
        "errors": 0,
        "cost_usd": 0.02,
    }


def test_the_body_comes_from_the_site_feed_fetched_again(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    gone = "https://example.com/posts/dropped-off-the-feed"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 0)
        record(conn, canonical_url(gone), "ex", "Gone", 0)
    runner = FakeRunner(keep_urls=set())

    report = _replay(db, runner)

    by_url = {e["url"]: e for e in report["entries"]}
    assert by_url[FIRST]["body_source"] == "feed"
    assert by_url[gone]["body_source"] == "page"
    # Rows of one second replay in URL order, so the dropped entry comes first.
    assert runner.bodies == [None, "Summary of first post."]


def test_a_feed_that_cannot_be_fetched_leaves_each_entry_to_its_page(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 0)
    runner = FakeRunner(keep_urls=set())
    now = int(time.time())

    with (
        contextlib.closing(open_db(db)) as conn,
        _client(lambda _r: httpx.Response(500)) as client,
    ):
        report = replay(
            conn,
            [FEED],
            since=now - 60,
            until=now + 60,
            criteria="# criteria",
            runner=runner,
            client=client,
            log_dir=tmp_path / "logs",
        )

    (entry,) = report["entries"]
    assert entry["body_source"] == "page"
    assert runner.bodies == [None]
    assert set(report["feed_errors"]) == {"ex"}
    assert "500" in report["feed_errors"]["ex"]


def test_a_replay_writes_nothing_to_the_seen_store(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)
        before = list(conn.iterdump())

    _replay(db, FakeRunner(keep_urls=set()))

    with contextlib.closing(open_db(db)) as conn:
        assert list(conn.iterdump()) == before


def test_the_report_is_logged_and_names_its_log(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)

    report = _replay(db, FakeRunner(keep_urls=set()), log_dir=tmp_path / "logs")

    log = Path(report["log"])
    assert log.parent == tmp_path / "logs"
    assert json.loads(log.read_text()) == report


def test_the_browser_is_shut_before_any_judgment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Playwright's sync API runs an event loop on this thread while the browser is
    # up, and the SDK runner cannot start its own beside it.
    db = tmp_path / "t.db"
    site = SiteConfig(
        id="ex", name="Example", feed_url="https://example.com/feed.xml", requires_browser=True
    )
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 0)
    feed = (FIXTURES / "rss.xml").read_text()
    handles = install_fake_playwright(
        monkeypatch,
        context=FakeContext(
            html=feed,
            response=FakeResponse(
                status=200, url="https://example.com/feed.xml", body=feed.encode()
            ),
        ),
    )
    monkeypatch.setattr(browser, "_bundle", None)
    stopped_at_judgment: list[bool] = []

    class Runner(FakeRunner):
        def run(self, **kw: Any) -> RunOutput:
            stopped_at_judgment.append(handles.playwright.stopped)
            return super().run(**kw)

    now = int(time.time())
    with contextlib.closing(open_db(db)) as conn, _client() as client:
        replay(
            conn,
            [site],
            since=now - 60,
            until=now + 60,
            criteria="# criteria",
            runner=Runner(keep_urls=set()),
            client=client,
            log_dir=tmp_path / "logs",
        )

    assert stopped_at_judgment == [True]
