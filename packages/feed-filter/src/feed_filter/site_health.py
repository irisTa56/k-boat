"""Site-health store — the durable per-site consecutive-failure counter.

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

# Site-health escalation threshold. A site whose discovery feeds are
# all unreachable for this many consecutive stateless runs is flagged
# ``persistent`` so the run skill escalates instead of re-deriving "transient"
# every run. The signal is discovery-feed (admit) unreachability only — a single
# dead topic's JSON failure never counts. The default of 3 guards a real failure
# mode: a moved or dead feed stays unreachable for many consecutive runs, which a
# memoryless per-run "transient?" check would re-excuse as a one-run blip every
# time, so the outage would never surface for a human.
PERSISTENT_FAILURE_RUNS = 3


def record_failure(conn: sqlite3.Connection, site_id: str) -> int:
    """Increment ``site_id``'s consecutive-failure counter; return the new count.

    Upsert: a first failure inserts the row at 1, a repeat failure increments the
    existing count. Commits on success. ``RETURNING`` reads back the
    post-write count in the same statement (SQLite ≥ 3.35), so the caller gets the
    value it emits as ``consecutive_failures`` and feeds to ``is_persistent``
    without a second round-trip.
    """
    (count,) = conn.execute(
        """
        INSERT INTO site_health (site_id, consecutive_failures)
        VALUES (?, 1)
        ON CONFLICT(site_id) DO UPDATE SET
            consecutive_failures = consecutive_failures + 1
        RETURNING consecutive_failures
        """,
        (site_id,),
    ).fetchone()
    conn.commit()
    return int(count)


def record_success(conn: sqlite3.Connection, site_id: str) -> None:
    """Reset ``site_id``'s consecutive-failure counter to 0; commit on success.

    A reachable run clears the streak. No-op-safe when the site has
    no row yet (it has never failed): the ``UPDATE`` matches nothing and there is
    nothing to reset, so no row is inserted — an unfailed site stays absent rather
    than accumulating a zero row.
    """
    conn.execute(
        "UPDATE site_health SET consecutive_failures = 0 WHERE site_id = ?",
        (site_id,),
    )
    conn.commit()


def is_persistent(count: int, threshold: int) -> bool:
    """True iff ``count`` consecutive failures has reached ``threshold``.

    Pure helper so the persistence decision is made once in Python and the skill
    never re-derives the threshold. The boundary is inclusive: a site
    is persistent at exactly ``threshold`` failures, not one past it.
    """
    return count >= threshold
