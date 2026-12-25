"""Where a run's logs go."""

from pathlib import Path

import pytest

from kboat.run_report import log_dir


def test_the_log_directory_may_start_at_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KBOAT_LOG_DIR", "~/elsewhere")
    assert log_dir() == tmp_path / "elsewhere"
