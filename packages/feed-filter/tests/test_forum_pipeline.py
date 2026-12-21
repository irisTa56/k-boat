"""Behavior tests for forum_pipeline.py — admission union and Rule-B candidate assembly.

Network-free via ``httpx.MockTransport`` (mirrors ``test_pipeline.py``); the
seen-store is a real tmp_path SQLite DB via ``seen.open_db`` so the v2 forum
tables exist (mirrors ``test_forum_store.py``).  ``now`` is injected.

The MockTransport handler routes by URL path to serve the right fixture:
- ``/latest.rss``       → ``discourse_latest.rss``
- ``/top.rss``          → ``discourse_top.rss`` (with rank order ≠ date order)
- ``/t/<id>.json``      → ``discourse_topic.json``
- Any other path        → 500 (used to assert no JSON fetch in Rule-A tests)

Coverage:
- Admission union + dedupe across latest / daily / weekly.
- Top-feed rank order preserved through ``sort=False`` (daily/weekly top-N).
- Rule-A candidates emitted from the feed with no JSON fetch.
- Rule-A dedupe: a topic whose ``op_interest_kept`` is already set emits nothing.
- Rule-B: due-topic candidate assembly with effective-threshold switch.
- ``last_like_count`` short-circuit: fires only after first poll.
- Per-site error absorption on feed failure and JSON failure.
- Per-topic isolation of an unclassified exception: the topic that raised is kept
  out of the finalize worklist, an interrupt still propagates.
- No writes to the DB during ``gather_forum``.
"""

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from feed_filter import fetch, forum_store, seen
from feed_filter.forum_pipeline import (
    FetchTally,
    RuleACandidate,
    RuleBCandidate,
    admit_from_feeds,
    gather_forum,
)
from feed_filter.sites import SiteConfig

Handler = Callable[[httpx.Request], httpx.Response]

# ---------------------------------------------------------------------------
# Fixtures helpers
# ---------------------------------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures"

_LATEST_RSS = (FIXTURES / "discourse_latest.rss").read_bytes()
_TOP_RSS = (FIXTURES / "discourse_top.rss").read_bytes()
_TOPIC_JSON = (FIXTURES / "discourse_topic.json").read_bytes()

# Topic ids from the fixture files (for assertion clarity).
# latest.rss: 101, 102, 103
# top.rss:    201 (rank 1, dated Jun 1), 202 (rank 2, dated Jun 12), 203 (rank 3, dated Jun 14)
# discourse_topic.json: topic id 1234, post ids 5001/5002/5003

FORUM_URL = "https://forum.example.com"
SITE_ID = "test-forum"
NOW = 1_000_000  # injected unix time


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = seen.open_db(tmp_path / "feed-filter.db")
    yield c
    c.close()


def _forum_site(
    *,
    daily_watch_count: int | None = None,
    weekly_watch_count: int | None = None,
    like_threshold: int | None = None,
    interest_like_threshold: int | None = None,
    poll_offsets_days: tuple[int, ...] | None = None,
) -> SiteConfig:
    return SiteConfig(
        id=SITE_ID,
        name="Test Forum",
        forum_url=FORUM_URL,
        daily_watch_count=daily_watch_count,
        weekly_watch_count=weekly_watch_count,
        like_threshold=like_threshold,
        interest_like_threshold=interest_like_threshold,
        poll_offsets_days=poll_offsets_days,
    )


def _client_from_handler(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _standard_handler(request: httpx.Request) -> httpx.Response:
    """Route by path; 500 for unknown paths (catches unexpected JSON fetches)."""
    path = request.url.path
    if path == "/latest.rss":
        return httpx.Response(
            200, content=_LATEST_RSS, headers={"content-type": "application/rss+xml"}
        )
    if path == "/top.rss":
        return httpx.Response(
            200, content=_TOP_RSS, headers={"content-type": "application/rss+xml"}
        )
    if path.startswith("/t/") and path.endswith(".json"):
        return httpx.Response(
            200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
        )
    return httpx.Response(500, text="unexpected")


def _no_json_handler(request: httpx.Request) -> httpx.Response:
    """Like _standard_handler but 500 on any /t/<id>.json request.

    Used to assert Rule-A paths never trigger a JSON fetch.
    """
    path = request.url.path
    if path == "/latest.rss":
        return httpx.Response(
            200, content=_LATEST_RSS, headers={"content-type": "application/rss+xml"}
        )
    if path == "/top.rss":
        return httpx.Response(
            200, content=_TOP_RSS, headers={"content-type": "application/rss+xml"}
        )
    # Any JSON fetch is forbidden in the Rule-A path.
    if path.startswith("/t/") and path.endswith(".json"):
        raise AssertionError(f"Rule-A path must not fetch JSON, but fetched {path}")
    return httpx.Response(500, text="unexpected")


# ---------------------------------------------------------------------------
# admit_from_feeds: admission union and dedupe
# ---------------------------------------------------------------------------


def test_admission_union_admits_all_three_feeds(conn: sqlite3.Connection) -> None:
    """Topics from latest, daily, and weekly feeds are all admitted."""
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    tally = FetchTally()
    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=tally)

    assert result.error is None
    # latest.rss: 101, 102, 103; top.rss (daily+weekly both use same fixture): 201, 202, 203
    admitted_ids = {c.topic_id for c in result.candidates}
    assert {101, 102, 103, 201, 202, 203} == admitted_ids
    # Three RSS fetches (latest + daily + weekly), all successful.
    assert tally.count == 3


