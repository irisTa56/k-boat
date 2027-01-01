"""Behavior tests for the site_health store — the durable failure counter.

Network-free; the counter lives in a real tmp_path SQLite DB via ``seen.open_db``
so the v4 ``site_health`` table exists (mirrors ``test_forum_store.py``).
"""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from feed_filter import seen, site_health


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = seen.open_db(tmp_path / "feed-filter.db")
    yield c
    c.close()


def _count(conn: sqlite3.Connection, site_id: str) -> int | None:
    row = conn.execute(
        "SELECT consecutive_failures FROM site_health WHERE site_id = ?", (site_id,)
    ).fetchone()
    return None if row is None else row[0]


def _fail(conn: sqlite3.Connection, site_id: str, now: int = 0) -> int:
    return site_health.record_failure(conn, site_id, now).count


def test_record_failure_starts_at_one(conn: sqlite3.Connection) -> None:
    assert _fail(conn, "s1") == 1
    assert _count(conn, "s1") == 1


def test_record_failure_accumulates(conn: sqlite3.Connection) -> None:
    assert _fail(conn, "s1") == 1
    assert _fail(conn, "s1") == 2
    assert _fail(conn, "s1") == 3
    assert _count(conn, "s1") == 3


def test_record_failure_is_per_site(conn: sqlite3.Connection) -> None:
    _fail(conn, "s1")
    _fail(conn, "s1")
    assert _fail(conn, "s2") == 1, "each site counts independently"
    assert _count(conn, "s1") == 2


def test_record_success_resets(conn: sqlite3.Connection) -> None:
    _fail(conn, "s1")
    _fail(conn, "s1")
    site_health.record_success(conn, "s1")
    assert _count(conn, "s1") == 0
    # A failure after a reset starts the streak over, not from the old value.
    assert _fail(conn, "s1") == 1


def test_record_success_on_absent_site_is_noop(conn: sqlite3.Connection) -> None:
    """Resetting a site that has never failed must not insert a zero row."""
    site_health.record_success(conn, "never-failed")
    assert _count(conn, "never-failed") is None, "an unfailed site stays absent, not a 0 row"


HOUR = 3600


def _persistent_after(conn: sqlite3.Connection, *hours: float) -> bool:
    """Whether the last of failures at these hours leaves the site persistent."""
    for h in hours:
        now = int(h * HOUR)
        streak = site_health.record_failure(conn, "s1", now)
    return site_health.is_persistent(streak, now)


def test_an_outage_is_persistent_by_its_length_however_often_it_is_met(
    conn: sqlite3.Connection,
) -> None:
    assert _persistent_after(conn, *range(8)) is False, "hourly runs, seven hours in"
    assert _persistent_after(conn, 8) is True


def test_two_failures_far_apart_are_not_persistent(conn: sqlite3.Connection) -> None:
    """A Mac that wakes offline twice has met every site failing twice, hours apart."""
    assert _persistent_after(conn, 0, 16) is False
    assert _persistent_after(conn, 17) is True


def test_a_success_restarts_the_length_of_the_outage(conn: sqlite3.Connection) -> None:
    _persistent_after(conn, 0, 1, 2)
    site_health.record_success(conn, "s1")
    assert _persistent_after(conn, 9, 10, 11) is False


def test_a_streak_from_before_its_start_was_kept_counts_from_its_next_failure(
    conn: sqlite3.Connection,
) -> None:
    conn.execute("INSERT INTO site_health (site_id, consecutive_failures) VALUES ('s1', 5)")
    assert _persistent_after(conn, 100, 107) is False
    assert _persistent_after(conn, 108) is True
