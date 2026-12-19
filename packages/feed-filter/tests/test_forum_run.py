"""Behavior tests for the code-driven forum run (``run_forum``).

The seen-store and the vault are real (tmp); the model is a fake runner, the one
thing outside the system.
"""

import contextlib
import json
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

import kboat.lock
from feed_filter import forum_store
from feed_filter.forum_run import ForumUnit, Poll, run_forum
from feed_filter.seen import open_db
from feed_filter.sites import SiteConfig
from kboat.canonical import canonical_url
from kboat.lock import vault_lock
from kboat.model_call import RunOutput, ServedText
from kboat.naming import note_slug

FORUM = SiteConfig(
    id="fx",
    name="Forum",
    forum_url="https://forum.example.com",
    forum_subject="Elixir",
    poll_offsets_days=(1, 3),
)
URL_1 = "https://forum.example.com/t/first-topic/1"
URL_2 = "https://forum.example.com/t/second-topic/2"


@dataclass
class FakeRunner:
    """Answers each call from ``answer(prompt)``: a verdict dict or an error string."""

    answer: Callable[[str], dict[str, Any] | str]
    prompts: list[str] = field(default_factory=list)

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        schema: Any,
        web_fetch: bool,
        served: ServedText | None,
    ) -> RunOutput:
        self.prompts.append(prompt)
        got = self.answer(prompt)
        n = len(self.prompts)
        if isinstance(got, str):
            return RunOutput(None, f"s-{n}", 0.01, got)
        return RunOutput(got, f"s-{n}", 0.01, None)


def verdict(keep: bool, *, title: str = "Judged", summary: str = "gist") -> dict[str, Any]:
    return {"keep": keep, "title": title, "summary": summary, "reason": "r"}


def keyed(table: dict[str, dict[str, Any] | str]) -> Callable[[str], dict[str, Any] | str]:
    """A runner answer keyed by a marker the prompt contains."""

    def answer(prompt: str) -> dict[str, Any] | str:
        return next(v for marker, v in table.items() if marker in prompt)

    return answer


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with contextlib.closing(open_db(tmp_path / "feed-filter.db")) as c:
        for topic_id in (1, 2):
            forum_store.admit_topic(c, FORUM.id, topic_id, 0, poll_eligible=True)
        yield c


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    return v


def rule_a(topic_id: int, url: str, *, op_text: str | None = "opening post") -> ForumUnit:
    return ForumUnit(
        site_id=FORUM.id,
        topic_id=topic_id,
        topic_url=url,
        title=f"Topic {topic_id}",
        rule="A",
        op_text=op_text,
    )


def rule_b(topic_id: int, url: str, post_id: int, *, text: str = "a reply") -> ForumUnit:
    return ForumUnit(
        site_id=FORUM.id,
        topic_id=topic_id,
        topic_url=url,
        title=f"Topic {topic_id}",
        rule="B",
        post_id=post_id,
        post_number=post_id % 100,
        like_count=12,
        text=text,
    )


def run(
    conn: sqlite3.Connection,
    vault: Path,
    tmp_path: Path,
    units: list[ForumUnit],
    *,
    topic_runner: FakeRunner,
    post_runner: FakeRunner | None = None,
    polls: list[Poll] | None = None,
    concurrency: int = 2,
) -> dict[str, Any]:
    return run_forum(
        conn,
        units,
        polls or [],
        {FORUM.id: FORUM},
        criteria="# criteria",
        topic_runner=topic_runner,
        post_runner=post_runner or topic_runner,
        vault=vault,
        today="2026-12-14",
        log_dir=tmp_path / "logs",
        concurrency=concurrency,
    )


def note(vault: Path, url: str) -> Path:
    return vault / "Feeds" / f"{note_slug(str(canonical_url(url)))}.md"