def test_admission_union_dedupes_overlapping_topics(conn: sqlite3.Connection) -> None:
    """A topic id that appears in multiple feeds is admitted once.

    We pre-admit topic 101 (from latest.rss) into forum_watch, then admit the
    union and assert only one row exists for topic 101.
    """
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    # Pre-admit topic 101 so it appears in both latest and already exists.
    forum_store.admit_topic(conn, SITE_ID, 101, first_seen_at=NOW - 100)

    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    # Row count for topic 101 must be exactly 1 (INSERT-OR-IGNORE).
    count = conn.execute(
        "SELECT COUNT(*) FROM forum_watch WHERE site_id = ? AND topic_id = ?",
        (SITE_ID, 101),
    ).fetchone()[0]
    assert count == 1, "duplicate admission must not write a second row"
    assert result.error is None


def test_top_feed_rank_order_preserved(conn: sqlite3.Connection) -> None:
    """Top-N is the N most popular topics, not the N newest.

    discourse_top.rss ranks topics 201 > 202 > 203 by popularity, but the
    publication dates are Jun 1 < Jun 12 < Jun 14 (reverse order).  With
    sort=False the daily top-1 must be 201 (rank 1), not 203 (newest).
    """
    # Use daily_count=1 to force top-1 selection.
    site = _forum_site(daily_watch_count=1, weekly_watch_count=0)

    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    admitted_ids = {c.topic_id for c in result.candidates}
    # Latest: 101, 102, 103; daily top-1: 201 (not 203 which is newest).
    assert 201 in admitted_ids, "rank-1 topic must be admitted"
    assert 202 not in admitted_ids, "rank-2 topic must not be admitted under top-1"
    assert 203 not in admitted_ids, "newest topic must not be admitted when not top-1"


def test_rule_a_candidates_emitted_without_json_fetch(conn: sqlite3.Connection) -> None:
    """Rule-A candidates come from RSS entries only — no JSON fetch.

    The _no_json_handler raises AssertionError if any /t/<id>.json path is
    requested, so this test fails if the implementation fetches JSON.
    """
    site = _forum_site()
    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert len(result.candidates) > 0, "must emit at least one Rule-A candidate"
    # Each candidate carries data from the RSS feed.
    for cand in result.candidates:
        assert isinstance(cand, RuleACandidate)
        assert cand.title  # entries in the fixture have titles


def test_rule_a_skips_topic_with_op_interest_set(conn: sqlite3.Connection) -> None:
    """A topic whose op_interest_kept is already set emits no Rule-A candidate.

    Rule A is judged once: once the verdict is recorded (kept=1 or kept=0),
    the topic must not appear as a new Rule-A candidate.
    """
    site = _forum_site()
    # Pre-admit topic 101 and record a verdict.
    forum_store.admit_topic(conn, SITE_ID, 101, first_seen_at=NOW)
    forum_store.set_op_verdict(conn, SITE_ID, 101, kept=1)

    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert all(c.topic_id != 101 for c in result.candidates), (
        "topic with op_interest_kept set must not appear as a Rule-A candidate"
    )


def test_rule_a_skips_topic_with_op_dropped(conn: sqlite3.Connection) -> None:
    """A topic dropped by Rule A (kept=0) also emits no Rule-A candidate."""
    site = _forum_site()
    forum_store.admit_topic(conn, SITE_ID, 102, first_seen_at=NOW)
    forum_store.set_op_verdict(conn, SITE_ID, 102, kept=0)

    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert all(c.topic_id != 102 for c in result.candidates)


def test_rule_a_candidate_carries_op_text(conn: sqlite3.Connection) -> None:
    """Rule-A candidates include the RSS summary as op_text."""
    site = _forum_site(daily_watch_count=0, weekly_watch_count=0)
    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    # All three latest topics should have op_text from the fixture descriptions.
    for cand in result.candidates:
        assert cand.op_text is not None, "RSS description must propagate to op_text"
        assert "topic" in cand.op_text.lower() or "OP" in cand.op_text


# A Discourse latest feed whose item <description> is cooked HTML — the real
# shape Discourse serves, unlike the plain-text fixtures above.
_HTML_LATEST_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>Test Forum - Latest topics</title>
  <link>https://forum.example.com/latest</link>
  <item>
    <title>HTML-bodied topic</title>
    <link>https://forum.example.com/t/html-bodied-topic/777</link>
    <description><![CDATA[<p>First <strong>paragraph</strong> of the OP.</p><p>Second line &amp; more.</p>]]></description>
    <pubDate>Mon, 02 Jun 2026 10:00:00 GMT</pubDate>
  </item>
