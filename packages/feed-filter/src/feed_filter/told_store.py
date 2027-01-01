"""What a scheduled run has told a human of and not yet seen to clear.

This module owns all SQL against the ``told`` table created by the v8 migration in
``seen.py``; what goes into it, and when it leaves, is ``scheduled``'s to decide.

Like ``site_health`` it is telemetry, outside the never-lost authority: losing it
costs one notification told twice.
"""

import sqlite3

from feed_filter.scheduled import Told


def load(conn: sqlite3.Connection) -> Told:
    """Everything told and not cleared, the longest told first."""
    return {subject: kind for subject, kind, _ in entries(conn)}


def entries(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
    """``(subject, kind, told_at)`` of each, the longest told first."""
    return conn.execute(
        "SELECT subject, kind, told_at FROM told ORDER BY told_at, rowid"
    ).fetchall()


def save(conn: sqlite3.Connection, told: Told, now: int) -> None:
    """Make ``told`` all there is, as told at ``now`` where it was not there before."""
    with conn:
        gone = [(subject,) for subject in load(conn) if subject not in told]
        conn.executemany("DELETE FROM told WHERE subject = ?", gone)
        conn.executemany(
            "INSERT INTO told (subject, kind, told_at) VALUES (?, ?, ?)"
            " ON CONFLICT(subject) DO UPDATE SET kind = excluded.kind",
            [(subject, kind, now) for subject, kind in told.items()],
        )
