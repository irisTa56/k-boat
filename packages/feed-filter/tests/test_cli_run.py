"""CLI tests for the code-driven runs (``run-articles``, ``run-forum``).

The registry, seen-store, vault and criteria file are real (tmp); the network is an
httpx ``MockTransport`` and the model a fake runner.
"""

import contextlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from _clock import Clock

from feed_filter import cli, forum_store
from feed_filter.config import db_path, sites_path
from feed_filter.forum_pipeline import (
    AdmitResult,
    FetchTally,
    GatherForumResult,
    PolledTopic,
    RuleACandidate,
    RuleBCandidate,
    TriggerPost,
)
from feed_filter.seen import open_db
from feed_filter.sites import SiteConfig, add_site
from feed_filter.vault import VaultRepeatedKeyError
from kboat.canonical import canonical_url
from kboat.lock import VaultLockedError
from kboat.model_call import RunOutput, ServedText

FIXTURES = Path(__file__).parent / "fixtures"
FIRST = "https://example.com/posts/first"
SECOND = "https://example.com/posts/second"


@dataclass
class FakeRunner:
    """Keeps the entries whose URL is in ``keep``, drops the rest."""

    keep: set[str]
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
        keep = any(u in prompt for u in self.keep)
        return RunOutput(
            structured={"keep": keep, "wall": False, "title": "T", "summary": "g", "reason": "r"},
            session_id=f"s-{len(self.prompts)}",
            cost_usd=0.01,
            error=None,
        )


@pytest.fixture
def running(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> FakeRunner:
    """A registered feed site, a criteria file, a feed served over a fake network."""
    add_site(sites_path(), SiteConfig(id="ex", name="Ex", feed_url="https://example.com/f.xml"))
    criteria = state_dir / "selection.md"
    criteria.write_text("# criteria\n")
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))
    monkeypatch.setenv("FEED_FILTER_LOG_DIR", str(state_dir / "logs"))

    def serve_feed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=(FIXTURES / "rss.xml").read_bytes())

    monkeypatch.setattr(
        cli, "build_client", lambda: httpx.Client(transport=httpx.MockTransport(serve_feed))
    )
    runner = FakeRunner(keep={FIRST})
    monkeypatch.setattr(cli, "judge_runner", lambda _model=None: runner)
    return runner


def _kept(url: str) -> int | None:
    with contextlib.closing(open_db(db_path())) as conn:
        row = conn.execute(
            "SELECT kept FROM seen WHERE canonical_url = ?", (str(canonical_url(url)),)
        ).fetchone()
    return None if row is None else row[0]


def test_run_articles_gathers_judges_and_writes_every_new_entry(
    running: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["run-articles"])

    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert sorted((e["url"], e["outcome"]) for e in report["entries"]) == [
        (FIRST, "kept"),
        (SECOND, "dropped"),
    ]
    assert [s["site_id"] for s in report["sites"]] == ["ex"]
    assert json.loads(Path(report["log"]).read_text()) == report
    assert _kept(FIRST) == 1
    assert _kept(SECOND) == 0