</channel></rss>"""


def _html_latest_handler(request: httpx.Request) -> httpx.Response:
    """Serve an HTML-bodied latest feed; reuse the plain top fixture for /top.rss."""
    path = request.url.path
    if path == "/latest.rss":
        return httpx.Response(
            200, content=_HTML_LATEST_RSS, headers={"content-type": "application/rss+xml"}
        )
    if path == "/top.rss":
        return httpx.Response(
            200, content=_TOP_RSS, headers={"content-type": "application/rss+xml"}
        )
    raise AssertionError(f"unexpected path {path}")


def test_rule_a_op_text_flattens_html_description(conn: sqlite3.Connection) -> None:
    """A Discourse RSS post body (cooked HTML) reaches op_text as plain prose.

    Discourse serves HTML in <description>; the shared parse_feed seam flattens
    it (html_to_text) so the Rule-A judge reads prose, not markup — the same
    benefit the feed path gets, exercised through the forum admission path.
    """
    site = _forum_site(daily_watch_count=0, weekly_watch_count=0)
    with _client_from_handler(_html_latest_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    cand = next(c for c in result.candidates if c.topic_id == 777)
    assert cand.op_text == "First paragraph of the OP. Second line & more."


def test_admit_error_absorption_continues_on_feed_failure(conn: sqlite3.Connection) -> None:
    """A FetchError on one feed is absorbed; the other feeds still produce candidates."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/latest.rss":
            return httpx.Response(500, text="boom")  # latest fails
        if path == "/top.rss":
            return httpx.Response(
                200, content=_TOP_RSS, headers={"content-type": "application/rss+xml"}
            )
        return httpx.Response(404, text="not found")

    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.error is not None, "a failed feed must produce an error message"
    # Top feeds succeeded → daily/weekly topics admitted.
    admitted_ids = {c.topic_id for c in result.candidates}
    assert {201, 202, 203} & admitted_ids, "surviving feed topics must still be admitted"
    # Latest failed → 101/102/103 may not be admitted.
    assert {101, 102, 103}.isdisjoint(admitted_ids), "failed-feed topics must not be admitted"
    # A partial failure is a reachable site: one feed succeeding must leave
    # all_feeds_failed False so the site_health counter resets.
    assert result.all_feeds_failed is False


def test_admit_all_feeds_fail_returns_error_no_candidates(conn: sqlite3.Connection) -> None:
    """If all three feeds fail, error is set and candidates is empty."""

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    site = _forum_site()
    tally = FetchTally()
    with _client_from_handler(handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=tally)

    assert result.error is not None
    assert result.candidates == []
    # All three RSS calls were attempted and counted even though each failed —
    # the tally counts calls made, not calls that succeeded.
    assert tally.count == 3
    # Every feed failed → the site was wholly unreachable this run; this is the
    # typed signal the CLI increments the site_health counter on.
    assert result.all_feeds_failed is True
    # An unreachable site is an outage, not a site that answered with nothing.
    assert result.zero_links is False


