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
from feed_filter.replay import replay
from feed_filter.seen import open_db, record, snapshot
from feed_filter.sites import SiteConfig
from kboat.canonical import canonical_url
from kboat.model_call import RunOutput, ServedText

FIXTURES = Path(__file__).parent / "fixtures"
FEED = SiteConfig(id="ex", name="Example", feed_url="https://example.com/feed.xml")
FIRST = "https://example.com/posts/first"
SECOND = "https://example.com/posts/second"


@dataclass
class FakeRunner:
    keep_urls: set[str]
    prompts: list[str] = field(default_factory=list)
    bodies: list[str | None] = field(default_factory=list)

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        schema: Any,
        web_fetch: bool,
        served: ServedText | None,
    ) -> RunOutput:
        self.prompts.append(prompt)
        self.bodies.append(served.text if served else None)
        keep = any(u in prompt for u in self.keep_urls)
        return RunOutput(
            structured={"keep": keep, "wall": False, "title": "t", "summary": "s", "reason": "r"},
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
        # One second for both, which two calls can straddle.
        conn.execute("UPDATE seen SET seen_at = ?", (int(time.time()),))
        conn.commit()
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


class _InterruptingRunner(FakeRunner):
    def __init__(self, exc: BaseException) -> None:
        super().__init__(keep_urls=set())
        self.exc = exc

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        schema: Any,
        web_fetch: bool,
        served: ServedText | None,
    ) -> RunOutput:
        if self.prompts:
            raise self.exc
        return super().run(
            system_prompt=system_prompt,
            prompt=prompt,
            schema=schema,
            web_fetch=web_fetch,
            served=served,
        )


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), RuntimeError("boom")])
def test_judgments_made_before_a_failure_are_logged_as_incomplete(
    tmp_path: Path, exc: BaseException
) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)
        record(conn, canonical_url(SECOND), "ex", "Second Post", 0)

    with pytest.raises(type(exc)):
        _replay(db, _InterruptingRunner(exc))

    (log,) = (db.parent / "logs").glob("replay-*.json")
    saved = json.loads(log.read_text())
    assert saved["complete"] is False
    assert [e["url"] for e in saved["entries"]] == [FIRST]


def test_a_finished_replay_is_logged_as_complete(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)

    report = _replay(db, FakeRunner(keep_urls=set()))

    assert report["complete"] is True
    assert json.loads(Path(report["log"]).read_text())["complete"] is True


def test_a_wall_verdict_agrees_with_production_having_kept_the_entry(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)

    class WallRunner(FakeRunner):
        def run(
            self,
            *,
            system_prompt: str,
            prompt: str,
            schema: Any,
            web_fetch: bool,
            served: ServedText | None,
        ) -> RunOutput:
            return RunOutput(
                structured={
                    "keep": False,
                    "wall": True,
                    "title": "t",
                    "summary": "s",
                    "reason": "r",
                },
                session_id="s-1",
                cost_usd=0.01,
                error=None,
            )

    report = _replay(db, WallRunner(keep_urls=set()))

    (entry,) = report["entries"]
    assert entry["production_kept"] is True
    assert entry["agree"] is True


def test_a_scrape_entry_is_not_shown_the_title_the_previous_judge_stored(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    scrape = SiteConfig(
        id="sc", name="Scrape", index_url="https://example.com/", article_url_pattern=r"/posts/.+"
    )
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "sc", "Stored Judge Title", 0)
    runner = FakeRunner(keep_urls=set())
    now = int(time.time())

    with contextlib.closing(open_db(db)) as conn, _client() as client:
        replay(
            conn,
            [scrape],
            since=now - 60,
            until=now + 60,
            criteria="# criteria",
            runner=runner,
            client=client,
            log_dir=tmp_path / "logs",
        )

    assert len(runner.prompts) == 1
    assert "Stored Judge Title" not in runner.prompts[0]


def test_a_feed_entry_is_shown_the_title_its_feed_gives_not_the_stored_one(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", "Stored Judge Title", 0)
    runner = FakeRunner(keep_urls=set())

    _replay(db, runner)

    assert len(runner.prompts) == 1
    assert "- title: First Post" in runner.prompts[0]
    assert "Stored Judge Title" not in runner.prompts[0]


def test_a_feed_entry_with_no_stored_title_is_still_shown_its_feed_title(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    with contextlib.closing(open_db(db)) as conn:
        record(conn, canonical_url(FIRST), "ex", None, 0)
    runner = FakeRunner(keep_urls=set())

    _replay(db, runner)

    assert len(runner.prompts) == 1
    assert "- title: First Post" in runner.prompts[0]
