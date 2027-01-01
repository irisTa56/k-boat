"""What a scheduled run has told a human of and not yet seen to clear.

This module owns all SQL against the ``told`` table created by the v8 migration in
``seen.py``; what goes into it, and when it leaves, is ``scheduled``'s to decide.

Like ``site_health`` it is telemetry, outside the never-lost authority: losing it
costs a notification told again before its day is up.
"""

import sqlite3

from feed_filter.scheduled import Told


def load(conn: sqlite3.Connection) -> Told:
    """Everything told and not cleared."""
    return dict(conn.execute("SELECT subject, last_told_at FROM told").fetchall())


def save(conn: sqlite3.Connection, told: Told) -> None:
    """Make ``told`` all there is."""
    with conn:
        conn.execute("DELETE FROM told")
        conn.executemany("INSERT INTO told (subject, last_told_at) VALUES (?, ?)", told.items())
