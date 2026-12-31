"""A file leaked by the last test fails the run, with worker processes and without."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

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


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_late_leak_fails_the_run(tmp_path: Path, workers: str) -> None:
    shutil.copy(_TESTS / "conftest.py", tmp_path)
    (tmp_path / "test_leak.py").write_text(_LEAKY)

    command = [sys.executable, "-m", "pytest", "-n", workers, "--no-cov", "-p", "no:cacheprovider"]
    command += ["-c", str(_CONFIG), "--rootdir", str(tmp_path), str(tmp_path / "test_leak.py")]
    run = subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False
    )
    output = run.stdout + run.stderr

    assert run.returncode != 0, output
    assert "unclosed file" in output and "leaked.txt" in output, output