def test_admit_all_feeds_succeed_not_flagged_unreachable(conn: sqlite3.Connection) -> None:
    """When every feed fetches, all_feeds_failed is False (the reachable case)."""
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(_no_json_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.error is None, "all feeds succeeding must produce no error"
    assert result.all_feeds_failed is False


def _landing_page_handler(request: httpx.Request) -> httpx.Response:
    """Every discovery feed answers 200 with an HTML page that is not a feed —
    the old host of a moved forum serving a landing page."""
    if request.url.path.endswith(".rss"):
        return httpx.Response(
            200,
            text="<html><body><h1>We have moved</h1></body></html>",
            headers={"content-type": "text/html"},
        )
    raise AssertionError(f"unexpected path {request.url.path}")


def test_admit_feeds_answering_with_no_topics_set_zero_links(conn: sqlite3.Connection) -> None:
    """A host that answers every feed yet yields no topic is flagged, not clean.

    The fetches succeed, so the site is reachable and nothing errors — without
    ``zero_links`` this run would read exactly like a healthy one.
    """
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(_landing_page_handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.candidates == []
    assert result.error is None
    assert result.all_feeds_failed is False
    assert result.zero_links is True


_EMPTY_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Top topics</title><link>https://forum.example.com</link>
<description>Nothing this period</description></channel></rss>"""


def test_admit_empty_top_feeds_after_a_latest_failure_are_not_zero_links(
    conn: sqlite3.Connection,
) -> None:
    """A quiet forum's period-bounded top feeds can be empty; with latest.rss
    failing that run, nothing says the forum stopped serving topics."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/latest.rss":
            return httpx.Response(500, text="boom")
        return httpx.Response(
            200, content=_EMPTY_RSS, headers={"content-type": "application/rss+xml"}
        )

    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.candidates == []
    assert result.error is not None, "the latest.rss failure is reported"
    assert result.zero_links is False


def test_admit_latest_listing_no_topic_sets_zero_links(conn: sqlite3.Connection) -> None:
    """latest.rss answering with no topic is flagged whatever the top feeds held."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/latest.rss":
            return _landing_page_handler(request)
        return _no_json_handler(request)

    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.error is None
    assert result.zero_links is True


def test_admit_latest_listing_no_topic_once_is_fetched_again(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One latest.rss answer with no topic is fetched again, after a pause, before it
    is flagged, and the second request counts toward the run's Discourse requests."""
    latest_answers = iter([_landing_page_handler, _no_json_handler])
    events: list[object] = []
    monkeypatch.setattr(fetch, "_sleep", lambda seconds: events.append(("sleep", seconds)))

    def handler(request: httpx.Request) -> httpx.Response:
        events.append(request.url.path)
        if request.url.path == "/latest.rss":
            return next(latest_answers)(request)
        return _no_json_handler(request)

    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    tally = FetchTally()
    with _client_from_handler(handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=tally)

    assert result.zero_links is False
    assert result.candidates != []
    assert tally.count == 4
    assert events[:3] == ["/latest.rss", ("sleep", fetch.EMPTY_REFETCH_WAIT), "/latest.rss"]


def test_admit_latest_failing_on_its_second_fetch_is_an_error(conn: sqlite3.Connection) -> None:
    """A second latest.rss request that fails is latest.rss failing this run: it is
    reported in ``error``, not as zero_links, and the top feeds keep the site reached."""
    latest_answers = iter([_landing_page_handler, lambda _: httpx.Response(500, text="boom")])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/latest.rss":
            return next(latest_answers)(request)
        return _no_json_handler(request)

    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(handler) as client:
        result = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.error is not None
    assert result.zero_links is False
    assert result.all_feeds_failed is False


def test_admit_quiet_run_is_not_zero_links(conn: sqlite3.Connection) -> None:
    """A run with nothing new to judge still lists the forum's topics, so it is not
    flagged: every topic was admitted and judged on an earlier run."""
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(_no_json_handler) as client:
        first = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())
    for c in first.candidates:
        forum_store.set_op_verdict(conn, SITE_ID, c.topic_id, kept=0)

    with _client_from_handler(_no_json_handler) as client:
        quiet = admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    assert first.zero_links is False
    assert quiet.candidates == [], "every topic was already judged"
    assert quiet.zero_links is False


def test_admit_marks_only_top_feed_topics_poll_eligible(conn: sqlite3.Connection) -> None:
    """Only top-feed topics are poll-eligible; latest-only topics are not.

    latest.rss carries 101/102/103; top.rss carries 201/202/203. The Rule-B poll
    set must be the top topics alone, so the per-run JSON sweep is bounded to the
    top-N rather than every latest topic (the prior behavior tripped 429).
    """
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(_no_json_handler) as client:
        admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    eligible = {
        topic_id
        for (topic_id,) in conn.execute(
            "SELECT topic_id FROM forum_watch WHERE site_id = ? AND poll_eligible = 1",
            (SITE_ID,),
        ).fetchall()
    }
    assert eligible == {201, 202, 203}, "only top-feed topics are poll-eligible"
    # The latest-only topics are still admitted (for Rule-A tracking), just not polled.
    all_admitted = {
        topic_id
        for (topic_id,) in conn.execute(
            "SELECT topic_id FROM forum_watch WHERE site_id = ?", (SITE_ID,)
        ).fetchall()
    }
    assert {101, 102, 103} <= all_admitted, "latest-only topics are admitted, not polled"


def test_gather_skips_latest_only_topics(conn: sqlite3.Connection) -> None:
    """gather_forum JSON-polls only poll-eligible (top-feed) topics.

    After admission, a handler records which /t/<id>.json paths are fetched: the
    latest-only topics (101/102/103) must never be fetched, only the top topics.
    """
    site = _forum_site(daily_watch_count=3, weekly_watch_count=3)
    with _client_from_handler(_no_json_handler) as client:
        admit_from_feeds(conn, site, client=client, now=NOW, tally=FetchTally())

    fetched_ids: list[int] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/t/") and path.endswith(".json"):
            fetched_ids.append(int(path[len("/t/") : -len(".json")]))
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    with _client_from_handler(recording_handler) as client:
        gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert {101, 102, 103}.isdisjoint(fetched_ids), "latest-only topics must not be JSON-polled"
    assert set(fetched_ids) == {201, 202, 203}, "only top-feed topics are JSON-polled"


# ---------------------------------------------------------------------------
# gather_forum: Rule-B candidate assembly
# ---------------------------------------------------------------------------


def _admit_and_make_due(conn: sqlite3.Connection, topic_id: int) -> None:
    """Helper: admit a poll-eligible topic at first_seen_at=0 so offset=0 fires.

    Rule-B gather tests need the topic JSON-polled, so the topic is admitted
    ``poll_eligible=True`` (the top-feed case); a latest-only topic would never
    be due.
    """
    forum_store.admit_topic(conn, SITE_ID, topic_id, first_seen_at=0, poll_eligible=True)


def test_gather_forum_emits_rule_b_candidates(conn: sqlite3.Connection) -> None:
    """due topics with qualifying posts produce RuleBCandidates."""
    # The fixture has topic 1234 with post 5001 (10 likes) and 5003 (5 likes).
    # Default like_threshold=6, so post 5001 qualifies; post 5003 does not.
    # We override like_threshold=5 so both 5001 and 5003 qualify (5003 has 5 likes).
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/t/") and path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    # Admit a topic that maps to the fixture's topic id 1234 via its JSON.
    # For gather_forum, topic_id comes from forum_watch; we admit any id and
    # the JSON path uses it to form /t/<id>.json.  The fixture returns id=1234
    # in the JSON body, but parse_topic returns the parsed topic/posts regardless.
    _admit_and_make_due(conn, 1234)

    tally = FetchTally()
    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=tally)

    assert result.error is None
    # One due topic → one topic-JSON fetch counted.
    assert tally.count == 1
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert isinstance(cand, RuleBCandidate)
    assert cand.topic_id == 1234
    # Posts with like_count >= 5 (threshold) and not seen: 5001 (10) and 5003 (5).
    trigger_ids = {p.post_id for p in cand.trigger_posts}
    assert 5001 in trigger_ids
    assert 5003 in trigger_ids
    assert 5002 not in trigger_ids  # 0 likes