def test_a_rule_a_keep_is_written_and_recorded_and_a_drop_only_recorded(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(keyed({URL_1: verdict(True), URL_2: verdict(False)}))

    report = run(conn, vault, tmp_path, [rule_a(1, URL_1), rule_a(2, URL_2)], topic_runner=runner)

    assert [(e["topic_id"], e["outcome"]) for e in report["entries"]] == [
        (1, "kept"),
        (2, "dropped"),
    ]
    written = note(vault, URL_1).read_text()
    assert "feed_kind: forum" in written
    assert "summary: gist" in written
    assert "wall: false" in written
    assert not note(vault, URL_2).exists()
    assert forum_store.op_interest_kept(conn, FORUM.id, 1) == 1
    assert forum_store.op_interest_kept(conn, FORUM.id, 2) == 0


def test_a_rule_b_post_is_judged_by_the_post_runner_and_recorded_at_post_grain(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    topics = FakeRunner(lambda _: "the topic runner judged a post")
    posts = FakeRunner(keyed({"keep me": verdict(True), "drop me": verdict(False)}))

    report = run(
        conn,
        vault,
        tmp_path,
        [rule_b(1, URL_1, 101, text="keep me"), rule_b(1, URL_1, 102, text="drop me")],
        topic_runner=topics,
        post_runner=posts,
    )

    assert [(e["post_id"], e["outcome"]) for e in report["entries"]] == [
        (101, "kept"),
        (102, "dropped"),
    ]
    assert topics.prompts == []
    assert note(vault, URL_1).exists()
    assert forum_store.is_post_seen(conn, FORUM.id, 101)
    assert forum_store.is_post_seen(conn, FORUM.id, 102)
    # Rule B does not own the topic's interest verdict.
    assert forum_store.op_interest_kept(conn, FORUM.id, 1) is None


def test_a_failed_judgment_is_handed_to_a_human_and_recorded_on_its_axis(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(
        keyed({"fail-op": "rate limited", "fail-post": "rate limited", "fine-post": verdict(False)})
    )

    report = run(
        conn,
        vault,
        tmp_path,
        [
            rule_a(1, URL_1, op_text="fail-op"),
            rule_b(2, URL_2, 201, text="fail-post"),
            rule_b(2, URL_2, 202, text="fine-post"),
        ],
        topic_runner=runner,
        concurrency=1,
    )

    outcomes = {(e["topic_id"], e["post_id"]): e["outcome"] for e in report["entries"]}
    assert outcomes == {
        (1, None): "error_fallback",
        (2, 201): "error_fallback",
        (2, 202): "dropped",
    }
    assert "judging failed: rate limited" in note(vault, URL_1).read_text()
    assert "title: Topic 1" in note(vault, URL_1).read_text()
    assert note(vault, URL_2).exists()
    assert forum_store.op_interest_kept(conn, FORUM.id, 1) == 1
    assert forum_store.is_post_seen(conn, FORUM.id, 201)


def watch(conn: sqlite3.Connection, topic_id: int) -> tuple[int, int | None]:
    row = conn.execute(
        "SELECT completed_polls, last_like_count FROM forum_watch WHERE site_id = ? AND topic_id = ?",
        (FORUM.id, topic_id),
    ).fetchone()
    return row[0], row[1]


def test_each_polled_topic_advances_once_its_units_are_written(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(lambda _: verdict(False))

    report = run(
        conn,
        vault,
        tmp_path,
        [rule_b(1, URL_1, 101)],
        topic_runner=runner,
        polls=[Poll(FORUM.id, 1, 30), Poll(FORUM.id, 2, 4)],
    )

    assert watch(conn, 1) == (1, 30)
    # A topic with no candidate still advances: its gather found nothing to judge.
    assert watch(conn, 2) == (1, 4)
    assert report["polls_finalized"] == 2


def test_a_topic_left_partly_unwritten_by_a_stop_is_not_advanced(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(lambda _: "usage limit reached")

    report = run(
        conn,
        vault,
        tmp_path,
        [rule_b(1, URL_1, 101), rule_b(1, URL_1, 102), rule_b(1, URL_1, 103)],
        topic_runner=runner,
        polls=[Poll(FORUM.id, 1, 30), Poll(FORUM.id, 2, 4)],
        concurrency=1,
    )

    assert report["stopped"] is not None
    assert {e["outcome"] for e in report["entries"]} == {"not_written"}
    assert not forum_store.is_post_seen(conn, FORUM.id, 101)
    assert watch(conn, 1) == (0, None)
    assert watch(conn, 2) == (1, 4)


def test_a_lone_candidate_whose_judgment_fails_stops_the_run_and_its_topic_is_not_advanced(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # A run too small to reach the streak still cannot tell an outage from trouble
    # with its one unit, so it leaves the unit for the next run rather than handing
    # it to a human and advancing its topic for good.
    runner = FakeRunner(lambda _: "Failed to authenticate: this login reached its time limit")

    report = run(
        conn,
        vault,
        tmp_path,
        [rule_b(1, URL_1, 101)],
        topic_runner=runner,
        polls=[Poll(FORUM.id, 1, 30)],
    )

    assert report["stopped"] is not None
    assert [e["outcome"] for e in report["entries"]] == ["not_written"]
    assert not note(vault, URL_1).exists()
    assert not forum_store.is_post_seen(conn, FORUM.id, 101)
    assert watch(conn, 1) == (0, None)


def test_a_held_vault_defers_the_unit_leaves_its_topic_unadvanced_and_carries_on(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kboat.lock, "DEFAULT_WAIT_S", 0.1)
    runner = FakeRunner(keyed({URL_1: verdict(True), URL_2: verdict(False)}))

    with vault_lock(vault):
        report = run(
            conn,
            vault,
            tmp_path,
            [rule_b(1, URL_1, 101), rule_b(2, URL_2, 201)],
            topic_runner=runner,
            polls=[Poll(FORUM.id, 1, 30), Poll(FORUM.id, 2, 4)],
        )

    assert [e["outcome"] for e in report["entries"]] == ["locked", "dropped"]
    assert report["stopped"] is None
    assert not forum_store.is_post_seen(conn, FORUM.id, 101)
    assert watch(conn, 1) == (0, None)
    assert watch(conn, 2) == (1, 4)


def test_a_write_failure_that_will_recur_stops_the_run(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    runner = FakeRunner(lambda _: verdict(True))

    report = run(
        conn,
        tmp_path / "no-vault",
        tmp_path,
        [rule_b(1, URL_1, 101), rule_b(2, URL_2, 201)],
        topic_runner=runner,
        polls=[Poll(FORUM.id, 1, 30)],
        concurrency=1,
    )

    first, second = report["entries"]
    assert first["outcome"] == "write_failed"
    assert report["stopped"] == first["write"]["error"]
    assert second["outcome"] == "not_written"
    assert watch(conn, 1) == (0, None)


def test_the_report_is_logged_with_each_session_and_the_totals(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(keyed({URL_1: verdict(True), URL_2: verdict(False)}))
    sites = [{"site_id": FORUM.id, "error": None}]

    report = run_forum(
        conn,
        [rule_a(1, URL_1), rule_a(2, URL_2)],
        [],
        {FORUM.id: FORUM},
        criteria="# criteria",
        topic_runner=runner,
        post_runner=runner,
        vault=vault,
        today="2026-12-14",
        log_dir=tmp_path / "logs",
        concurrency=1,
        site_status=sites,
    )

    assert json.loads(Path(report["log"]).read_text()) == report
    assert report["complete"] is True
    assert report["sites"] == sites
    assert {e["session_id"] for e in report["entries"]} == {"s-1", "s-2"}
    assert report["totals"]["kept"] == 1
    assert report["totals"]["dropped"] == 1
    assert report["totals"]["cost_usd"] == 0.02


def test_a_site_s_own_poll_offsets_decide_when_its_topic_retires(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    one_poll = SiteConfig(
        id=FORUM.id, name="Forum", forum_url=FORUM.forum_url, poll_offsets_days=(0,)
    )

    run_forum(
        conn,
        [],
        [Poll(FORUM.id, 1, 30)],
        {FORUM.id: one_poll},
        criteria="# criteria",
        topic_runner=FakeRunner(lambda _: verdict(False)),
        post_runner=FakeRunner(lambda _: verdict(False)),
        vault=vault,
        today="2026-12-14",
        log_dir=tmp_path / "logs",
        concurrency=1,
    )

    retired = conn.execute(
        "SELECT retired FROM forum_watch WHERE site_id = ? AND topic_id = 1", (FORUM.id,)
    ).fetchone()[0]
    assert retired == 1


def test_a_topic_advances_after_a_keep_and_after_a_judging_failed_note(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # Both record the disposition, so neither leaves anything for the topic's next poll.
    runner = FakeRunner(keyed({"keep-post": verdict(True), "fail-post": "rate limited"}))

    report = run(
        conn,
        vault,
        tmp_path,
        [rule_b(1, URL_1, 101, text="keep-post"), rule_b(2, URL_2, 201, text="fail-post")],
        topic_runner=runner,
        polls=[Poll(FORUM.id, 1, 30), Poll(FORUM.id, 2, 4)],
        concurrency=1,
    )

    assert [e["outcome"] for e in report["entries"]] == ["kept", "error_fallback"]
    assert watch(conn, 1) == (1, 30)
    assert watch(conn, 2) == (1, 4)
