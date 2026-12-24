"""Tests for the `kboat-repos` command's own part: dispatch, `add`'s report and exit."""

import json
from pathlib import Path
from typing import Any

import pytest

from kboat.judgement import Calls
from kboat.lock import vault_lock
from kboat.repos import add
from kboat.repos.__main__ import main
from kboat.repos.catalogue import CATALOGUED, Catalogued, Outcome

URL = "https://github.com/google/A2A"


def test_usage_and_unknown_subcommand(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert main(["--help"]) == 0
    assert main(["bogus"]) == 2
    assert "unknown subcommand: 'bogus'" in capsys.readouterr().err


def _add(*args: str) -> int:
    return main(["add", *args, "--vault", "/vault", "--today", "20261224"])


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    return tmp_path / "logs"


def _ending(monkeypatch: pytest.MonkeyPatch, outcome: Outcome) -> list[dict[str, Any]]:
    """Have the cataloguing end so, with one model call made; what it was given is returned."""
    given: list[dict[str, Any]] = []

    def catalogue(record: dict[str, Any], *, calls: Calls, **kw: Any) -> Catalogued:
        given.append({"record": record, **kw})
        calls.records.append(
            {
                "purpose": "classify_repo",
                "session_id": "s-1",
                "model": "m-1",
                "cost_usd": 0.1,
                "error": None,
                "answer": {},
            }
        )
        return Catalogued(URL, "slug", outcome, "why", ["careful"])

    monkeypatch.setattr(add, "catalogue", catalogue)
    monkeypatch.setattr(add, "gather", lambda url, *, today: {"url": url, "today": today})
    return given


def test_add_reports_how_the_repository_ended(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], logs: Path
) -> None:
    given = _ending(monkeypatch, Outcome.CREATED)

    assert _add(URL) == 0

    report = json.loads(capsys.readouterr().out)
    (log,) = logs.iterdir()
    assert report == {
        "url": URL,
        "slug": "slug",
        "outcome": "created",
        "reason": "why",
        "warnings": ["careful"],
        "calls": [{"purpose": "classify_repo", "session_id": "s-1", "model": "m-1", "error": None}],
        "log": str(log),
    }
    assert json.loads(log.read_text())["calls"][0]["cost_usd"] == 0.1
    assert given[0]["record"]["url"] == URL
    assert (given[0]["vault"], given[0]["today"]) == (Path("/vault"), "2026-12-24")


@pytest.mark.usefixtures("logs")
@pytest.mark.parametrize("outcome", Outcome)
def test_adds_exit_says_whether_a_note_stands(
    monkeypatch: pytest.MonkeyPatch, outcome: Outcome
) -> None:
    _ending(monkeypatch, outcome)

    assert _add(URL) == (0 if outcome in CATALOGUED else 1)


@pytest.mark.usefixtures("logs")
def test_a_url_that_is_not_githubs_is_no_repository(capsys: pytest.CaptureFixture[str]) -> None:
    # Decided before `gh` or a model is reached.
    assert _add("https://example.com/not-github") == 1
    assert json.loads(capsys.readouterr().out)["outcome"] == "not_a_repository"


def test_refresh_dispatches(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # A dry run, so the lock is not what fails first: no Repos/ under the vault is
    # exit 1 with the report, the folder named among its anomalies.
    assert main(["refresh", "--dry-run", "--vault", str(tmp_path)]) == 1
    out = json.loads(capsys.readouterr().out)
    assert [a["path"] for a in out["anomalies"]] == ["Repos"]


def test_refresh_dry_run_reads_a_locked_vault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Read-only, so it neither takes the lock nor waits on one.
    (tmp_path / "Repos").mkdir()
    with vault_lock(tmp_path):
        rc = main(["refresh", "--vault", str(tmp_path), "--dry-run", "--today", "2026-06-06"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["counts"]["total"] == 0
