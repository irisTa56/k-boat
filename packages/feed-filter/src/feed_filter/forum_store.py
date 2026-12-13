"""Forum-adapter state store — post-grain dedupe and watch/poll throttle.

This module owns all SQL queries against the ``forum_watch`` and
``forum_post_seen`` tables that are created by the v2 migration in
``seen.py``.  It is the post-grain dedupe authority for forum
sources and the scheduling oracle for the sparse-poll watch set.

Design constraints honoured here:
- No existing ``seen`` table or non-forum paths are touched.
- ``admit_topic`` is the only idempotent write in the
  ``forum-new`` path; ``forum_post_seen`` and ``completed_polls`` are written
  only by ``record_post`` / ``finalize_poll`` (the record path).
- ``last_like_count`` enables a short-circuit that skips a JSON
  fetch when the topic-level count is unchanged since the last poll.
- ``due_topics`` / ``finalize_poll`` implement the offset schedule;
  retirement is offset-only (``completed_polls >= len(offsets)``).
- Time is injected at the seams that drive scheduling —
  ``first_seen_at`` into ``admit_topic`` and ``now`` into ``due_topics`` — so
  the poll schedule is unit-tested without real time. ``record_post`` instead
  stamps ``seen_at`` from the system clock (mirroring ``seen.record``); that
  timestamp is audit-only and feeds no scheduling decision, so it needs no seam.

The caller must supply a ``sqlite3.Connection`` opened via ``seen.open_db``
(the forum tables are in the same file).  All public functions commit on
success and use parameterized SQL (no f-string value interpolation).
"""

import sqlite3
import time
from typing import TypedDict

# ---------------------------------------------------------------------------
# Admission
# ---------------------------------------------------------------------------


def admit_topic(
    conn: sqlite3.Connection,
    site_id: str,
    topic_id: int,
    first_seen_at: int,
    *,
    poll_eligible: bool = False,
) -> None:
    """Idempotently admit a topic into the watch set.

    INSERT-OR-IGNORE so a second call for the same ``(site_id, topic_id)``
    is a silent no-op — it never resets ``first_seen_at`` or
    ``completed_polls``.

    ``poll_eligible`` marks the topic for Rule-B JSON polling: pass
    ``True`` for a topic surfaced by a top feed, ``False`` for a ``latest.rss``-
    only topic (admitted for Rule-A judged-once tracking but not JSON-polled).
    The default is ``False`` — a topic must be explicitly opted into polling, so
    a forgotten flag under-polls rather than re-introducing the rate-limit sweep.
    Upgrading is one-directional: a ``True`` admission flips an existing
    latest-only row's flag to 1 (INSERT-OR-IGNORE alone cannot, since the row
    already exists), but a ``False`` admission never downgrades a top topic that
    reappears only in ``latest.rss``.
    """
    conn.execute(
        """
        INSERT OR IGNORE INTO forum_watch
            (site_id, topic_id, first_seen_at, op_interest_kept,
             completed_polls, last_like_count, retired, poll_eligible)
        VALUES (?, ?, ?, NULL, 0, NULL, 0, ?)
        """,
        (site_id, topic_id, first_seen_at, 1 if poll_eligible else 0),
    )
    if poll_eligible:
        # Promote a latest-only row (poll_eligible=0) once the topic appears in a
        # top feed. Guarded by the WHERE so it is a no-op when already 1, and
        # never runs for a False admission, keeping the upgrade one-directional.
        conn.execute(
            "UPDATE forum_watch SET poll_eligible = 1 "
            "WHERE site_id = ? AND topic_id = ? AND poll_eligible = 0",
            (site_id, topic_id),
        )
    conn.commit()


