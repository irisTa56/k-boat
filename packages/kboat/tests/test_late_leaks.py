"""A file leaked by the last test fails the run, with worker processes and without."""

from pathlib import Path

import pytest

from .nested import run_nested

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


@pytest.mark.parametrize(
    "workers",
    [
        0,
        # Slow, since pytest starts here with worker processes of its own.
        pytest.param(2, marks=pytest.mark.slow),
    ],
)
def test_a_late_leak_fails_the_run(tmp_path: Path, workers: int) -> None:
    status, output = run_nested(tmp_path, _LEAKY, workers=workers)

    assert status != 0, output
    assert "unclosed file" in output and "leaked.txt" in output, output
