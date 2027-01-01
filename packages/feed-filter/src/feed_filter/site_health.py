"""Site-health store — the durable per-site streak of failures.

This module owns all SQL against the ``site_health`` table created by the v4
migration in ``seen.py``, mirroring how ``forum_store`` owns the
forum-table SQL and keeps ``seen.py`` the authority only for the ``seen`` table.

The counter is the sole cross-run signal that lets a stateless run distinguish a
persistent site failure from a one-run blip: each scheduled run absorbs a gather
error and reports it, but without this durable count it has no memory of prior
runs, so it re-judges a recurring failure as "transient" every time and never
escalates.

The table is **operational telemetry, not dedupe / never-lost state**:
it is carved out of the never-lost authority. A crash
after a write costs at most one extra increment on a failure that would recur
anyway — never a lost post. The store is source-kind-agnostic (keyed by
``site_id``), so both the forum path (``gather_forums``) and the article path
(``cmd_new_entries``) share it verbatim.

The caller must supply a ``sqlite3.Connection`` opened via ``seen.open_db`` (the
``site_health`` table is in the same file). Writes commit on success and use
parameterized SQL, no f-string value interpolation.
"""

import sqlite3
from dataclasses import dataclass

# When a streak of failures is flagged ``persistent``, so that it reaches a person
# instead of being re-derived as "transient" every run: once it has lasted this long and
# been met this many times. The length is what makes an outage worth a look, however
# often the runs come. The count is there for a Mac that wakes offline: two such runs on
# either side of a night have every site failing for hours with nothing wrong at any.
PERSISTENT_FAILURE_SECONDS = 8 * 3600
PERSISTENT_FAILURE_RUNS = 3


@dataclass(frozen=True)
class Streak:
    """A site's unbroken run of failures: how many, and when the first was (epoch s)."""

    count: int
    since: int


def record_failure(conn: sqlite3.Connection, site_id: str, now: int) -> Streak:
    """Add a failure at ``now`` to ``site_id``'s streak and return it; commits.

    Upsert: a first failure inserts the row at 1, a repeat failure increments the
    existing count and keeps the time the streak began. ``RETURNING`` reads back the
    post-write row in the same statement (SQLite ≥ 3.35).
    """
    count, since = conn.execute(
        """
        INSERT INTO site_health (site_id, consecutive_failures, failing_since)
        VALUES (?, 1, ?)
        ON CONFLICT(site_id) DO UPDATE SET
            consecutive_failures = consecutive_failures + 1,
            failing_since = COALESCE(failing_since, excluded.failing_since)
        RETURNING consecutive_failures, failing_since
        """,
        (site_id, now),
    ).fetchone()
    conn.commit()
    return Streak(count, since)


def record_success(conn: sqlite3.Connection, site_id: str) -> None:
    """Reset ``site_id``'s consecutive-failure counter to 0; commit on success.

    A reachable run clears the streak. No-op-safe when the site has
    no row yet (it has never failed): the ``UPDATE`` matches nothing and there is
    nothing to reset, so no row is inserted — an unfailed site stays absent rather
    than accumulating a zero row.
    """
    conn.execute(
        """
        UPDATE site_health SET consecutive_failures = 0, failing_since = NULL
        WHERE site_id = ?
        """,
        (site_id,),
    )
    conn.commit()


def is_persistent(streak: Streak, now: int) -> bool:
    """True iff ``streak``, whose latest failure is at ``now``, has reached both bounds."""
    return (
        streak.count >= PERSISTENT_FAILURE_RUNS and now - streak.since >= PERSISTENT_FAILURE_SECONDS
    )
