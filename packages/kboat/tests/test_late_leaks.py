"""A file leaked by a worker's last test still fails the run."""

import shutil
import subprocess
import sys
from pathlib import Path

_TESTS = Path(__file__).parent
_CONFIG = _TESTS.parent / "pyproject.toml"

_LEAKY = """
import pytest


class Holder:
    def __init__(self, path):
        self.handle = path.open("w")


@pytest.fixture
def holder(tmp_path):
    return Holder(tmp_path / "leaked.txt")


def test_last(holder):
    pass
"""


def test_a_late_leak_fails_a_run_with_workers(tmp_path: Path) -> None:
    shutil.copy(_TESTS / "conftest.py", tmp_path)
    (tmp_path / "test_leak.py").write_text(_LEAKY)

    command = [sys.executable, "-m", "pytest", "-n", "2", "--no-cov", "-p", "no:cacheprovider"]
    command += ["-c", str(_CONFIG), "--rootdir", str(tmp_path), str(tmp_path / "test_leak.py")]
    run = subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False
    )
    output = run.stdout + run.stderr

    assert run.returncode != 0, output
    assert "unclosed file" in output and "leaked.txt" in output, output