def test_gather_forum_candidate_url_carries_slug(conn: sqlite3.Connection) -> None:
    """Rule-B topic_url uses the parsed slug, matching the Rule-A ``/t/<slug>/<id>`` form.

    The same topic must yield the same note URL whichever rule surfaces it,
    so gather_forum builds ``/t/<slug>/<id>`` from the JSON slug rather than the
    slugless ``/t/<id>``.  The fixture topic has slug
    ``my-forum-topic`` and id 1234.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.candidates[0].topic_url == "https://forum.example.com/t/my-forum-topic/1234"


def test_gather_forum_candidate_url_falls_back_to_slugless(conn: sqlite3.Connection) -> None:
    """A payload with no slug yields the slugless ``/t/<id>`` note URL.

    Discourse always slugs topics, but a lite/malformed JSON degrades ``slug``
    to ``""`` (``_as_str`` default); the URL builder must fall back to the
    slugless form rather than emitting ``/t//<id>``.
    """
    slugless_json = (
        b'{"id": 1234, "title": "No Slug Topic", "like_count": 9, '
        b'"post_stream": {"posts": [{"id": 5001, "post_number": 1, '
        b'"cooked": "<p>Body.</p>", "actions_summary": [{"id": 2, "count": 8}]}]}}'
    )
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=slugless_json, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.candidates[0].topic_url == "https://forum.example.com/t/1234"


def test_gather_forum_effective_threshold_switches_on_interest(conn: sqlite3.Connection) -> None:
    """interest_like_threshold applies when op_interest_kept=1.

    Default like_threshold=6, interest_like_threshold=3.
    Post 5003 has 5 likes: qualifies under interest threshold (3) but NOT default (6).
    When op_interest_kept=1 the post must appear in the candidate; when 0 it must not.
    """
    site = _forum_site(
        poll_offsets_days=(0,),
        like_threshold=6,
        interest_like_threshold=3,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    # --- Case A: op_interest_kept=1 → interest threshold → post 5003 qualifies ---
    _admit_and_make_due(conn, 1234)
    forum_store.set_op_verdict(conn, SITE_ID, 1234, kept=1)

    with _client_from_handler(handler) as client:
        result_a = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert len(result_a.candidates) == 1
    trigger_ids_a = {p.post_id for p in result_a.candidates[0].trigger_posts}
    assert 5003 in trigger_ids_a, "post with 5 likes must qualify at interest threshold 3"
    assert result_a.candidates[0].effective_threshold == 3


def test_gather_forum_effective_threshold_default_when_interest_not_kept(
    conn: sqlite3.Connection,
) -> None:
    """Default like_threshold applies when op_interest_kept=0 or NULL."""
    site = _forum_site(
        poll_offsets_days=(0,),
        like_threshold=6,
        interest_like_threshold=3,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)
    # op_interest_kept not set (NULL) → default threshold applies.

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert len(result.candidates) == 1
    trigger_ids = {p.post_id for p in result.candidates[0].trigger_posts}
    assert 5003 not in trigger_ids, "post with 5 likes must NOT qualify at default threshold 6"
    assert 5001 in trigger_ids, "post with 10 likes must qualify at default threshold 6"
    assert result.candidates[0].effective_threshold == 6


def test_gather_forum_seen_posts_excluded(conn: sqlite3.Connection) -> None:
    """Already-seen posts are excluded from trigger_posts."""
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)
    # Mark post 5001 (10 likes) as already seen.
    forum_store.record_post(conn, SITE_ID, topic_id=1234, post_id=5001, kept=1)

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    # Post 5001 already seen → only 5003 (5 likes ≥ threshold 5) qualifies.
    trigger_ids = {p.post_id for p in result.candidates[0].trigger_posts}
    assert 5001 not in trigger_ids
    assert 5003 in trigger_ids


def test_gather_forum_last_like_count_short_circuit(conn: sqlite3.Connection) -> None:
    """Short-circuit emits no candidate when like_count is unchanged after first poll.

    First poll (completed_polls=0, last_like_count=None): always evaluates → candidate emitted.
    Second poll (completed_polls=1): if topic.like_count == last_like_count → no candidate.
    """
    site = _forum_site(poll_offsets_days=(0, 1, 7), like_threshold=5)
    # discourse_topic.json has like_count=15 at the topic level.
    topic_json_like_count = 15

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)

    # --- Poll 1 (completed_polls=0, last_like_count=None): must evaluate ---
    with _client_from_handler(handler) as client:
        result1 = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert len(result1.candidates) == 1, "first poll must always produce a candidate"

    # Finalize poll 1: store last_like_count=15, advance completed_polls to 1.
    forum_store.finalize_poll(
        conn, SITE_ID, 1234, like_count=topic_json_like_count, offsets=(0, 1, 7)
    )

    # --- Poll 2 (completed_polls=1, last_like_count=15, topic.like_count=15): short-circuit ---
    # offset[1]=1 day → due when now - 0 >= 86400; use now >= 86400
    due_now = 86400 + 1
    with _client_from_handler(handler) as client:
        result2 = gather_forum(conn, site, client=client, now=due_now, tally=FetchTally())

    assert result2.candidates == [], "second poll with unchanged like_count must be short-circuited"


def test_gather_forum_short_circuit_does_not_fire_on_first_poll(conn: sqlite3.Connection) -> None:
    """First poll never short-circuits even when last_like_count appears set."""
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)
    # Artificially force last_like_count=15 by directly updating the DB
    # (finalize_poll also increments completed_polls, which we don't want here).
    conn.execute(
        "UPDATE forum_watch SET last_like_count = 15 WHERE site_id = ? AND topic_id = ?",
        (SITE_ID, 1234),
    )
    conn.commit()
    # completed_polls is still 0 (not finalized), so the short-circuit must not fire.

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert len(result.candidates) == 1, (
        "first poll must never be short-circuited (completed_polls=0)"
    )


def test_gather_forum_json_error_absorbed(conn: sqlite3.Connection) -> None:
    """A *transient* FetchError is absorbed into error and does NOT advance the poll.

    A 503 is retryable: the topic must re-poll next run, so it is excluded from the
    finalize worklist (no PolledTopic) — never-lost.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    _admit_and_make_due(conn, 1234)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.error is not None
    assert result.candidates == []
    assert result.polled_topics == [], "a transient error must not advance the poll"
    assert result.unexpected is False, "a 503 is classified; flagging it would escalate a throttle"


