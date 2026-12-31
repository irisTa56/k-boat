"""A test that takes too long fails, unless it is marked as one that has to."""

from pathlib import Path

from .nested import run_nested

_TIMED = """
import time

import conftest
import pytest

conftest.SLOW_SECONDS = 0.1


@pytest.fixture
def slow_to_make():
    time.sleep(0.2)


def test_quick():
    pass


def test_long():
    time.sleep(0.2)


def test_long_to_set_up(slow_to_make):
    pass


@pytest.mark.slow
def test_long_and_marked(slow_to_make):
    time.sleep(0.2)
"""


def test_only_an_unmarked_test_past_the_limit_fails(tmp_path: Path) -> None:
    status, output = run_nested(tmp_path, _TIMED, workers=0)

    assert status == 1, output
    summary = [line for line in output.splitlines() if line.startswith(("FAILED", "ERROR"))]
    assert sorted(line.split(" - ")[0].split("::")[1] for line in summary) == [
        "test_long",
        "test_long_to_set_up",
    ], output
    assert "2 passed" in output, output
