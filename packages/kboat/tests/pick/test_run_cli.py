"""Behavior tests for `kboat-pick run`: its arguments, report, log and exit code."""

import json
from pathlib import Path
from typing import Any

import pytest

from kboat.pick import __main__ as cli

CALL = {
    "purpose": "shortlist",
    "session_id": "s-1",
    "model": "m-1",
    "cost_usd": 0.1,
    "error": None,
    "answer": {},
}
BODY_CALL = {**CALL, "purpose": "body", "slug": "web1", "session_id": "r-1"}


@pytest.fixture
def given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    runs: list[dict[str, Any]] = []

    def run(*args: Any, **kw: Any) -> tuple[dict[str, Any], bool]:
        runs.append({"args": args, **kw})
        return {"stopped": None, "calls": [CALL, BODY_CALL]}, kw["today"] == "2026-01-01"

    monkeypatch.setattr(cli, "run", run)
    return runs


def test_the_run_is_given_the_vault_the_day_and_whether_to_write(
    given: list[dict[str, Any]],
) -> None:
    assert cli.main(["--vault", "/vault", "run", "--today", "2026-06-12", "--dry-run"]) == 0

    assert given[0]["args"] == (Path("/vault"),)
    assert (given[0]["today"], given[0]["dry_run"], given[0]["lookback_days"]) == (
        "2026-06-12",
        True,
        14,
    )


def test_the_deciding_model_is_the_one_asked_for_and_each_body_is_read_by_haiku(
    given: list[dict[str, Any]],
) -> None:
    cli.main(["--vault", "/vault", "run", "--model", "opus"])

    assert given[0]["deciding"].model == "opus"
    assert given[0]["reading"].model == "haiku"
    assert given[0]["dry_run"] is False


def test_without_a_model_asked_for_sonnet_decides(given: list[dict[str, Any]]) -> None:
    cli.main(["--vault", "/vault", "run"])

    assert given[0]["deciding"].model == "sonnet"


def test_the_report_names_each_session_and_the_log_holding_each_answer(
    given: list[dict[str, Any]], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    cli.main(["--vault", "/vault", "run"])

    report = json.loads(capsys.readouterr().out)
    (log,) = (tmp_path / "logs").iterdir()
    assert report["log"] == str(log)
    assert report["calls"] == [
        {"purpose": "shortlist", "session_id": "s-1", "model": "m-1", "error": None},
        {"purpose": "body", "slug": "web1", "session_id": "r-1", "model": "m-1", "error": None},
    ]
    assert json.loads(log.read_text())["calls"] == [CALL, BODY_CALL]


def test_a_run_that_stopped_exits_1_with_its_report(
    given: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--vault", "/vault", "run", "--today", "2026-01-01"]) == 1
    assert json.loads(capsys.readouterr().out)["stopped"] is None


def test_a_negative_look_back_is_refused_before_the_run_starts(
    given: list[dict[str, Any]],
) -> None:
    with pytest.raises(SystemExit) as exc:  # argparse's `parser.error` exits with code 2
        cli.main(["--vault", "/vault", "run", "--lookback-days", "-1"])

    assert exc.value.code == 2
    assert given == []


def test_a_look_back_of_zero_is_given_to_the_run(given: list[dict[str, Any]]) -> None:
    cli.main(["--vault", "/vault", "run", "--lookback-days", "0"])

    assert given[0]["lookback_days"] == 0
