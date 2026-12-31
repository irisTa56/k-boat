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
    time.sleep(0.15)


@pytest.fixture
def slow_to_clear_away():
    yield
    time.sleep(0.15)


def test_quick():
    pass


def test_long():
    time.sleep(0.15)


def test_long_to_set_up(slow_to_make):
    pass


def test_long_to_clear_away(slow_to_clear_away):
    pass


def test_long_and_wrong():
    time.sleep(0.15)
    assert False, "what was wrong"


@pytest.mark.slow
def test_long_and_marked():
    time.sleep(0.15)
"""


def test_only_an_unmarked_test_past_the_limit_fails(tmp_path: Path) -> None:
    status, output = run_nested(tmp_path, _TIMED, workers=0)

    assert status == 1, output
    summary = [line for line in output.splitlines() if line.startswith(("FAILED", "ERROR"))]
    assert sorted(line.split(" - ")[0].split("::")[1] for line in summary) == [
        "test_long",
        "test_long_and_wrong",
        "test_long_to_clear_away",
        "test_long_to_set_up",
    ], output
    # A test that fails anyway says what was wrong, and not how long it took.
    assert "AssertionError: what was wrong" in output, output
    assert "test_long_and_wrong: its call took" not in output, output
