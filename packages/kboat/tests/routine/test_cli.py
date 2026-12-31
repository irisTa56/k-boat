"""`kboat-routine`: what a scheduler reads off the command."""

import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kboat.routine import __main__ as cli
from kboat.routine.phase import _STOPS
from kboat.routine.verdict import ANOMALY

from .world import Launcher


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    # So that what the command sets for its phases is undone.
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", "elsewhere")
    made = tmp_path / "vault"
    (made / "Reviews").mkdir(parents=True)
    # The command sets a handler for each of them, which would outlive the test.
    before = {stop: signal.getsignal(stop) for stop in _STOPS}
    yield made
    for stop, handler in before.items():
        signal.signal(stop, handler)


def _log(vault: Path) -> dict[str, Any]:
    [log] = (vault.parent / "logs").glob("routine-*.json")
    return json.loads(log.read_text(encoding="utf-8"))


def test_a_vault_short_of_its_folders_ends_the_run_after_the_check_alone(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--vault", str(vault), "--today", "2026-12-25"]) == 0
    assert capsys.readouterr().out == f"{ANOMALY}\n"
    [doctor] = _log(vault)["phases"]
    assert (doctor["phase"], doctor["exit_code"]) == ("doctor", 1)
    note = (vault / "Reviews" / "2026-12-25.md").read_text(encoding="utf-8")
    assert "- doctor: exited 1" in note
    assert "Not run: auth, refresh," in note


def test_the_phases_are_given_the_vault_named_and_the_log_s_path_is_told(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "launch", Launcher())
    assert cli.main(["--vault", str(vault), "--today", "2026-12-25"]) == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert f"log: {vault.parent / 'logs'}" in err
    assert os.environ["OBSIDIAN_VAULT_PATH"] == str(vault)


# The child a hanging phase runs: it says in one file that it is at work, and in another that
# it cleaned up, which it does only where it is asked to end.
_TIDY = """
import sys, time
from pathlib import Path

try:
    Path(sys.argv[1]).write_text("at work")
    time.sleep(60)
except KeyboardInterrupt:
    Path(sys.argv[2]).write_text("cleaned up")
"""

# `kboat-routine` as a shell starts a background job, with SIGINT ignored, and with its
# first phase replaced by one that hangs, and is past its time once it is at work.
_IN_THE_BACKGROUND = f"""
import signal, sys
from pathlib import Path

signal.signal(signal.SIGINT, signal.SIG_IGN)

import pytest

from kboat.routine import __main__ as cli
from tests.routine.limit import LIMIT, pass_limit_once_written

pass_limit_once_written(pytest.MonkeyPatch(), Path(sys.argv[1]))
real = cli.launch


def hanging(phase, argv, *, seconds):
    return real(phase, [sys.executable, "-c", {_TIDY!r}, *sys.argv[1:3]], seconds=LIMIT)


cli.launch = hanging
raise SystemExit(cli.main(sys.argv[3:]))
"""


def test_a_phase_gets_to_clean_up_where_the_run_was_started_deaf_to_sigint(
    vault: Path, tmp_path: Path
) -> None:
    at_work, cleaned = tmp_path / "at-work", tmp_path / "cleaned"
    argv = [sys.executable, "-c", _IN_THE_BACKGROUND, str(at_work), str(cleaned)]
    argv += ["--vault", str(vault), "--today", "2026-12-25"]
    # From the package's folder, for the `tests` package.
    root = Path(__file__).parents[2]
    ran = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=60, check=False)
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == f"{ANOMALY}\n"
    assert cleaned.exists()
