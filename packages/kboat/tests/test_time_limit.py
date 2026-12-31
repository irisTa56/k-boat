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


@pytest.fixture
def wrong_to_clear_away():
    yield
    assert False, "what was wrong"


def test_quick():
    pass


def test_long():
    time.sleep(0.15)


def test_long_to_set_up(slow_to_make):
    pass


def test_long_to_clear_away(slow_to_clear_away):
    pass


def test_long_and_wrong(wrong_to_clear_away):
    time.sleep(0.15)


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
    # A teardown that fails anyway says what was wrong, and not how long the test took.
    assert "AssertionError: what was wrong" in output, output
    assert "test_long_and_wrong took" not in output, output


_WRONG_AFTER_A_LONG_SETUP = """
import time

import conftest
import pytest

conftest.SLOW_SECONDS = 0.1


@pytest.fixture
def slow_to_make():
    time.sleep(0.15)


def test_wrong_after_a_long_setup(slow_to_make):
    assert False, "what the body found"
"""


# That the slow setup alone fails a run is held by `test_long_to_set_up` above.
def test_a_long_setup_does_not_hide_what_the_body_finds(tmp_path: Path) -> None:
    status, output = run_nested(tmp_path, _WRONG_AFTER_A_LONG_SETUP, workers=0)

    assert status == 1, output
    assert "AssertionError: what the body found" in output, output


_LONG_AND_PASSING_THOUGH_EXPECTED_TO_FAIL = """
import time

import conftest
import pytest

conftest.SLOW_SECONDS = 0.1


@pytest.mark.xfail(strict=False)
def test_long_and_passing_though_expected_to_fail():
    time.sleep(0.15)
"""


def test_a_long_pass_of_a_test_expected_to_fail_fails_the_run(tmp_path: Path) -> None:
    status, output = run_nested(tmp_path, _LONG_AND_PASSING_THOUGH_EXPECTED_TO_FAIL, workers=0)

    assert status == 1, output