def set_op_verdict(
    conn: sqlite3.Connection,
    site_id: str,
    topic_id: int,
    kept: int,
) -> None:
    """Record the Rule-A OP verdict for a topic.

    ``kept`` should be ``1`` (reminded) or ``0`` (dropped).
    """
    conn.execute(
        """
        UPDATE forum_watch
        SET op_interest_kept = ?
        WHERE site_id = ? AND topic_id = ?
        """,
        (kept, site_id, topic_id),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Post dedupe
# ---------------------------------------------------------------------------


def is_post_seen(conn: sqlite3.Connection, site_id: str, post_id: int) -> bool:
    """True iff ``post_id`` has been dispositioned for ``site_id``."""
    row = conn.execute(
        "SELECT 1 FROM forum_post_seen WHERE site_id = ? AND post_id = ?",
        (site_id, post_id),
    ).fetchone()
    return row is not None


def record_post(
    conn: sqlite3.Connection,
    site_id: str,
    topic_id: int,
    post_id: int,
    kept: int,
) -> None:
    """Upsert a dispositioned post into ``forum_post_seen``.

    Re-recording the same post updates ``kept`` and ``seen_at``; it does not
    insert a duplicate row.  ``kept`` should be ``1`` (reminded) or ``0``
    (dropped).
    """
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO forum_post_seen (site_id, post_id, topic_id, kept, seen_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(site_id, post_id) DO UPDATE SET
            topic_id = excluded.topic_id,
            kept     = excluded.kept,
            seen_at  = excluded.seen_at
        """,
        (site_id, post_id, topic_id, kept, now),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Scheduling
# ---------------------------------------------------------------------------


class WatchRow(TypedDict):
    """A single row returned by ``due_topics``.

    Contains the fields the Rule-B pipeline needs to assemble candidates and
    to resolve the effective like threshold.
    """

    topic_id: int
    first_seen_at: int
    completed_polls: int
    op_interest_kept: int | None
    last_like_count: int | None


def due_topics(
    conn: sqlite3.Connection,
    site_id: str,
    offsets: tuple[int, ...] | list[int],
    now: int,
) -> list[WatchRow]:
    """Return topics whose next poll offset has elapsed, ordered by
    ``first_seen_at`` then ``topic_id`` (deterministic and stable).

    A topic is due when it is poll-eligible (surfaced by a top feed)
    AND not retired AND
    ``now - first_seen_at >= offsets[completed_polls] * 86400``.
    A ``latest.rss``-only topic (``poll_eligible = 0``) is never due — it is
    judged once under Rule A but never JSON-polled for Rule B.

    "Due if elapsed, not a wall-clock appointment": a missed/offline run is
    caught up at the next run, and several elapsed offsets during downtime
    collapse into a single poll (only the current ``completed_polls`` index is
    checked — the topic becomes due once and stays due until
    ``finalize_poll`` advances the counter).

    Returns an empty list when ``offsets`` is empty.
    """
    if not offsets:
        return []

    rows: list[WatchRow] = []
    all_rows = conn.execute(
        """
        SELECT topic_id, first_seen_at, completed_polls,
               op_interest_kept, last_like_count
        FROM forum_watch
        WHERE site_id = ? AND retired = 0 AND poll_eligible = 1
        ORDER BY first_seen_at ASC, topic_id ASC
        """,
        (site_id,),
    ).fetchall()

    for topic_id, first_seen_at, completed_polls, op_interest_kept, last_like_count in all_rows:
        # Guard the offsets[] index below. In normal operation a non-retired row
        # always has completed_polls < len(offsets): the same finalize_poll that
        # reaches the bound also sets retired=1, excluded by the SQL filter
        # above. This arm fires only if poll_offsets_days is later *shortened* in
        # config — without it, offsets[completed_polls] would raise IndexError.
        if completed_polls >= len(offsets):
            continue
        threshold_seconds = offsets[completed_polls] * 86400
        if now - first_seen_at >= threshold_seconds:
            rows.append(
                WatchRow(
                    topic_id=topic_id,
                    first_seen_at=first_seen_at,
                    completed_polls=completed_polls,
                    op_interest_kept=op_interest_kept,
                    last_like_count=last_like_count,
                )
            )
    return rows


def finalize_poll(
    conn: sqlite3.Connection,
    site_id: str,
    topic_id: int,
    like_count: int,
    offsets: tuple[int, ...] | list[int],
) -> None:
    """Advance the poll counter for a topic after all its posts are dispositioned.

    Increments ``completed_polls``, stores the current ``like_count`` (for the
    short-circuit), and sets ``retired = 1`` when
    ``completed_polls >= len(offsets)`` (offset-only retirement).

    Takes no ``now``: the poll schedule is anchored to ``first_seen_at``, so
    advancing the counter needs no current time, and the table has no
    last-polled timestamp to stamp (retirement is offset-only).

    Must be the **last** call for a topic in a run, after every candidate post
    has been dispositioned.
    """
    # Fetch current completed_polls to compute the new value.
    row = conn.execute(
        "SELECT completed_polls FROM forum_watch WHERE site_id = ? AND topic_id = ?",
        (site_id, topic_id),
    ).fetchone()
    if row is None:
        return  # Topic not in watch set; nothing to advance.

    new_polls = row[0] + 1
    retired = 1 if new_polls >= len(offsets) else 0

    conn.execute(
        """
        UPDATE forum_watch
        SET completed_polls = ?,
            last_like_count = ?,
            retired         = ?
        WHERE site_id = ? AND topic_id = ?
        """,
        (new_polls, like_count, retired, site_id, topic_id),
    )
    conn.commit()


def last_like_count(
    conn: sqlite3.Connection,
    site_id: str,
    topic_id: int,
) -> int | None:
    """Return the stored topic-level like count, or ``None`` if unset.

    Standalone accessor for the short-circuit value for callers that do not
    already hold a ``due_topics`` ``WatchRow`` (which exposes the same field
    inline — ``forum_pipeline.gather_forum`` reads it from there and does not
    call this). Returns ``None`` on the first poll (``last_like_count`` is
    ``NULL`` until ``finalize_poll`` runs at least once).
    """
    row = conn.execute(
        "SELECT last_like_count FROM forum_watch WHERE site_id = ? AND topic_id = ?",
        (site_id, topic_id),
    ).fetchone()
    if row is None:
        return None
    return row[0]  # may be None if last_like_count column is NULL


def op_interest_kept(
    conn: sqlite3.Connection,
    site_id: str,
    topic_id: int,
) -> int | None:
    """Return the stored Rule-A OP interest verdict, or ``None`` if unset.

    Returns ``1`` (kept), ``0`` (dropped), or ``None`` (not yet judged).
    Used by ``forum_pipeline.admit_from_feeds`` to determine which admitted
    topics still need a Rule-A candidate emitted.
    The forum tables are the SQL authority; ``forum_pipeline``
    must not query them directly.
    """
    row = conn.execute(
        "SELECT op_interest_kept FROM forum_watch WHERE site_id = ? AND topic_id = ?",
        (site_id, topic_id),
    ).fetchone()
    if row is None:
        return None
    return row[0]  # may be None if op_interest_kept column is NULL


# ---------------------------------------------------------------------------
# Read-back for a replay
# ---------------------------------------------------------------------------


def judged_topics(
    conn: sqlite3.Connection, site_ids: list[str], since: int, until: int
) -> list[tuple[str, int, int]]:
    """``(site_id, topic_id, op_interest_kept)`` for each Rule-A verdict in the window.

    No judging time is stored, so a topic is placed by ``first_seen_at``: a topic is
    judged in the run that admits it unless the global cap defers it.
    """
    marks = ",".join("?" * len(site_ids))
    return conn.execute(
        f"SELECT site_id, topic_id, op_interest_kept FROM forum_watch "
        f"WHERE op_interest_kept IS NOT NULL AND first_seen_at BETWEEN ? AND ? "
        f"AND site_id IN ({marks}) ORDER BY first_seen_at, site_id, topic_id",
        (since, until, *site_ids),
    ).fetchall()


def seen_posts(
    conn: sqlite3.Connection, site_ids: list[str], since: int, until: int
) -> list[tuple[str, int, int, int]]:
    """``(site_id, topic_id, post_id, kept)`` for each Rule-B verdict in the window."""
    marks = ",".join("?" * len(site_ids))
    return conn.execute(
        f"SELECT site_id, topic_id, post_id, kept FROM forum_post_seen "
        f"WHERE seen_at BETWEEN ? AND ? AND site_id IN ({marks}) "
        f"ORDER BY seen_at, site_id, post_id",
        (since, until, *site_ids),
    ).fetchall()
