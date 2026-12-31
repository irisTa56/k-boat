"""Shared fixtures and helpers for the `kboat` suite."""

import fcntl
import os
import tempfile
import traceback
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from typing import Any

import pytest

import kboat.judgement
import kboat.lock
from kboat.lock import LOCK_DIR_ENV, lock_file

# The home directory the suite started under, read before any test can move `HOME`.
_REAL_LOCK_ROOT = Path(os.path.expanduser("~")) / ".k-boat"


def _names_under(root: Path) -> frozenset[str]:
    return (
        frozenset(str(p.relative_to(root)) for p in root.rglob("*"))
        if root.is_dir()
        else frozenset()
    )


_REAL_LOCK_NAMES = _names_under(_REAL_LOCK_ROOT)


# How long a test may take, its setup and teardown included, unless marked `slow`. A commit waits
# for the whole suite, and a few tests that wait or start processes come to most of its time. It
# leaves room for a machine that several runs of the suite share.
SLOW_SECONDS = 2.0

_TAKEN = pytest.StashKey[float]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Fail a test over the limit, at its teardown: failed any sooner, a long setup would keep
    the test itself from running, and an unexpected pass would not count against the run."""
    report = yield
    taken = item.stash[_TAKEN] = item.stash.get(_TAKEN, 0.0) + call.duration
    if (
        call.when == "teardown"
        and report.passed
        and taken > SLOW_SECONDS
        and not item.get_closest_marker("slow")
    ):
        report.outcome = "failed"
        report.longrepr = (
            f"{item.nodeid} took {taken:.2f} s, over the {SLOW_SECONDS} s a test may take. "
            "Make it quicker, or where the time is what it tests, mark it `@pytest.mark.slow` "
            "and say why there."
        )
    return report


# Where each `pytest-xdist` worker leaves what failed after it had reported itself finished.
_LATE_FAILURES = pytest.StashKey[Path]()


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    config: pytest.Config = node.config
    if _LATE_FAILURES not in config.stash:
        made = tempfile.TemporaryDirectory()
        config.add_cleanup(made.cleanup)
        config.stash[_LATE_FAILURES] = Path(made.name)
    node.workerinput["late_failures"] = str(config.stash[_LATE_FAILURES])


@pytest.hookimpl(wrapper=True)
def pytest_unconfigure(config: pytest.Config) -> Iterator[None]:
    """Have a failure here in a worker, such as a leaked file pytest finds only now, fail
    the run, as it does without workers: `pytest-xdist` drops one that comes this late."""
    try:
        yield
    except Exception:
        worker = getattr(config, "workerinput", None)
        if worker is not None:
            left = Path(worker["late_failures"]) / worker["workerid"]
            left.write_text(traceback.format_exc(), encoding="utf-8")
        raise
    if _LATE_FAILURES in config.stash:
        # The workers have ended by now: `pytest-xdist` waits for them as the session finishes.
        late = sorted(config.stash[_LATE_FAILURES].iterdir())
        if late:
            raise RuntimeError("\n".join(f"{p.name}: {p.read_text('utf-8')}" for p in late))


@pytest.fixture(autouse=True)
def isolate_k_boat_home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep every vault lock a test takes, and every log it writes, out of the real home.

    Directories of their own rather than `tmp_path`, which many tests use as the vault
    and some make read-only. Set through a `MonkeyPatch` of its own rather than the
    test's, so a test calling `monkeypatch.undo()` mid-way does not undo it too. The
    check after the test is what would notice a test that reached the real `~/.k-boat`
    anyway; it compares names only, so a real run holding its own lock meanwhile does
    not fail it.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(LOCK_DIR_ENV, str(tmp_path_factory.mktemp("locks")))
        mp.setenv("KBOAT_LOG_DIR", str(tmp_path_factory.mktemp("logs")))
        yield
    assert _names_under(_REAL_LOCK_ROOT) == _REAL_LOCK_NAMES, (
        f"something was created under {_REAL_LOCK_ROOT} since the suite started, "
        "not necessarily by this test"
    )


@pytest.fixture(autouse=True)
def no_choice_of_the_reader_is_set() -> Iterator[None]:
    """Keep what the reader names in the environment, which mise may set, out of every test.

    A test that turns on one then fails on every machine or on none, CI's included.
    """
    with pytest.MonkeyPatch.context() as mp:
        for name in (
            "KBOAT_QUESTIONS_FILE",
            "KBOAT_NOTES_DIRS",
            "KBOAT_NOTES_SKIP_PROPERTIES",
            "KBOAT_LATEST_REVIEW_NAME",
            "KBOAT_WRITING_GUIDES",
        ):
            mp.delenv(name, raising=False)
        yield


@pytest.fixture(autouse=True)
def no_failed_call_is_marked_refused() -> Iterator[None]:
    """Hold every test to a failed call's record carrying its `error` and no `refused`.

    Here rather than in a test for each caller, since the rule is one for every caller,
    a new one among them.
    """
    kept: list[dict[str, Any]] = []
    on_record = kboat.judgement._on_record

    def watched(records: list[dict[str, Any]], *args: Any) -> dict[str, Any] | str:
        got = on_record(records, *args)
        kept.append(records[-1])
        return got

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(kboat.judgement, "_on_record", watched)
        yield
    assert [r for r in kept if r["error"] is not None and "refused" in r] == []


@pytest.fixture
def lock_is_held() -> Callable[[Path], bool]:
    """A probe for whether anything holds the vault lock right now, from another fd.

    The lock file outlives every hold, so its existence says nothing — only trying to
    take it does. A separate open file description, so `flock` answers as it would for
    another process even when this is the one holding it.

    A fixture rather than an importable helper: a test module cannot import from
    `conftest` without putting the tests package on the type checker's path too.

    Do not call it from more than one thread of the same test — two concurrent probes
    see each other's momentary hold and both answer `True`.
    """

    def held(vault: Path) -> bool:
        fd = os.open(lock_file(vault), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    return held


@pytest.fixture
def brief_lock_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the vault lock's shipped wait, for a test that means to be refused.

    `vault_lock` takes a `wait_s`, but no CLI exposes one — that is the point of the
    single policy — so a test driving a CLI can only move the default. Without this,
    each test that holds the vault and asserts the refusal sits out the real wait, and
    together they turn a one-second suite into a thirty-second one. `vault_lock`
    resolves the default at call time, which is what makes it substitutable at all.

    Requested by name, never autouse: the test that pins the shipped value
    (`test_the_shipped_wait_is_long_enough_to_cover_a_note_write`) would be hollowed
    out by a global override.
    """
    monkeypatch.setattr(kboat.lock, "DEFAULT_WAIT_S", 0.05)