def test_run_articles_stamps_a_today_the_note_can_hold(
    running: FakeRunner, state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `--today` is stamped into a Feeds/ note, so it goes through the same validation
    # as every other CLI reaching that writer. `20260719` is a date `fromisoformat`
    # reads and a vault date property is not, so it lands canonicalised rather than
    # as itself.
    rc = cli.main(["run-articles", "--today", "20260719"])

    assert rc == 0
    (written,) = (state_dir / "vault" / "Feeds").glob("*.md")
    assert "added_date: 2026-07-19" in written.read_text()


def _gathered_anything() -> bool:
    with contextlib.closing(open_db(db_path())) as conn:
        health = conn.execute("SELECT COUNT(*) FROM site_health").fetchone()[0]
        seen = conn.execute("SELECT COUNT(*) FROM seen").fetchone()[0]
    return bool(health or seen)


def test_run_articles_without_a_vault_judges_nothing(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # No keep could be written, so no judgment is paid for and no gather is counted.
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(state_dir / "typo-vault"))

    rc = cli.main(["run-articles"])

    assert rc == 1
    assert "absent" in capsys.readouterr().err
    assert running.prompts == []
    assert not _gathered_anything()


def test_run_articles_without_criteria_judges_nothing(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(state_dir / "absent.md"))

    rc = cli.main(["run-articles"])

    assert rc == 1
    assert "no selection criteria" in capsys.readouterr().err
    assert running.prompts == []
    assert not _gathered_anything()


def test_run_articles_exits_non_zero_when_a_write_failure_stopped_it(
    running: FakeRunner, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The scheduled task notifies on this exit.
    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("feed_filter.article_run.write_feed_note", refuse)

    rc = cli.main(["run-articles"])

    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["stopped"] == "OSError: disk full"


def test_run_articles_with_a_vault_the_os_refuses_to_stat_says_refused_not_absent(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A vault that cannot be read is not a vault that is absent: the two need
    # different actions from a human.
    parent = state_dir / "locked-parent"
    parent.mkdir()
    vault = parent / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    parent.chmod(0o000)
    try:
        rc = cli.main(["run-articles"])
        err = capsys.readouterr().err
    finally:
        parent.chmod(0o700)

    assert rc == 1
    assert "refused" in err
    assert "no vault" not in err
    assert running.prompts == []
    assert not _gathered_anything()


# --- run-forum ----------------------------------------------------------------

FORUM_URL = "https://forum.example.com"
TOPIC_A = f"{FORUM_URL}/t/topic-a/1"
TOPIC_B = f"{FORUM_URL}/t/topic-b/2"


@dataclass
class ForumRunner:
    """Answers every forum judgment with ``keep``, recording each prompt."""

    keep: bool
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
        return RunOutput(
            structured={"keep": self.keep, "title": "T", "summary": "g", "reason": "r"},
            session_id=f"s-{len(self.prompts)}",
            cost_usd=0.01,
            error=None,
        )


@pytest.fixture
def forum_running(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, ForumRunner]:
    """A registered forum whose gather yields one Rule-A and one Rule-B candidate."""
    add_site(sites_path(), SiteConfig(id="fx", name="Fx", forum_url=FORUM_URL))
    with contextlib.closing(open_db(db_path())) as conn:
        for topic_id in (1, 2):
            forum_store.admit_topic(conn, "fx", topic_id, 0, poll_eligible=True)
    criteria = state_dir / "selection.md"
    criteria.write_text("# criteria\n")
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))
    monkeypatch.setenv("FEED_FILTER_LOG_DIR", str(state_dir / "logs"))
    monkeypatch.setattr(cli, "build_client", lambda: contextlib.nullcontext(None))

    def admit(conn: object, site: SiteConfig, *, client: object, now: int, tally: FetchTally):
        tally.count += 3
        candidate = RuleACandidate(topic_id=1, topic_url=TOPIC_A, title="A", op_text="op")
        return AdmitResult(
            candidates=[candidate], error=None, all_feeds_failed=False, zero_links=False
        )

    def gather(conn: object, site: SiteConfig, *, client: object, now: int, tally: FetchTally):
        tally.count += 1
        post = TriggerPost(post_id=20, post_number=3, like_count=9, text="reply")
        candidate = RuleBCandidate(
            topic_id=2, topic_url=TOPIC_B, title="B", trigger_posts=[post], effective_threshold=6
        )
        return GatherForumResult(
            candidates=[candidate],
            polled_topics=[PolledTopic(topic_id=2, like_count=9)],
            error=None,
            unexpected=False,
        )

    monkeypatch.setattr(cli, "admit_from_feeds", admit)
    monkeypatch.setattr(cli, "gather_forum", gather)
    runners = {"sonnet": ForumRunner(keep=True), "haiku": ForumRunner(keep=False)}
    monkeypatch.setattr(cli, "judge_runner", lambda model="haiku": runners[model])
    return runners


def test_run_forum_gathers_judges_writes_and_advances_each_polled_topic(
    forum_running: dict[str, ForumRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["run-forum"])

    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert [
        (e["rule"], e["outcome"]) for e in sorted(report["entries"], key=lambda e: e["rule"])
    ] == [
        ("A", "kept"),
        ("B", "dropped"),
    ]
    # Rule A's cross-domain call is Sonnet's, Rule B's post call haiku's.
    assert len(forum_running["sonnet"].prompts) == 1
    assert len(forum_running["haiku"].prompts) == 1
    assert report["discourse_fetches"] == 4
    assert report["polls_finalized"] == 1
    assert [s["site_id"] for s in report["sites"]] == ["fx"]
    with contextlib.closing(open_db(db_path())) as conn:
        assert forum_store.op_interest_kept(conn, "fx", 1) == 1
        assert forum_store.is_post_seen(conn, "fx", 20)


def test_run_forum_exits_non_zero_when_a_write_failure_stopped_it(
    forum_running: dict[str, ForumRunner],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("feed_filter.forum_run.write_feed_note", refuse)

    rc = cli.main(["run-forum"])

    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["stopped"] == "OSError: disk full"


def test_run_forum_skips_a_paused_forum(
    forum_running: dict[str, ForumRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["disable-site", "--site-id", "fx"]) == 0
    capsys.readouterr()

    rc = cli.main(["run-forum"])

    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["entries"] == []
    assert report["sites"] == []
    assert all(not r.prompts for r in forum_running.values())


def test_run_forum_judges_only_what_the_global_cap_admits(
    forum_running: dict[str, ForumRunner], capsys: pytest.CaptureFixture[str]
) -> None:
    # The cap cuts the Rule-B topic, so it is neither judged nor advanced.
    rc = cli.main(["run-forum", "--global-cap", "1"])

    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert [e["rule"] for e in report["entries"]] == ["A"]
    assert forum_running["haiku"].prompts == []
    assert report["polls_finalized"] == 0


def test_run_forum_dates_a_note_by_today(
    forum_running: dict[str, ForumRunner], state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["run-forum", "--today", "2026-01-02"])

    assert rc == 0
    (written,) = (state_dir / "vault" / "Feeds").glob("*.md")
    assert "added_date: 2026-01-02" in written.read_text()


def test_run_forum_stamps_a_today_the_note_can_hold(
    forum_running: dict[str, ForumRunner], state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["run-forum", "--today", "20260719"])

    assert rc == 0
    (written,) = (state_dir / "vault" / "Feeds").glob("*.md")
    assert "added_date: 2026-07-19" in written.read_text()


def test_run_forum_without_a_vault_judges_nothing(
    forum_running: dict[str, ForumRunner],
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(state_dir / "typo-vault"))

    rc = cli.main(["run-forum"])

    assert rc == 1
    assert "absent" in capsys.readouterr().err
    assert all(not r.prompts for r in forum_running.values())
    assert not _gathered_anything()


def test_run_forum_without_criteria_judges_nothing(
    forum_running: dict[str, ForumRunner],
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Judged with no criteria, a drop would be recorded for good.
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(state_dir / "absent.md"))

    rc = cli.main(["run-forum"])

    assert rc == 1
    assert "no selection criteria" in capsys.readouterr().err
    assert all(not r.prompts for r in forum_running.values())
    assert not _gathered_anything()


# --- run-scheduled ------------------------------------------------------------


def test_run_scheduled_runs_both_passes_and_prints_nothing_when_nothing_needs_a_human(
    running: FakeRunner, state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["run-scheduled"])

    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == ""
    assert _kept(FIRST) == 1
    # Where to look once a notification sends someone to the reports.
    logs = sorted((state_dir / "logs").glob("run-*.json"))
    assert [p.name.split("-1")[0] for p in logs] == ["run-articles", "run-forum"]
    assert all(str(p) in captured.err for p in logs)


@pytest.mark.parametrize("broken", ["unset", "vault", "criteria"])
def test_run_scheduled_without_its_setup_names_the_setup_and_runs_no_pass(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    broken: str,
) -> None:
    if broken == "unset":
        monkeypatch.delenv("OBSIDIAN_VAULT_PATH")
    elif broken == "vault":
        monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(state_dir / "typo-vault"))
    else:
        monkeypatch.setenv("FEED_FILTER_SELECTION", str(state_dir / "absent.md"))

    rc = cli.main(["run-scheduled"])

    assert rc == 0
    assert capsys.readouterr().out == "setup broken — fix env or vault path\n"
    assert running.prompts == []
    assert not _gathered_anything()


def test_run_scheduled_names_a_stopped_article_pass(
    running: FakeRunner, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("feed_filter.article_run.write_feed_note", refuse)

    rc = cli.main(["run-scheduled"])

    assert rc == 0
    assert capsys.readouterr().out == "run-articles failed — entries left unwritten\n"


def test_run_scheduled_names_a_stopped_forum_pass(
    forum_running: dict[str, ForumRunner],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("feed_filter.forum_run.write_feed_note", refuse)

    rc = cli.main(["run-scheduled"])

    assert rc == 0
    assert capsys.readouterr().out == "run-forum failed — candidates left unwritten\n"


def test_run_scheduled_runs_the_forum_pass_after_an_article_pass_that_crashed(
    forum_running: dict[str, ForumRunner],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A bug in one pass is not a reason to leave the other's candidates for later.
    def crash() -> httpx.Client:
        raise RuntimeError("bug")

    real_build_client = cli.build_client
    calls = iter([crash, real_build_client])
    monkeypatch.setattr(cli, "build_client", lambda: next(calls)())

    rc = cli.main(["run-scheduled"])

    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == "run-articles failed — entries left unwritten\n"
    assert "RuntimeError: bug" in captured.err
    with contextlib.closing(open_db(db_path())) as conn:
        assert forum_store.op_interest_kept(conn, "fx", 1) == 1


def test_run_scheduled_carries_on_when_a_pass_wrote_something_else_to_stdout(
    forum_running: dict[str, ForumRunner],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real_load_sites = cli.load_sites
    calls: list[int] = []

    def noisy(path: Path) -> Any:
        if not calls:
            print("stray non-JSON line")
        calls.append(1)
        return real_load_sites(path)

    monkeypatch.setattr(cli, "load_sites", noisy)

    rc = cli.main(["run-scheduled"])

    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == "run-articles failed — entries left unwritten\n"
    with contextlib.closing(open_db(db_path())) as conn:
        assert forum_store.op_interest_kept(conn, "fx", 1) == 1


def test_run_scheduled_with_an_unreadable_criteria_file_names_the_setup_and_runs_no_pass(
    running: FakeRunner,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    criteria = state_dir / "unreadable.md"
    criteria.write_text("# criteria\n")
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))
    criteria.chmod(0o000)
    try:
        rc = cli.main(["run-scheduled"])
        out = capsys.readouterr().out
    finally:
        criteria.chmod(0o600)

    assert rc == 0
    assert out == "setup broken — fix env or vault path\n"
    assert running.prompts == []
    assert not _gathered_anything()


@pytest.fixture
def stopped_articles(running: FakeRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    """A vault that refuses every note, so each article pass stops."""

    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("feed_filter.article_run.write_feed_note", refuse)


def test_run_scheduled_tells_what_lasts_once_a_day(
    stopped_articles: None, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    line = "run-articles failed — entries left unwritten\n"
    for hours, expected in ((0, line), (1, ""), (23, line), (1, "")):
        clock.advance(hours=hours)
        assert cli.main(["run-scheduled"]) == 0
        assert capsys.readouterr().out == expected


def test_a_broken_setup_is_told_once_a_day(
    running: FakeRunner,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vault = os.environ["OBSIDIAN_VAULT_PATH"]
    lines = []
    for hours, path in ((0, "/nowhere"), (1, "/nowhere"), (23, "/nowhere"), (1, vault), (1, "/x")):
        clock.advance(hours=hours)
        monkeypatch.setenv("OBSIDIAN_VAULT_PATH", path)
        assert cli.main(["run-scheduled"]) == 0
        lines.append(capsys.readouterr().out)

    broken = "setup broken — fix env or vault path\n"
    assert lines == [broken, "", broken, "", broken]


def test_run_scheduled_tells_even_where_what_was_told_cannot_be_read(
    running: FakeRunner, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path().write_bytes(b"not a database" * 100)

    for _ in range(2):
        assert cli.main(["run-scheduled"]) == 0
        captured = capsys.readouterr()
        assert captured.out == "run-articles failed — entries left unwritten\n"
        assert "what was told" in captured.err


def _scheduled_lines(
    clock: Clock, capsys: pytest.CaptureFixture[str], disturbances: tuple[Any, ...]
) -> list[str]:
    """What ``run-scheduled`` prints on runs an hour apart, each after its disturbance."""
    lines = []
    for disturb in disturbances:
        clock.advance(hours=1)
        disturb()
        assert cli.main(["run-scheduled"]) == 0
        lines.append(capsys.readouterr().out)
    return lines


@pytest.mark.parametrize("unseen", ["fetch_failed", "locked"])
def test_run_scheduled_does_not_retell_a_note_a_run_could_not_look_at(
    running: FakeRunner,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unseen: str,
) -> None:
    repeated = VaultRepeatedKeyError({"path": "Feeds/first.md", "keys": ["title"]})
    answering = cli.build_client

    def down() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(503)))

    monkeypatch.setattr("feed_filter.fetch._sleep", lambda _s: None)

    def run(refusal: Exception, client: Any) -> None:
        def refuse(*_a: Any, **_k: Any) -> None:
            raise refusal

        monkeypatch.setattr("feed_filter.article_run.write_feed_note", refuse)
        monkeypatch.setattr(cli, "build_client", client)

    def usual() -> None:
        run(repeated, answering)

    def disturbed() -> None:
        if unseen == "locked":
            run(VaultLockedError({"path": "vault.lock"}), answering)
        else:
            run(repeated, down)

    assert _scheduled_lines(clock, capsys, (usual, disturbed, usual)) == [
        "anomaly — check the run reports\n",
        "",
        "",
    ]


def test_run_scheduled_does_not_retell_an_empty_forum_after_its_latest_feed_failed(
    running: FakeRunner,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add_site(sites_path(), SiteConfig(id="fx", name="Fx", forum_url=FORUM_URL))
    monkeypatch.setattr("feed_filter.fetch._sleep", lambda _s: None)
    latest_status = [200]

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host != "forum.example.com":
            return httpx.Response(200, content=(FIXTURES / "rss.xml").read_bytes())
        status = latest_status[0] if request.url.path == "/latest.rss" else 200
        return httpx.Response(status, content=b'<rss version="2.0"><channel/></rss>')

    monkeypatch.setattr(
        cli, "build_client", lambda: httpx.Client(transport=httpx.MockTransport(serve))
    )

    def answering() -> None:
        latest_status[0] = 200

    def failing() -> None:
        latest_status[0] = 503

    assert _scheduled_lines(clock, capsys, (answering, failing, answering)) == [
        "anomaly at fx (zero_links) — check the run reports\n",
        "",
        "",
    ]
