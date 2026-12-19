"""Behavior tests for replaying a finished forum run's judgments (``replay_forum``).

The seen-store and the registry are real (tmp); the forum is an httpx
``MockTransport`` and the model a fake runner, the two things outside the system.
"""

import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from feed_filter import forum_store
from feed_filter.forum_replay import replay_forum
from feed_filter.seen import open_db
from feed_filter.sites import SiteConfig
from kboat.model_call import RunOutput, ServedText

FIXTURES = Path(__file__).parent / "fixtures"
FORUM = SiteConfig(
    id="test-forum",
    name="Test Forum",
    forum_url="https://forum.example.com",
    forum_subject="the Example language",
    selection="Only posts about distributed systems.",
)
Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class FakeRunner:
    keep: bool
    calls: list[dict[str, Any]] = field(default_factory=list)

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        schema: Any,
        web_fetch: bool,
        served: ServedText | None,
    ) -> RunOutput:
        self.calls.append({"prompt": prompt, "web_fetch": web_fetch})
        return RunOutput(
            structured={"keep": self.keep, "title": "t", "summary": "s", "reason": "r"},
            session_id=f"s-{len(self.calls)}",
            cost_usd=0.01,
            error=None,
        )


def _forum(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/latest.rss":
        return httpx.Response(200, content=(FIXTURES / "discourse_latest.rss").read_bytes())
    if path == "/t/1234.json":
        return httpx.Response(200, content=(FIXTURES / "discourse_topic.json").read_bytes())
    return httpx.Response(404, text="not here")


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = open_db(tmp_path / "feed-filter.db")
    yield c
    c.close()


def _judged_op(conn: sqlite3.Connection, topic_id: int, *, kept: int, at: int) -> None:
    forum_store.admit_topic(conn, FORUM.id, topic_id, at)
    forum_store.set_op_verdict(conn, FORUM.id, topic_id, kept)


def _replay(
    conn: sqlite3.Connection,
    tmp_path: Path,
    *,
    op_runner: FakeRunner,
    post_runner: FakeRunner | None = None,
    handler: Handler = _forum,
    since: int | None = None,
    until: int | None = None,
) -> dict[str, Any]:
    now = int(time.time())
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return replay_forum(
            conn,
            [FORUM],
            since=now - 3600 if since is None else since,
            until=now + 3600 if until is None else until,
            criteria="# criteria",
            op_runner=op_runner,
            post_runner=post_runner or FakeRunner(keep=False),
            client=client,
            log_dir=tmp_path / "logs",
        )


def test_a_topic_still_on_latest_is_judged_again_from_the_feeds_description(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    _judged_op(conn, 101, kept=0, at=int(time.time()))
    op_runner = FakeRunner(keep=False)

    report = _replay(conn, tmp_path, op_runner=op_runner)

    (entry,) = report["entries"]
    (call,) = op_runner.calls
    assert "OP text for topic one." in call["prompt"]
    assert "Latest Topic One" in call["prompt"]
    assert "the Example language" in call["prompt"]
    assert "Only posts about distributed systems." in call["prompt"]
    assert entry["rule"] == "A"
    assert entry["topic_url"] == "https://forum.example.com/t/latest-topic-one/101"
    assert entry["source"] == "feed"
    assert entry["production_kept"] is False
    assert entry["agree"] is True
    assert report["totals"]["agreed"] == 1
    assert json.loads(Path(report["log"]).read_text())["entries"] == report["entries"]


def test_a_topic_off_latest_is_judged_from_its_topic_jsons_opening_post(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    _judged_op(conn, 1234, kept=1, at=int(time.time()))
    op_runner = FakeRunner(keep=False)

    report = _replay(conn, tmp_path, op_runner=op_runner)

    (entry,) = report["entries"]
    (call,) = op_runner.calls
    assert "This is the OP." in call["prompt"]
    assert "My Forum Topic" in call["prompt"]
    assert entry["topic_url"] == "https://forum.example.com/t/my-forum-topic/1234"
    assert entry["source"] == "topic_json"
    assert entry["agree"] is False
    assert report["totals"]["disagreed"] == 1


def test_a_topic_the_forum_no_longer_serves_is_left_unjudged_with_its_cause(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    now = int(time.time())
    _judged_op(conn, 999, kept=0, at=now - 10)
    _judged_op(conn, 101, kept=0, at=now)
    op_runner = FakeRunner(keep=False)

    report = _replay(conn, tmp_path, op_runner=op_runner)

    gone, listed = report["entries"]
    assert gone["topic_id"] == 999
    assert gone["verdict"] is None
    assert gone["agree"] is None
    assert gone["error"] is not None and "404" in gone["error"]
    assert listed["agree"] is True
    assert len(op_runner.calls) == 1
    assert report["totals"]["errors"] == 1


def test_a_popular_post_is_judged_again_from_its_topic_json_by_the_post_judge(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    forum_store.admit_topic(conn, FORUM.id, 1234, int(time.time()) - 30 * 86400)
    forum_store.record_post(conn, FORUM.id, 1234, 5003, kept=0)
    op_runner, post_runner = FakeRunner(keep=False), FakeRunner(keep=True)

    report = _replay(conn, tmp_path, op_runner=op_runner, post_runner=post_runner)

    (entry,) = report["entries"]
    (call,) = post_runner.calls
    assert op_runner.calls == []
    assert "Another reply." in call["prompt"]
    assert call["web_fetch"] is False
    assert "Only posts about distributed systems." in call["prompt"]
    assert entry["rule"] == "B"
    assert entry["post_id"] == 5003
    assert entry["topic_url"] == "https://forum.example.com/t/my-forum-topic/1234"
    assert entry["source"] == "topic_json"
    assert entry["agree"] is False


def test_a_post_missing_from_its_topic_json_is_left_unjudged(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    forum_store.record_post(conn, FORUM.id, 1234, 7777, kept=1)
    post_runner = FakeRunner(keep=True)

    report = _replay(conn, tmp_path, op_runner=FakeRunner(keep=False), post_runner=post_runner)

    (entry,) = report["entries"]
    assert post_runner.calls == []
    assert entry["error"] == "post 7777 is not in topic 1234's JSON"
    assert entry["agree"] is None


def _html_topic_json(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/t/1234.json":
        return httpx.Response(200, text="<html><body>Please log in</body></html>")
    return _forum(request)


def test_a_topic_json_that_is_not_a_topic_leaves_a_rule_a_candidate_unjudged(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    _judged_op(conn, 1234, kept=1, at=int(time.time()))
    op_runner = FakeRunner(keep=False)

    report = _replay(conn, tmp_path, op_runner=op_runner, handler=_html_topic_json)

    (entry,) = report["entries"]
    assert op_runner.calls == []
    assert entry["verdict"] is None
    assert entry["agree"] is None
    assert entry["error"] is not None and "JSON" in entry["error"]
    assert report["totals"]["errors"] == 1


def test_a_topic_json_that_is_not_a_topic_is_named_as_the_cause_for_a_rule_b_candidate(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    forum_store.record_post(conn, FORUM.id, 1234, 5003, kept=1)
    post_runner = FakeRunner(keep=True)

    report = _replay(
        conn,
        tmp_path,
        op_runner=FakeRunner(keep=False),
        post_runner=post_runner,
        handler=_html_topic_json,
    )

    (entry,) = report["entries"]
    assert post_runner.calls == []
    assert entry["agree"] is None
    assert entry["error"] is not None and "JSON" in entry["error"]
    assert "is not in topic" not in entry["error"]


def test_only_verdicts_inside_the_window_are_judged_again(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    now = int(time.time())
    _judged_op(conn, 101, kept=0, at=now - 2 * 86400)
    _judged_op(conn, 102, kept=0, at=now)
    forum_store.admit_topic(conn, FORUM.id, 103, now)  # admitted, never judged

    report = _replay(conn, tmp_path, op_runner=FakeRunner(keep=False))

    assert [e["topic_id"] for e in report["entries"]] == [102]


def test_a_failed_latest_feed_is_reported_and_its_topics_read_from_their_json(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    _judged_op(conn, 1234, kept=0, at=int(time.time()))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/latest.rss":
            return httpx.Response(503, text="down")
        return _forum(request)

    report = _replay(conn, tmp_path, op_runner=FakeRunner(keep=False), handler=handler)

    (entry,) = report["entries"]
    assert entry["source"] == "topic_json"
    assert "503" in report["feed_errors"][FORUM.id]


def test_a_replay_cut_short_still_logs_what_it_judged(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    now = int(time.time())
    _judged_op(conn, 101, kept=0, at=now - 10)
    _judged_op(conn, 102, kept=0, at=now)

    @dataclass
    class OneThenStop(FakeRunner):
        def run(self, **kw: Any) -> RunOutput:
            if self.calls:
                raise KeyboardInterrupt
            return super().run(**kw)

    with pytest.raises(KeyboardInterrupt):
        _replay(conn, tmp_path, op_runner=OneThenStop(keep=False))

    (log,) = (tmp_path / "logs").iterdir()
    written = json.loads(log.read_text())
    assert written["complete"] is False
    assert [e["topic_id"] for e in written["entries"]] == [101]