def test_gather_forum_topic_json_that_is_not_a_topic_does_not_advance_the_poll(
    conn: sqlite3.Connection,
) -> None:
    """A 200 whose body is no topic (an HTML page) is withheld like a transient error.

    Read as a topic it would have no posts and no likes, so the poll would advance
    past an offset at which nothing was judged.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    _admit_and_make_due(conn, 1234)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>Just a moment...</body></html>")

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.polled_topics == []
    assert result.candidates == []
    assert result.error is not None and "1234" in result.error


def test_gather_forum_permanent_404_advances_poll_for_retirement(
    conn: sqlite3.Connection,
) -> None:
    """A *permanent* 404 (deleted topic) advances the poll so it retires.

    Unlike a transient error, a deleted topic will never fetch again — leaving it
    unadvanced re-fetches it every run forever. It is emitted as a PolledTopic
    (carrying its stored like_count, or 0 if never polled) so offset-only
    retirement drains it; it produces no candidate.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    _admit_and_make_due(conn, 1234)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.candidates == []
    assert result.error is not None, "a retirement notice is still surfaced"
    assert [pt.topic_id for pt in result.polled_topics] == [1234]
    assert result.polled_topics[0].like_count == 0, "no stored count → 0"
    assert result.unexpected is False, "a retirement is classified, not an unclassified failure"


