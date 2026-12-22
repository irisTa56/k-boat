"""Behavior tests for the code-driven article run (``run_articles``).

The seen-store and the vault are real (tmp); the model is a fake runner, the one
thing outside the system.
"""

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

import kboat.lock
from feed_filter import article_run
from feed_filter.article_run import Candidate, run_articles
from feed_filter.seen import open_db
from feed_filter.sites import SiteConfig
from kboat.canonical import canonical_url
from kboat.lock import vault_lock
from kboat.model_call import RunOutput, ServedText
from kboat.naming import note_slug

FEED = SiteConfig(id="ex", name="Example", feed_url="https://example.com/feed.xml")
KEEP = "https://example.com/posts/keep"
DROP = "https://example.com/posts/drop"


@dataclass
class FakeRunner:
    """Answers each call from ``answer(prompt)``: a verdict dict or an error string."""

    answer: Callable[[str], dict[str, Any] | str]
    prompts: list[str] = field(default_factory=list)
    bodies: list[str | None] = field(default_factory=list)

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
        self.bodies.append(served.text if served else None)
        got = self.answer(prompt)
        n = len(self.prompts)
        if isinstance(got, str):
            return RunOutput(None, f"s-{n}", 0.01, got)
        return RunOutput(got, f"s-{n}", 0.01, None)


def verdict(keep: bool, *, wall: bool = False, title: str = "Judged", summary: str = "gist"):
    return {"keep": keep, "wall": wall, "title": title, "summary": summary, "reason": "r"}


def by_url(**answers: dict[str, Any] | str) -> Callable[[str], dict[str, Any] | str]:
    """A runner answer keyed by which candidate URL the prompt names."""
    table = {globals()[k]: v for k, v in answers.items()}

    def answer(prompt: str) -> dict[str, Any] | str:
        return next(v for url, v in table.items() if url in prompt)

    return answer


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with contextlib.closing(open_db(tmp_path / "feed-filter.db")) as c:
        yield c


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    return v


def candidate(
    url: str, *, title: str | None = "Feed title", body: str | None = "body"
) -> Candidate:
    return Candidate(site_id=FEED.id, url=url, title=title, kind="feed", body=body)


def run(
    conn: sqlite3.Connection,
    vault: Path,
    runner: FakeRunner,
    candidates: list[Candidate],
    tmp_path: Path,
    *,
    concurrency: int = 2,
) -> dict[str, Any]:
    return run_articles(
        conn,
        candidates,
        {FEED.id: FEED},
        criteria="# criteria",
        runner=runner,
        vault=vault,
        today="2026-12-14",
        log_dir=tmp_path / "logs",
        concurrency=concurrency,
    )


def note(vault: Path, url: str) -> Path:
    return vault / "Feeds" / f"{note_slug(str(canonical_url(url)))}.md"


def kept(conn: sqlite3.Connection, url: str) -> int | None:
    row = conn.execute(
        "SELECT kept FROM seen WHERE canonical_url = ?", (str(canonical_url(url)),)
    ).fetchone()
    return None if row is None else row[0]


