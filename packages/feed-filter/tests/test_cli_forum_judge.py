"""CLI tests for the code-driven forum judge commands (``judge-topic``, ``replay-forum``).

The registry, seen-store and criteria file are real (tmp); the forum is an httpx
``MockTransport`` and the model a fake runner per model name.
"""

import contextlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from feed_filter import cli, forum_store
from feed_filter.config import db_path, sites_path
from feed_filter.seen import open_db
from feed_filter.sites import SiteConfig, add_site
from kboat.model_call import RunOutput, ServedText

FIXTURES = Path(__file__).parent / "fixtures"


@dataclass
class FakeRunner:
    prompts: list[str] = field(default_factory=list)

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
        return RunOutput(
            structured={"keep": True, "title": "t", "summary": "s", "reason": "r"},
            session_id="s-1",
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
def runners(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeRunner]:
    """A registered forum, a criteria file, the forum served over a fake network."""
    add_site(
        sites_path(),
        SiteConfig(id="fo", name="Forum", forum_url="https://forum.example.com"),
    )
    criteria = state_dir / "selection.md"
    criteria.write_text("# criteria\n")
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))
    monkeypatch.setenv("FEED_FILTER_LOG_DIR", str(state_dir / "logs"))
    monkeypatch.setattr(
        cli, "build_client", lambda: httpx.Client(transport=httpx.MockTransport(_forum))
    )
    by_model = {"sonnet": FakeRunner(), "haiku": FakeRunner()}
    monkeypatch.setattr(cli, "judge_runner", lambda model="haiku": by_model[model])
    return by_model


def _out(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def test_judge_topic_judges_an_opening_post_on_sonnet_and_records_nothing(
    runners: dict[str, FakeRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["judge-topic", "--site-id", "fo", "--topic-id", "101"])

    assert code == 0
    out = _out(capsys)
    assert out["rule"] == "A"
    assert out["source"] == "feed"
    assert out["verdict"]["keep"] is True
    assert "OP text for topic one." in runners["sonnet"].prompts[0]
    assert runners["haiku"].prompts == []
    with contextlib.closing(open_db(db_path())) as conn:
        assert conn.execute("SELECT count(*) FROM forum_watch").fetchone() == (0,)


def test_judge_topic_tells_the_caller_when_latest_rss_could_not_be_fetched(
    runners: dict[str, FakeRunner],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forum_down(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/latest.rss":
            return httpx.Response(503, text="down")
        return _forum(request)

    monkeypatch.setattr(
        cli, "build_client", lambda: httpx.Client(transport=httpx.MockTransport(forum_down))
    )

    code = cli.main(["judge-topic", "--site-id", "fo", "--topic-id", "1234"])

    assert code == 0
    captured = capsys.readouterr()
    assert "503" in captured.err
    assert "latest.rss" in captured.err
    out = json.loads(captured.out)
    assert out["source"] == "topic_json"


def test_judge_topic_with_a_post_judges_that_post_on_haiku(
    runners: dict[str, FakeRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["judge-topic", "--site-id", "fo", "--topic-id", "1234", "--post-id", "5003"])

    assert code == 0
    out = _out(capsys)
    assert out["rule"] == "B"
    assert out["post_id"] == 5003
    assert "Another reply." in runners["haiku"].prompts[0]
    assert runners["sonnet"].prompts == []


def test_judge_topic_refuses_an_article_site(
    runners: dict[str, FakeRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    add_site(sites_path(), SiteConfig(id="ex", name="Ex", feed_url="https://example.com/f.xml"))

    code = cli.main(["judge-topic", "--site-id", "ex", "--topic-id", "1"])

    assert code == 1
    assert "not a forum" in capsys.readouterr().err
    assert runners["sonnet"].prompts == [] and runners["haiku"].prompts == []


def test_replay_forum_sends_each_rule_to_its_own_model(
    runners: dict[str, FakeRunner], state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with contextlib.closing(open_db(db_path())) as conn:
        forum_store.admit_topic(conn, "fo", 101, int(time.time()))
        forum_store.set_op_verdict(conn, "fo", 101, 1)
        forum_store.record_post(conn, "fo", 1234, 5003, kept=1)
    now = datetime.now()

    code = cli.main(
        [
            "replay-forum",
            "--since",
            (now - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"),
            "--until",
            (now + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"),
        ]
    )

    assert code == 0
    report = _out(capsys)
    assert [e["rule"] for e in report["entries"]] == ["A", "B"]
    assert report["totals"]["agreed"] == 2
    assert len(runners["sonnet"].prompts) == 1 and len(runners["haiku"].prompts) == 1
    assert Path(report["log"]).parent == state_dir / "logs"


def test_replay_forum_refuses_where_there_is_no_seen_store(
    runners: dict[str, FakeRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["replay-forum", "--since", "2026-12-01 00:00", "--until", "2026-12-02 00:00"])

    assert code == 1
    assert "no seen-store" in capsys.readouterr().err
    assert not db_path().exists()