def test_gather_forum_permanent_and_transient_in_one_run_dont_interfere(
    conn: sqlite3.Connection,
) -> None:
    """In one gather, a permanent-404 topic advances but a transient one does not.

    Locks the branch split: only the deleted topic is finalized (retires), while
    the transiently-failing topic is withheld so it re-polls next run.
    Both failures are surfaced in ``error``. The transient arm uses
    a transport error (``FetchError.status is None``) — it both covers the
    ``None``-status branch and avoids the real retry back-off a 5xx would incur.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    # Two due topics; due_topics orders by first_seen_at ASC, topic_id ASC.
    _admit_and_make_due(conn, 1111)  # permanent 404 (deleted)
    _admit_and_make_due(conn, 2222)  # transient transport failure (status=None)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/t/1111.json":
            return httpx.Response(404, text="not found")
        if request.url.path == "/t/2222.json":
            raise httpx.ConnectError("connection refused")
        return httpx.Response(404, text="not found")

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert [pt.topic_id for pt in result.polled_topics] == [1111], (
        "only the permanently-deleted topic advances toward retirement"
    )
    assert result.candidates == []
    assert result.error is not None
    assert "1111" in result.error and "2222" in result.error, "both failures surfaced"


def test_gather_forum_permanent_410_advances_poll_for_retirement(
    conn: sqlite3.Connection,
) -> None:
    """A 410 Gone is treated as permanent, like 404."""
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    _admit_and_make_due(conn, 1234)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(410, text="gone")

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert [pt.topic_id for pt in result.polled_topics] == [1234]


def test_gather_forum_permanent_404_carries_stored_like_count(
    conn: sqlite3.Connection,
) -> None:
    """A permanent 404 on an already-polled topic carries its stored like_count forward."""
    site = _forum_site(poll_offsets_days=(0, 1), like_threshold=5)

    _admit_and_make_due(conn, 1234)
    # Simulate a prior successful poll: completed_polls=1, last_like_count=15.
    conn.execute(
        "UPDATE forum_watch SET completed_polls = 1, last_like_count = 15 "
        "WHERE site_id = ? AND topic_id = ?",
        (SITE_ID, 1234),
    )
    conn.commit()

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert [pt.topic_id for pt in result.polled_topics] == [1234]
    assert result.polled_topics[0].like_count == 15, "stored count is carried, not reset"


def test_dead_topic_retires_after_offsets_consumed(conn: sqlite3.Connection) -> None:
    """End-to-end: a perpetually-404 topic retires once its offsets are consumed.

    Drives gather_forum + finalize_poll across the offset schedule the way the CLI
    does, and asserts the dead topic is no longer due (retired) rather than being
    re-polled forever.
    """
    offsets = (0, 1)
    site = _forum_site(poll_offsets_days=offsets, like_threshold=5)
    forum_store.admit_topic(conn, SITE_ID, 1234, first_seen_at=0, poll_eligible=True)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    # Poll at each offset; the CLI finalizes every PolledTopic the gather surfaces.
    for offset in offsets:
        now = offset * 86400
        assert forum_store.due_topics(conn, SITE_ID, offsets, now), "topic should be due"
        with _client_from_handler(handler) as client:
            result = gather_forum(conn, site, client=client, now=now, tally=FetchTally())
        for pt in result.polled_topics:
            forum_store.finalize_poll(conn, SITE_ID, pt.topic_id, pt.like_count, offsets)

    # After both offsets are consumed the dead topic is retired: never due again.
    far_future = 999 * 86400
    assert forum_store.due_topics(conn, SITE_ID, offsets, far_future) == [], (
        "a perpetually-404 topic must retire, not re-poll forever"
    )
    retired = conn.execute(
        "SELECT retired FROM forum_watch WHERE site_id = ? AND topic_id = ?",
        (SITE_ID, 1234),
    ).fetchone()[0]
    assert retired == 1


def test_gather_forum_continues_after_one_topic_json_failure(conn: sqlite3.Connection) -> None:
    """A JSON failure for one topic does not abort remaining topics."""
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    # Admit two topics; their order in due_topics is first_seen_at ASC, topic_id ASC.
    _admit_and_make_due(conn, 1111)
    _admit_and_make_due(conn, 1234)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/t/1111.json":
            return httpx.Response(503, text="down")  # 1111 fails
        if path == "/t/1234.json":
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    tally = FetchTally()
    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=tally)

    assert result.error is not None, "error must mention the failed topic"
    # Topic 1234 succeeded and has qualifying posts.
    assert any(c.topic_id == 1234 for c in result.candidates), (
        "surviving topic must still produce a candidate"
    )
    assert all(c.topic_id != 1111 for c in result.candidates), (
        "failed topic must not produce a candidate"
    )
    # Both due topics were fetched (the failed 1111 and the succeeding 1234), so
    # both calls are counted even though one raised.
    assert tally.count == 2


# A second topic's JSON, so a fault can be injected for one topic and not the
# other: post 9001 is unique to topic 1111, unlike the shared fixture's 5001.
_TOPIC_1111_JSON = (
    b'{"id": 1111, "slug": "other-topic", "title": "Other Topic", "like_count": 9, '
    b'"post_stream": {"posts": [{"id": 9001, "post_number": 1, '
    b'"cooked": "<p>Body.</p>", "actions_summary": [{"id": 2, "count": 8}]}]}}'
)


def _two_topic_handler(request: httpx.Request) -> httpx.Response:
    """Serve topic 1111 from its own payload and topic 1234 from the fixture."""
    path = request.url.path
    if path == "/t/1111.json":
        return httpx.Response(
            200, content=_TOPIC_1111_JSON, headers={"content-type": "application/json"}
        )
    if path == "/t/1234.json":
        return httpx.Response(
            200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
        )
    return httpx.Response(404, text="not found")


def test_gather_forum_unexpected_exception_is_isolated_to_its_topic(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unclassified exception costs its own topic and keeps it out of the worklist.

    The fault is injected in the per-post seen check, which runs *after* the
    topic's ``PolledTopic`` was appended — the case the never-lost invariant turns
    on. A topic whose gather did not complete must not be finalized, or its poll
    advances past posts nobody dispositioned; it re-polls next run instead. The
    other due topic still emits its candidate and its poll record.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)
    _admit_and_make_due(conn, 1111)
    _admit_and_make_due(conn, 1234)

    real_is_post_seen = forum_store.is_post_seen

    def flaky_is_post_seen(c: sqlite3.Connection, site_id: str, post_id: int) -> bool:
        if post_id == 9001:  # topic 1111's only post
            raise RuntimeError("seen lookup blew up")
        return real_is_post_seen(c, site_id, post_id)

    monkeypatch.setattr(forum_store, "is_post_seen", flaky_is_post_seen)

    tally = FetchTally()
    with _client_from_handler(_two_topic_handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=tally)

    assert [pt.topic_id for pt in result.polled_topics] == [1234], (
        "a topic whose gather raised must not reach the finalize worklist"
    )
    assert [c.topic_id for c in result.candidates] == [1234]
    polled_ids = {pt.topic_id for pt in result.polled_topics}
    assert all(c.topic_id in polled_ids for c in result.candidates), (
        "a candidate without its topic's poll record would be dispositioned while "
        "the topic stayed un-finalized, re-offering the same posts next run"
    )
    assert result.unexpected is True
    assert result.error is not None
    assert "topic 1111" in result.error
    assert "RuntimeError" in result.error, "the message names the exception type"
    # Both topics were fetched, so both calls are counted even though one raised.
    assert tally.count == 2


def test_gather_forum_mixes_classified_and_unclassified_failures(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run can carry both kinds of failure, each keeping its own grain.

    This is the combined ``error`` the run skill is told may hold several failures
    joined by ``; ``. The classified 404 still retires its topic (it reaches the
    worklist), the unclassified one is still withheld, and one unclassified failure
    anywhere is enough to flag the whole result.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)
    _admit_and_make_due(conn, 1111)  # raises in the per-post scan
    _admit_and_make_due(conn, 1234)  # 404 → retirement

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/t/1111.json":
            return httpx.Response(
                200, content=_TOPIC_1111_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    def flaky_is_post_seen(c: sqlite3.Connection, site_id: str, post_id: int) -> bool:
        raise RuntimeError("seen lookup blew up")

    monkeypatch.setattr(forum_store, "is_post_seen", flaky_is_post_seen)

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert [pt.topic_id for pt in result.polled_topics] == [1234], (
        "the retired topic advances; the one that raised does not"
    )
    assert result.candidates == []
    assert result.unexpected is True, "one unclassified failure flags the result"
    assert result.error is not None
    assert "retiring dead topic 1234" in result.error
    assert "topic 1111: RuntimeError" in result.error
    assert "; " in result.error, "both failures are surfaced, joined"


def test_gather_forum_does_not_absorb_a_store_error_per_topic(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store error inside a topic's gather propagates instead of costing the topic.

    It is scoped to a connection, table, or lock, never to one topic, so absorbing
    it would turn one broken store into every due topic failing in turn — and the
    caller would report a site as merely unclassified when the run itself is broken.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)
    _admit_and_make_due(conn, 1234)

    def broken_store(c: sqlite3.Connection, site_id: str, post_id: int) -> bool:
        raise sqlite3.OperationalError("no such table: forum_post_seen")

    monkeypatch.setattr(forum_store, "is_post_seen", broken_store)

    with (
        _client_from_handler(_two_topic_handler) as client,
        pytest.raises(sqlite3.OperationalError),
    ):
        gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())


def test_gather_forum_does_not_absorb_base_exception(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupt is the run's failure, not a topic's, so it propagates.

    The per-topic boundary catches ``Exception`` only: absorbing a
    ``KeyboardInterrupt`` into a topic's error would let an aborted run report
    itself as a routine gather.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)
    _admit_and_make_due(conn, 1234)

    def interrupted(c: sqlite3.Connection, site_id: str, post_id: int) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(forum_store, "is_post_seen", interrupted)

    with _client_from_handler(_two_topic_handler) as client, pytest.raises(KeyboardInterrupt):
        gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())


def test_gather_forum_no_qualifying_posts_emits_no_candidate(conn: sqlite3.Connection) -> None:
    """A due topic with no qualifying unseen posts produces no RuleBCandidate."""
    # Use a very high threshold so no posts qualify.
    site = _forum_site(poll_offsets_days=(0,), like_threshold=100)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    assert result.candidates == []
    assert result.error is None


# ---------------------------------------------------------------------------
# No writes during gather_forum
# ---------------------------------------------------------------------------


def test_gather_forum_writes_nothing_to_db(conn: sqlite3.Connection) -> None:
    """gather_forum must not write to forum_watch or forum_post_seen.

    Snapshot row counts before and after the call and assert they are equal.
    """
    site = _forum_site(poll_offsets_days=(0,), like_threshold=5)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/t/") and request.url.path.endswith(".json"):
            return httpx.Response(
                200, content=_TOPIC_JSON, headers={"content-type": "application/json"}
            )
        return httpx.Response(404, text="not found")

    _admit_and_make_due(conn, 1234)

    watch_before = conn.execute("SELECT * FROM forum_watch").fetchall()
    post_seen_before = conn.execute("SELECT * FROM forum_post_seen").fetchall()

    with _client_from_handler(handler) as client:
        result = gather_forum(conn, site, client=client, now=NOW, tally=FetchTally())

    watch_after = conn.execute("SELECT * FROM forum_watch").fetchall()
    post_seen_after = conn.execute("SELECT * FROM forum_post_seen").fetchall()

    assert watch_after == watch_before, "gather_forum must not modify forum_watch"
    assert post_seen_after == post_seen_before, "gather_forum must not modify forum_post_seen"
    # Sanity: a candidate was actually produced (so the function did work).
    assert len(result.candidates) > 0


# ---------------------------------------------------------------------------
# op_interest_kept reader in forum_store
# ---------------------------------------------------------------------------


def test_op_interest_kept_reader_returns_none_before_verdict(conn: sqlite3.Connection) -> None:
    """forum_store.op_interest_kept returns None before any set_op_verdict call."""
    from feed_filter.forum_store import op_interest_kept

    forum_store.admit_topic(conn, SITE_ID, 999, first_seen_at=NOW)
    assert op_interest_kept(conn, SITE_ID, 999) is None


def test_op_interest_kept_reader_returns_verdict(conn: sqlite3.Connection) -> None:
    """forum_store.op_interest_kept returns the stored verdict (1 or 0)."""
    from feed_filter.forum_store import op_interest_kept

    forum_store.admit_topic(conn, SITE_ID, 998, first_seen_at=NOW)
    forum_store.set_op_verdict(conn, SITE_ID, 998, kept=1)
    assert op_interest_kept(conn, SITE_ID, 998) == 1

    forum_store.set_op_verdict(conn, SITE_ID, 998, kept=0)
    assert op_interest_kept(conn, SITE_ID, 998) == 0


def test_op_interest_kept_reader_returns_none_for_unknown_topic(conn: sqlite3.Connection) -> None:
    """forum_store.op_interest_kept returns None for a topic not in forum_watch."""
    from feed_filter.forum_store import op_interest_kept

    assert op_interest_kept(conn, SITE_ID, 99999) is None
