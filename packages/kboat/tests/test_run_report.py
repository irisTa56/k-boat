"""Where a run's logs go."""

import json
from pathlib import Path

import pytest

from kboat.run_report import emit, log_dir


def test_the_log_directory_may_start_at_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KBOAT_LOG_DIR", "~/elsewhere")
    assert log_dir() == tmp_path / "elsewhere"


def test_the_report_is_printed_when_the_log_directory_names_no_user(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Keep any log, wherever it is put, out of the checkout and the real home.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KBOAT_LOG_DIR", "~nosuchuser-kboat/logs")
    shown = {"outcome": "done"}
    emit("run", shown, shown)
    assert json.loads(capsys.readouterr().out).items() >= shown.items()


def test_a_test_that_names_no_log_directory_leaves_the_home_directory_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # `HOME` is moved, so that without the isolation the default is one under `tmp_path`.
    monkeypatch.setenv("HOME", str(tmp_path))
    assert not log_dir().is_relative_to(tmp_path)
