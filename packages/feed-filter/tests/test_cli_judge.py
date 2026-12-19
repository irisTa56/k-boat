"""CLI tests for the code-driven judge commands (``replay-judge``, ``judge-entry``).

The registry, seen-store and criteria file are real (tmp); the network is an httpx
``MockTransport`` and the model a fake runner.
"""

import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import claude_agent_sdk
import httpx
import pytest

from feed_filter import cli
from feed_filter.config import db_path, sites_path
from feed_filter.judge import JudgeTask, judge
from feed_filter.seen import open_db, record
from feed_filter.sites import SiteConfig, add_site
from kboat.canonical import canonical_url
from kboat.model_call import RunOutput, ServedText

FIXTURES = Path(__file__).parent / "fixtures"
FIRST = "https://example.com/posts/first"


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
            structured={"keep": True, "wall": False, "title": "t", "summary": "s", "reason": "r"},
            session_id="s-1",
            cost_usd=0.01,
            error=None,
        )


@pytest.fixture
def judging(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    """A registered feed site, a criteria file, a feed served over a fake network."""
    add_site(sites_path(), SiteConfig(id="ex", name="Ex", feed_url="https://example.com/f.xml"))
    criteria = state_dir / "selection.md"
    criteria.write_text("# criteria\n")
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))
    monkeypatch.setenv("FEED_FILTER_LOG_DIR", str(state_dir / "logs"))

    def serve_feed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=(FIXTURES / "rss.xml").read_bytes())

    monkeypatch.setattr(
        cli, "build_client", lambda: httpx.Client(transport=httpx.MockTransport(serve_feed))
    )
    runner = FakeRunner()
    monkeypatch.setattr(cli, "judge_runner", lambda: runner)
    return runner


def _out(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def _local(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def test_replay_judge_reports_the_window_given_in_local_time(
    judging: FakeRunner, state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with contextlib.closing(open_db(db_path())) as conn:
        record(conn, canonical_url(FIRST), "ex", "First Post", 1)
    now = datetime.now()

    code = cli.main(
        [
            "replay-judge",
            "--since",
            _local(now - timedelta(minutes=1)),
            "--until",
            _local(now + timedelta(minutes=1)),
        ]
    )

    assert code == 0
    report = _out(capsys)
    assert report["totals"]["agreed"] == 1
    assert Path(report["log"]).parent == state_dir / "logs"


def test_judge_entry_judges_one_entry_from_its_feed_body_and_records_nothing(
    judging: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["judge-entry", "--site-id", "ex", "--url", FIRST, "--title", "First Post"])

    assert code == 0
    out = _out(capsys)
    assert out["verdict"]["keep"] is True
    assert out["body_source"] == "feed"
    assert out["session_id"] == "s-1"
    assert "Summary of first post." in judging.prompts[0]
    with contextlib.closing(open_db(db_path())) as conn:
        assert conn.execute("SELECT count(*) FROM seen").fetchone() == (0,)


def test_without_criteria_nothing_is_judged(
    judging: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(state_dir / "absent.md"))

    code = cli.main(["judge-entry", "--site-id", "ex", "--url", FIRST])

    assert code == 1
    assert judging.prompts == []
    assert "no selection criteria" in capsys.readouterr().err


def test_judge_entry_refuses_a_forum_site(
    judging: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    add_site(sites_path(), SiteConfig(id="fo", name="Forum", forum_url="https://forum.example.com"))

    code = cli.main(["judge-entry", "--site-id", "fo", "--url", FIRST])

    assert code != 0
    assert capsys.readouterr().err != ""
    assert judging.prompts == []


def test_judge_entry_without_a_title_shows_the_judge_the_feed_entrys_title(
    judging: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["judge-entry", "--site-id", "ex", "--url", FIRST])

    assert code == 0
    capsys.readouterr()
    assert "First Post" in judging.prompts[0]


def test_replay_judge_without_a_seen_store_fails_and_creates_none(
    judging: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = state_dir / "absent" / "feed-filter.db"
    monkeypatch.setenv("FEED_FILTER_DB", str(store))
    now = datetime.now()

    code = cli.main(
        [
            "replay-judge",
            "--since",
            _local(now - timedelta(minutes=1)),
            "--until",
            _local(now + timedelta(minutes=1)),
        ]
    )

    assert code != 0
    assert capsys.readouterr().err != ""
    assert judging.prompts == []
    assert not store.exists()
    assert not store.parent.exists()


def test_the_shipped_runner_gives_the_judge_the_body_tool_and_nothing_to_write_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The tool's qualified name and the directory are the judge's and the transcript
    # reader's view of this run, fixed here rather than by the shared runner.
    seen: list[Any] = []

    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        seen.append(options)
        return
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    task = JudgeTask("blog", "https://blog.example/post", "t", "feed", None, "whole body")

    judge(task, criteria="# Criteria", runner=cli.judge_runner())

    (options,) = seen
    assert options.model == "haiku"
    assert options.max_turns == 8
    assert options.tools == ["WebFetch"]
    assert options.allowed_tools == ["WebFetch", "mcp__feed_filter__full_body"]
    assert str(options.cwd) == "/tmp/feed-filter-judge"