def test_a_keep_is_written_and_recorded_and_a_drop_only_recorded(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(by_url(KEEP=verdict(True), DROP=verdict(False)))

    report = run(conn, vault, runner, [candidate(KEEP), candidate(DROP)], tmp_path)

    assert [(e["url"], e["outcome"]) for e in report["entries"]] == [
        (KEEP, "kept"),
        (DROP, "dropped"),
    ]
    assert "title: Judged" in note(vault, KEEP).read_text()
    assert not note(vault, DROP).exists()
    assert kept(conn, KEEP) == 1
    assert kept(conn, DROP) == 0


def test_a_wall_is_written_under_its_url_for_a_human_to_read(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # The page shown was a gate, whose title is the gate's, so the note falls back to
    # the URL; it is handed off once and recorded, even where the judge said drop.
    runner = FakeRunner(by_url(KEEP=verdict(False, wall=True, title="Sign in")))

    report = run(conn, vault, runner, [candidate(KEEP)], tmp_path)

    assert report["entries"][0]["outcome"] == "walled"
    text = note(vault, KEEP).read_text()
    assert "wall: true" in text
    assert f"title: {KEEP}" in text
    assert kept(conn, KEEP) == 1


def test_an_unjudged_entry_is_written_for_a_human_rather_than_lost(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # Another entry judged in the same run shows the judge works, so the failure is
    # this entry's own.
    runner = FakeRunner(by_url(KEEP="error_max_turns: ran out", DROP=verdict(False)))

    report = run(
        conn,
        vault,
        runner,
        [candidate(KEEP, title="Feed title"), candidate(DROP)],
        tmp_path,
        concurrency=1,
    )

    assert report["stopped"] is None
    entry = next(e for e in report["entries"] if e["url"] == KEEP)
    assert entry["outcome"] == "error_fallback"
    assert entry["error"] == "error_max_turns: ran out"
    text = note(vault, KEEP).read_text()
    assert "title: Feed title" in text
    assert "judging failed: error_max_turns: ran out" in text
    assert kept(conn, KEEP) == 1


def test_a_held_vault_defers_the_entry_and_the_run_carries_on(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The holder finishes, so the entry is left unseen for the next run, and the run
    # does not stop: a drop needs no vault and is still recorded.
    monkeypatch.setattr(kboat.lock, "DEFAULT_WAIT_S", 0.1)
    runner = FakeRunner(by_url(KEEP=verdict(True), DROP=verdict(False)))

    with vault_lock(vault):
        report = run(conn, vault, runner, [candidate(KEEP), candidate(DROP)], tmp_path)

    assert [e["outcome"] for e in report["entries"]] == ["locked", "dropped"]
    assert not note(vault, KEEP).exists()
    assert kept(conn, KEEP) is None
    assert kept(conn, DROP) == 0


def test_a_note_naming_a_key_twice_is_reported_and_the_run_carries_on(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # It concerns this one note and waits on a human, so the others are still written.
    feeds = vault / "Feeds"
    feeds.mkdir()
    bad = note(vault, KEEP)
    bad.write_text(
        f"---\ntype: feed\ntitle: T\nurl: {canonical_url(KEEP)}\n"
        "read: false\nshelved: true\nshelved: false\ndismissed: false\nwall: false\n"
        "feed_kind: article\nsite_id: ex\nsummary:\nadded_date: 2026-07-01\n---\n",
        encoding="utf-8",
    )
    runner = FakeRunner(by_url(KEEP=verdict(True), DROP=verdict(True)))

    report = run(conn, vault, runner, [candidate(KEEP), candidate(DROP)], tmp_path)

    first, second = report["entries"]
    assert first["outcome"] == "repeated_key"
    assert first["write"] == {"path": f"Feeds/{bad.name}", "keys": ["shelved"]}
    assert kept(conn, KEEP) is None
    assert second["outcome"] == "kept"


def test_a_note_the_writer_refuses_stops_the_run_with_the_entry_unseen(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # A hand-broken note at the entry's slug (no frontmatter fence) is a refusal the
    # writer raises rather than a disk failure; it waits on a human repairing it.
    feeds = vault / "Feeds"
    feeds.mkdir()
    note(vault, KEEP).write_text("no frontmatter here\n", encoding="utf-8")
    runner = FakeRunner(by_url(KEEP=verdict(True)))

    report = run(conn, vault, runner, [candidate(KEEP)], tmp_path)

    (entry,) = report["entries"]
    assert entry["outcome"] == "write_failed"
    assert entry["write"]["error"].startswith("VaultError")
    assert report["stopped"] == entry["write"]["error"]
    assert kept(conn, KEEP) is None


def test_a_write_failure_that_will_recur_stops_the_run_and_leaves_the_rest_unseen(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    # A vault that is not there fails every write alike, so the run stops writing
    # rather than hand each later keep the same failure; nothing after it is recorded,
    # so the next run gathers it again.
    runner = FakeRunner(by_url(KEEP=verdict(True), DROP=verdict(False)))
    missing = tmp_path / "no-vault"

    report = run(conn, missing, runner, [candidate(KEEP), candidate(DROP)], tmp_path, concurrency=1)

    first, second = report["entries"]
    assert first["outcome"] == "write_failed"
    assert first["write"]["error"]
    assert second["outcome"] == "not_written"
    assert report["stopped"] == first["write"]["error"]
    assert kept(conn, KEEP) is None
    assert kept(conn, DROP) is None


def test_a_judgment_already_under_way_when_the_run_stops_keeps_its_session_in_the_report(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    # The call was paid for and is resumable, so the report still names it.
    def answer(prompt: str) -> dict[str, Any] | str:
        if DROP in prompt:
            time.sleep(0.2)
            return verdict(False)
        return verdict(True)

    report = run(
        conn,
        tmp_path / "no-vault",
        FakeRunner(answer),
        [candidate(KEEP), candidate(DROP)],
        tmp_path,
        concurrency=2,
    )

    second = report["entries"][1]
    assert second["outcome"] == "not_written"
    assert second["session_id"] is not None
    assert second["verdict"]["keep"] is False
    assert kept(conn, DROP) is None


def test_the_report_is_also_written_to_the_log_it_names_with_its_totals(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    runner = FakeRunner(by_url(KEEP=verdict(True), DROP=verdict(False)))

    report = run(conn, vault, runner, [candidate(KEEP), candidate(DROP)], tmp_path)

    log = Path(report["log"])
    assert log.parent == tmp_path / "logs"
    assert json.loads(log.read_text()) == report
    assert report["complete"] is True
    assert report["totals"] == {
        "entries": 2,
        "kept": 1,
        "walled": 0,
        "dropped": 1,
        "error_fallback": 0,
        "locked": 0,
        "repeated_key": 0,
        "write_failed": 0,
        "not_written": 0,
        "cost_usd": 0.02,
    }


def test_a_run_cut_short_still_leaves_its_log_marked_incomplete(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The seen-store failing is the run's failure, so it propagates, but the calls
    # already paid for and their session ids survive in the log.
    def locked_db(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(article_run, "record", locked_db)
    runner = FakeRunner(by_url(KEEP=verdict(True)))

    with pytest.raises(sqlite3.OperationalError):
        run(conn, vault, runner, [candidate(KEEP)], tmp_path)

    (log,) = (tmp_path / "logs").iterdir()
    written = json.loads(log.read_text())
    assert written["complete"] is False
    assert [(e["outcome"], e["session_id"]) for e in written["entries"]] == [("not_written", "s-1")]


def test_the_judge_gets_the_feed_body_and_the_sites_own_selection(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    site = SiteConfig(
        id="ex", name="Example", feed_url="https://example.com/feed.xml", selection="Only maps."
    )
    runner = FakeRunner(by_url(KEEP=verdict(False)))

    run_articles(
        conn,
        [candidate(KEEP, body="the whole body")],
        {site.id: site},
        criteria="# criteria",
        runner=runner,
        vault=vault,
        today="2026-12-14",
        log_dir=tmp_path / "logs",
        concurrency=1,
    )

    assert runner.bodies == ["the whole body"]
    assert "Only maps." in runner.prompts[0]


def posts(n: int) -> list[str]:
    return [f"https://example.com/posts/p{i}" for i in range(n)]


def test_an_outage_failing_every_judgment_records_nothing_and_stops_the_run(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # The model service being down says nothing about the entries, so none of them is
    # handed to a human or marked seen: the next run gathers them all again.
    urls = posts(6)
    runner = FakeRunner(lambda _prompt: "service unavailable")

    report = run(conn, vault, runner, [candidate(u) for u in urls], tmp_path)

    recorded = [u for u in urls if kept(conn, u) is not None]
    written = [u for u in urls if note(vault, u).exists()]
    assert recorded == []
    assert written == []
    assert report["stopped"] is not None


def test_a_runner_that_raises_for_one_entry_is_reported_and_the_others_are_dispositioned(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    boom_url, *others = posts(4)

    def answer(prompt: str) -> dict[str, Any] | str:
        if boom_url in prompt:
            raise RuntimeError("boom")
        return verdict(True)

    report = run(
        conn, vault, FakeRunner(answer), [candidate(u) for u in [boom_url, *others]], tmp_path
    )

    by = {e["url"]: e for e in report["entries"]}
    assert set(by) == {boom_url, *others}
    assert "boom" in by[boom_url]["error"]
    for u in others:
        assert by[u]["outcome"] == "kept"
        assert note(vault, u).exists()
        assert kept(conn, u) == 1


def test_a_run_cut_short_by_an_exception_does_not_start_the_judgments_not_yet_begun(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_failing = threading.Event()

    def locked_db(*_a: Any, **_k: Any) -> None:
        write_failing.set()
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(article_run, "record", locked_db)

    def answer(_prompt: str) -> dict[str, Any]:
        # The judgment under way when the first write fails outlasts the failure's way
        # up to the pool, however late that write came.
        if len(runner.prompts) > 1:
            write_failing.wait(timeout=10)
            time.sleep(0.2)
        return verdict(True)

    runner = FakeRunner(answer)
    before = set(threading.enumerate())

    with pytest.raises(sqlite3.OperationalError):
        run(conn, vault, runner, [candidate(u) for u in posts(6)], tmp_path, concurrency=1)

    # A worker left running would still be starting judgments after this count.
    assert set(threading.enumerate()) <= before
    assert len(runner.prompts) <= 2


def test_failed_judgments_short_of_a_streak_are_each_handed_to_a_human(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # Fail, ok, fail, fail, ok, judged in that order (one worker): no three failures
    # in a row, so the run goes on and every failed entry gets its note and its record.
    urls = posts(5)
    failing = {urls[0], urls[2], urls[3]}

    def answer(prompt: str) -> dict[str, Any] | str:
        return "error_max_turns: ran out" if any(u in prompt for u in failing) else verdict(True)

    report = run(
        conn, vault, FakeRunner(answer), [candidate(u) for u in urls], tmp_path, concurrency=1
    )

    assert report["stopped"] is None
    assert [e["outcome"] for e in report["entries"]] == [
        "error_fallback",
        "kept",
        "error_fallback",
        "error_fallback",
        "kept",
    ]
    for u in failing:
        assert "judging failed" in note(vault, u).read_text()
        assert kept(conn, u) == 1


def test_a_verdict_text_holding_a_lone_surrogate_does_not_break_the_run(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path
) -> None:
    # JSON decodes a "\ud83d" escape to a lone surrogate, which UTF-8 cannot encode.
    # It must not reach the note write, the record, or the log as a codec error.
    runner = FakeRunner(
        by_url(
            KEEP=verdict(True, title="half \ud83d emoji", summary="gist \ud83d cut"),
            DROP=verdict(True),
        )
    )

    report = run(conn, vault, runner, [candidate(KEEP), candidate(DROP)], tmp_path)

    assert {e["url"]: e["outcome"] for e in report["entries"]} == {KEEP: "kept", DROP: "kept"}
    assert note(vault, KEEP).is_file()
    assert note(vault, DROP).is_file()
    assert kept(conn, KEEP) == 1
    assert kept(conn, DROP) == 1
    log = Path(report["log"])
    assert isinstance(json.loads(log.read_text(encoding="utf-8")), dict)


def test_a_run_cut_short_by_an_exception_logs_the_judgment_still_under_way(
    conn: sqlite3.Connection, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first write fails while the second judgment is still running; that call was
    # paid for, so the log still holds its entry and session.
    def locked_db(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(article_run, "record", locked_db)

    def answer(prompt: str) -> dict[str, Any]:
        if DROP in prompt:
            time.sleep(0.2)
        return verdict(False)

    with pytest.raises(sqlite3.OperationalError):
        run(
            conn,
            vault,
            FakeRunner(answer),
            [candidate(KEEP), candidate(DROP)],
            tmp_path,
            concurrency=2,
        )

    (log,) = (tmp_path / "logs").iterdir()
    written = json.loads(log.read_text())
    assert written["complete"] is False
    by = {e["url"]: e for e in written["entries"]}
    assert set(by) == {KEEP, DROP}
    assert all(e["session_id"] is not None for e in by.values())
