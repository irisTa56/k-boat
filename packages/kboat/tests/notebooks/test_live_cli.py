"""Behavior tests for the commands that open NotebookLM: their arguments, report and log."""

import contextlib
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.naming import note_slug
from kboat.nblm import NotebookLMUnavailableError
from kboat.notebooks import __main__ as cli

CALL = {
    "purpose": "article",
    "session_id": "s-1",
    "model": "m-1",
    "cost_usd": 0.1,
    "error": None,
    "answer": {},
}


@pytest.fixture
def given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """What each run was given; every one reports one source and is not stopped."""
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    runs: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def opened() -> Generator[None]:
        yield None

    def run(*args: Any, **kw: Any) -> tuple[dict[str, Any], bool]:
        runs.append({"args": args, **kw})
        return {"stopped": None, "sources": [{"slug": "a", "calls": [CALL]}]}, False

    monkeypatch.setattr(cli, "open_notebooklm", opened)
    monkeypatch.setattr(cli, "health", run)
    monkeypatch.setattr(cli, "check", run)
    return runs


def _run(*args: str) -> int:
    return cli.main(["--vault", "/vault", *args])


def test_what_each_phase_named_is_passed_on_apart_from_what_was_not_said(
    given: list[dict[str, Any]],
) -> None:
    assert _run("health", "--backfill", "3a50ff8a2bd4, b", "--pick", "none") == 0

    assert given[0]["reported"] == {"backfill": ["3a50ff8a2bd4", "b"], "distill": None, "pick": []}
    assert given[0]["args"] == (Path("/vault"),)


def test_the_report_names_each_session_and_the_log_holding_the_rest(
    given: list[dict[str, Any]], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _run("health")

    report = json.loads(capsys.readouterr().out)
    (log,) = (tmp_path / "logs").iterdir()
    assert report["log"] == str(log)
    assert report["sources"][0]["calls"] == [
        {"purpose": "article", "session_id": "s-1", "model": "m-1", "error": None}
    ]
    assert json.loads(log.read_text())["sources"][0]["calls"] == [CALL]


def test_one_source_is_named_by_its_slug_or_its_url(
    given: list[dict[str, Any]], tmp_path: Path
) -> None:
    url = "https://example.com/post?utm_source=x"
    (tmp_path / "text").write_text("記事")

    _run("check", "3a50ff8a2bd4")
    _run("check", url, "--text", str(tmp_path / "text"))

    assert [(g["args"][1], g["text"]) for g in given] == [
        ("3a50ff8a2bd4", None),
        (note_slug(url), "記事"),
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["health", "--pick", ""],
        ["health", "--pick", "a,,b"],
        ["health", "--pick", "../Queue/x"],
        ["check", "../Queue/x"],
        ["check", "http://[oops"],
        ["check", "a", "--text", "/no/such/file"],
        ["check", "a", "--text", "/dev/null"],
    ],
)
def test_an_argument_that_names_nothing_is_a_usage_error(
    given: list[dict[str, Any]], args: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        _run(*args)

    assert exit_.value.code == 2
    assert given == []


@pytest.mark.parametrize("command", [["health"], ["check", "a"]])
def test_a_stopped_run_exits_1_with_its_report(
    given: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    def stopped(*args: Any, **kw: Any) -> tuple[dict[str, Any], bool]:
        return {"stopped": "why", "sources": []}, True

    monkeypatch.setattr(cli, command[0], stopped)

    assert _run(*command) == 1
    assert json.loads(capsys.readouterr().out)["stopped"] == "why"


@pytest.mark.parametrize("command", [["health"], ["check", "a"]])
def test_an_unusable_login_exits_1_with_no_report(
    given: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    def unusable() -> None:
        raise NotebookLMUnavailableError("no stored login")

    monkeypatch.setattr(cli, "open_notebooklm", unusable)

    assert _run(*command) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no stored login" in captured.err
