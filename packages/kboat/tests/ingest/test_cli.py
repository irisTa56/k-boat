"""Behavior tests for the `kboat-ingest` command's own part: arguments, report and log."""

import contextlib
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.ingest import __main__ as cli
from kboat.ingest.run import Ingest, Outcome
from kboat.nblm import NotebookLMUnavailableError

URL = "https://example.com/post"


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))

    @contextlib.contextmanager
    def opened() -> Generator[None]:
        yield None

    monkeypatch.setattr(cli, "open_notebooklm", opened)
    return tmp_path / "logs"


def _ending(monkeypatch: pytest.MonkeyPatch, outcome: Outcome) -> list[dict[str, Any]]:
    """Have the ingest end so, with one model call made; what it was given is returned."""
    given: list[dict[str, Any]] = []

    def ingest_page(url: str, link_text: str, *, calls: Any, **kw: Any) -> Ingest:
        given.append({"url": url, "link_text": link_text, **kw})
        calls.records.append(
            {
                "purpose": "title",
                "session_id": "s-1",
                "model": "m-1",
                "cost_usd": 0.1,
                "error": None,
                "answer": {},
            }
        )
        return Ingest(url, "slug", outcome, "why", ["careful"], {"title": "題"})

    monkeypatch.setattr(cli, "ingest_page", ingest_page)
    return given


def _run(*args: str) -> int:
    return cli.main(["url", *args, "--vault", "/vault", "--today", "2026-12-19"])


def test_the_report_names_each_session_and_the_log_holding_the_rest(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], logs: Path
) -> None:
    given = _ending(monkeypatch, Outcome.INGESTED)

    assert _run(URL, "--title", "a link") == 0

    report = json.loads(capsys.readouterr().out)
    (log,) = logs.iterdir()
    assert report == {
        "url": URL,
        "slug": "slug",
        "outcome": "ingested",
        "reason": "why",
        "warnings": ["careful"],
        "evidence": {"title": "題"},
        "calls": [{"purpose": "title", "session_id": "s-1", "model": "m-1", "error": None}],
        "log": str(log),
    }
    assert json.loads(log.read_text())["calls"][0]["cost_usd"] == 0.1
    assert given[0]["link_text"] == "a link"
    assert given[0]["vault"] == Path("/vault")
    assert given[0]["today"] == "2026-12-19"


@pytest.mark.parametrize("outcome", Outcome)
def test_the_exit_says_whether_the_capture_is_settled(
    monkeypatch: pytest.MonkeyPatch, logs: Path, outcome: Outcome
) -> None:
    _ending(monkeypatch, outcome)

    unsettled = {Outcome.RETRY, Outcome.NEEDS_HUMAN}
    assert _run(URL) == (1 if outcome in unsettled else 0)


@pytest.mark.parametrize(
    "url", ["https://github.com/a/b", "https://www.GitHub.com/a/b/blob/main/x.md"]
)
def test_a_github_url_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], logs: Path, url: str
) -> None:
    given = _ending(monkeypatch, Outcome.INGESTED)

    with pytest.raises(SystemExit) as exit_:
        _run(url)

    assert exit_.value.code == 2
    assert "kboat-repos" in capsys.readouterr().err
    assert given == []


@pytest.mark.parametrize(
    "url",
    ["http://[oops", "https://example.com:99999/a"],
    ids=["a malformed IPv6 literal", "a port past 65535"],
)
def test_a_url_no_parser_can_take_is_refused_as_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], logs: Path, url: str
) -> None:
    given = _ending(monkeypatch, Outcome.INGESTED)

    with pytest.raises(SystemExit) as exit_:
        _run(url)

    assert exit_.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert url in captured.err
    assert given == []


@pytest.mark.parametrize("command", [["url", URL], ["queue"], ["backfill"]])
def test_an_unusable_login_reports_nothing_ingested(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    logs: Path,
    command: list[str],
) -> None:
    given = _ending(monkeypatch, Outcome.INGESTED)

    def unusable() -> None:
        raise NotebookLMUnavailableError("no stored login")

    monkeypatch.setattr(cli, "open_notebooklm", unusable)

    assert cli.main([*command, "--vault", "/vault"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no stored login" in captured.err
    assert given == []


def test_a_log_that_cannot_be_written_costs_only_the_log(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], logs: Path
) -> None:
    _ending(monkeypatch, Outcome.INGESTED)
    logs.write_text("a file where the directory should be")

    assert _run(URL) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out)["log"] is None
    assert "log" in captured.err


def test_a_rebuild_is_asked_for_by_its_flag(monkeypatch: pytest.MonkeyPatch, logs: Path) -> None:
    given = _ending(monkeypatch, Outcome.INGESTED)

    _run(URL)
    _run(URL, "--rebuild")

    assert [g["rebuild"] for g in given] == [False, True]


@pytest.mark.parametrize("unread", [False, True])
def test_the_queue_report_keeps_its_calls_short_and_the_log_whole(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    logs: Path,
    unread: bool,
) -> None:
    call = {
        "purpose": "title",
        "session_id": "s-1",
        "model": "m-1",
        "cost_usd": 0.1,
        "error": None,
        "answer": {},
    }
    made = {
        "captures": [{"path": "Queue/a.md", "outcome": "needs_human", "calls": [call]}],
        "repos": [{"path": "Queue/b.md", "outcome": "created", "calls": [call]}],
        "anomalies": [],
    }
    given: list[dict[str, Any]] = []

    def drain(vault: Path, **kw: Any) -> tuple[dict[str, Any], bool]:
        given.append({"vault": vault, **kw})
        return made, unread

    monkeypatch.setattr(cli, "drain", drain)

    # A capture left for a person is in the report; only a folder unread is an exit 1.
    assert cli.main(["queue", "--vault", "/vault", "--today", "2026-12-19"]) == int(unread)

    report = json.loads(capsys.readouterr().out)
    (log,) = logs.iterdir()
    short = [{"purpose": "title", "session_id": "s-1", "model": "m-1", "error": None}]
    assert report == {
        "captures": [{**made["captures"][0], "calls": short}],
        "repos": [{**made["repos"][0], "calls": short}],
        "anomalies": [],
        "log": str(log),
    }
    assert json.loads(log.read_text()) == made
    assert (given[0]["vault"], given[0]["today"]) == (Path("/vault"), "2026-12-19")


def test_a_source_read_off_github_can_be_rebuilt(
    monkeypatch: pytest.MonkeyPatch, logs: Path
) -> None:
    # Its note already says it is a source, so there is nothing left to ask gather.
    given = _ending(monkeypatch, Outcome.INGESTED)

    assert _run("https://github.com/a/b/blob/main/x.md", "--rebuild") == 0
    assert len(given) == 1


@pytest.mark.parametrize("unread", [False, True])
def test_the_backfill_reports_as_the_queue_does(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    logs: Path,
    unread: bool,
) -> None:
    call = {"purpose": "describe", "session_id": "s-1", "model": "m-1", "error": None}
    entry = {"slug": "s", "outcome": "filled"}
    made = {"backfill": [{**entry, "calls": [{**call, "cost_usd": 0.1}]}], "anomalies": []}
    monkeypatch.setattr(cli, "backfill_all", lambda _vault, **_kw: (made, unread))

    assert cli.main(["backfill", "--vault", "/vault"]) == int(unread)

    report = json.loads(capsys.readouterr().out)
    (log,) = logs.iterdir()
    expected = {"backfill": [{**entry, "calls": [call]}], "anomalies": [], "log": str(log)}
    assert report == expected
    assert json.loads(log.read_text()) == made
