"""What a scheduled run has told a human of and not yet seen to clear.

This module owns all SQL against the ``told`` table created by the v8 migration in
``seen.py``; what goes into it, and when it leaves, is ``scheduled``'s to decide.

Like ``site_health`` it is telemetry, outside the never-lost authority: losing it
costs a notification told again before its day is up.
"""

import sqlite3

from feed_filter.scheduled import Telling, Told


def load(conn: sqlite3.Connection) -> Told:
    """Everything told and not cleared, the longest untold first."""
    rows = conn.execute("SELECT subject, kind, last_told_at FROM told ORDER BY last_told_at, rowid")
    return {subject: Telling(kind, at) for subject, kind, at in rows}


def save(conn: sqlite3.Connection, told: Told) -> None:
    """Make ``told`` all there is."""
    with conn:
        conn.execute("DELETE FROM told")
        conn.executemany(
            "INSERT INTO told (subject, kind, last_told_at) VALUES (?, ?, ?)",
            [(subject, t.kind, t.at) for subject, t in told.items()],
        )
