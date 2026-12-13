"""CLI tests for the code-driven article run (``run-articles``).

The registry, seen-store, vault and criteria file are real (tmp); the network is an
httpx ``MockTransport`` and the model a fake runner.
"""

import contextlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from feed_filter import cli
from feed_filter.config import db_path, sites_path
from feed_filter.judge import RunOutput
from feed_filter.seen import open_db
from feed_filter.sites import SiteConfig, add_site
from kboat.canonical import canonical_url

FIXTURES = Path(__file__).parent / "fixtures"
FIRST = "https://example.com/posts/first"
SECOND = "https://example.com/posts/second"


@dataclass
class FakeRunner:
    """Keeps the entries whose URL is in ``keep``, drops the rest."""

    keep: set[str]
    prompts: list[str] = field(default_factory=list)

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        full_body: str | None,
        schema: Any = None,
        web_fetch: bool = True,
    ) -> RunOutput:
        self.prompts.append(prompt)
        keep = any(u in prompt for u in self.keep)
        return RunOutput(
            structured={"keep": keep, "wall": False, "title": "T", "summary": "g", "reason": "r"},
            session_id=f"s-{len(self.prompts)}",
            cost_usd=0.01,
            error=None,
        )


@pytest.fixture
def running(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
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
    runner = FakeRunner(keep={FIRST})
    monkeypatch.setattr(cli, "judge_runner", lambda: runner)
    return runner


def _kept(url: str) -> int | None:
    with contextlib.closing(open_db(db_path())) as conn:
        row = conn.execute(
            "SELECT kept FROM seen WHERE canonical_url = ?", (str(canonical_url(url)),)
        ).fetchone()
    return None if row is None else row[0]


def test_run_articles_gathers_judges_and_writes_every_new_entry(
    running: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["run-articles"])

    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert sorted((e["url"], e["outcome"]) for e in report["entries"]) == [
        (FIRST, "kept"),
        (SECOND, "dropped"),
    ]
    assert [s["site_id"] for s in report["sites"]] == ["ex"]
    assert json.loads(Path(report["log"]).read_text()) == report
    assert _kept(FIRST) == 1
    assert _kept(SECOND) == 0


def _gathered_anything() -> bool:
    with contextlib.closing(open_db(db_path())) as conn:
        health = conn.execute("SELECT COUNT(*) FROM site_health").fetchone()[0]
        seen = conn.execute("SELECT COUNT(*) FROM seen").fetchone()[0]
    return bool(health or seen)


def test_run_articles_without_a_vault_judges_nothing(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # No keep could be written, so no judgment is paid for and no gather is counted.
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(state_dir / "typo-vault"))

    rc = cli.main(["run-articles"])

    assert rc == 1
    assert "absent" in capsys.readouterr().err
    assert running.prompts == []
    assert not _gathered_anything()


def test_run_articles_without_criteria_judges_nothing(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(state_dir / "absent.md"))

    rc = cli.main(["run-articles"])

    assert rc == 1
    assert "no selection criteria" in capsys.readouterr().err
    assert running.prompts == []
    assert not _gathered_anything()


def test_run_articles_exits_non_zero_when_a_write_failure_stopped_it(
    running: FakeRunner, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The scheduled task notifies on this exit, as on `remind`'s.
    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("feed_filter.article_run.write_feed_note", refuse)

    rc = cli.main(["run-articles"])

    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["stopped"] == "OSError: disk full"


def test_run_articles_with_a_vault_the_os_refuses_to_stat_says_refused_not_absent(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A vault that cannot be read is not a vault that is absent: the two need
    # different actions from a human.
    parent = state_dir / "locked-parent"
    parent.mkdir()
    vault = parent / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    parent.chmod(0o000)
    try:
        rc = cli.main(["run-articles"])
        err = capsys.readouterr().err
    finally:
        parent.chmod(0o700)

    assert rc == 1
    assert "refused" in err
    assert "no vault" not in err
    assert running.prompts == []
    assert not _gathered_anything()
