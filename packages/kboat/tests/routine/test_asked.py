"""What each notified finding gives: where to read what to do, and the command
that takes the thing again."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from kboat.distill.run import distil_book, distil_source
from kboat.lock import VaultLockedError, vault_lock
from kboat.routine.phase import Ended
from kboat.routine.run import run
from kboat.routine.verdict import ANOMALY, LOGIN

from .world import (
    CALL,
    COMMANDS,
    QUIET,
    Launcher,
    broken,
    capture,
    checked,
    distilled,
    ended,
    failed,
    filled,
    repo,
    stats,
)

TODAY = "2026-12-25"
ROOT = Path(__file__).resolve().parents[4]
SEE = re.compile(r'`(kboat-[a-z-]+)`(?:, "(.+)")?')
# A command this file does not settle.
ANY = "any"

QUEUE = "kboat-ingest queue"
REFRESH = "kboat-repos refresh"
DISTIL_ALL = "kboat-distill run"
BOOK = "B0ABCDEFGH"


def _check(slug: str) -> str:
    return f"kboat-notebooks check {slug}"


_BACKFILL_CHECK = _check("cccccccccccc")
_DISTILL_CHECK = _check("dddddddddddd")
_HEALTH_CHECK = _check("eeeeeeeeeeee")
_PICK_CHECK = _check("ffffffffffff")
_DISTIL = "kboat-distill source dddddddddddd"
_UNREAD = [{"path": "Notes/x.md", "error": "refused"}]
_COLLISION = {
    "path": "Repos/a.md",
    "was": "o/a",
    "now": "o/b",
    "conflict": "Repos/b.md",
    "reason": "taken",
}


def _health(outcome: str, **more: Any) -> Ended:
    return ended("notebooks", sources=[checked(outcome, **more)])


def _picked(state: str) -> Ended:
    return ended("pick", notebooks=[{"slug": "f" * 12, "state": state, "reason": "why"}])


def _reading(outcome: str, state: str | None, why: str | None = "doubted") -> Ended:
    notebook = None if state is None else {"state": state, "reason": why}
    return ended("distill", sources=[distilled(outcome, notebook=notebook)])


def _book(state: str | None) -> Ended:
    notebook = None if state is None else {"state": state, "reason": "doubted"}
    entry = distilled("not_distilled", slug=BOOK, url=None, notebook=notebook)
    return ended("distill", books=[entry])


def _backlog(**changed: int) -> Ended:
    return ended("validate", stats=stats(**changed))


# Each day, and the command each of its notified findings carries, in the log's order.
DAYS: dict[str, tuple[list[Ended], list[str | None]]] = {
    # Captures, repositories and backfills
    "capture kept": ([ended("ingest", captures=[capture("needs_human")])], [QUEUE]),
    "capture rejected": ([ended("ingest", captures=[capture("rejected")])], [None]),
    "capture unreadable": ([ended("ingest", captures=[capture("unreadable")])], [None]),
    "repository": ([ended("ingest", repos=[repo("needs_human")])], [QUEUE]),
    **{
        f"backfill {o}": ([ended("ingest", backfill=[filled(o)])], [_BACKFILL_CHECK])
        for o in ("lost", "ambiguous", "gone")
    },
    "backfill needs_human": ([ended("ingest", backfill=[filled("needs_human")])], [QUEUE]),
    # Looks into a notebook
    **{
        f"health {o}": ([_health(o)], [_HEALTH_CHECK])
        for o in ("walled", "mismatch", "ambiguous", "gone", "needs_human", "file_unusable", "lost")
    },
    "health retry of a loss": ([_health("retry", evidence={"lost": "empty"})], [_HEALTH_CHECK]),
    "health restored": ([_health("restored")], [None]),
    "health leftover": (
        [_health("retry", left=["src-1: refused"], evidence={"lost": "empty"})],
        [None, None],
    ),
    **{f"pick {s}": ([_picked(s)], [_PICK_CHECK]) for s in ("lost", "ambiguous", "gone")},
    **{
        f"distilled, notebook {s}": ([_reading("distilled", s)], [_DISTILL_CHECK])
        for s in ("lost", "ambiguous", "gone")
    },
    **{
        f"distilled, notebook {s}": ([_reading("distilled", s, "delete failed")], [None])
        for s in ("discard_failed", "discarded")
    },
    "distilled, notebook lost for no reason": (
        [_reading("distilled", "lost", None)],
        [_DISTILL_CHECK],
    ),
    # Readings
    "source": ([_reading("not_distilled", None)], [_DISTIL]),
    **{
        f"source, notebook {s}": ([_reading("not_distilled", s)], [_DISTIL, _DISTILL_CHECK])
        for s in ("lost", "ambiguous", "gone")
    },
    **{
        f"source, then health {o}": (
            [_reading("not_distilled", "gone"), _health(o, slug="d" * 12)],
            [_DISTIL, command],
        )
        for o, command in (("restored", None), ("walled", _DISTILL_CHECK))
    },
    "book": ([_book(None)], [f"kboat-distill book {BOOK}"]),
    **{
        f"book, notebook {s}": (
            [_book(s)],
            [f"kboat-distill book {BOOK}", _check(BOOK)],
        )
        for s in ("ambiguous", "gone")
    },
    # The refresh
    "refresh payload": ([ended("refresh", failed=[failed("payload")])], [REFRESH]),
    "refresh collision": ([ended("refresh", rename_collisions=[_COLLISION])], [REFRESH]),
    "refresh alike": ([ended("refresh", failed=[failed("no_such_repo")] * 2)], [REFRESH]),
    "refresh nothing": ([ended("refresh", failed=[failed("fetch")], updated=[])], [REFRESH]),
    "refresh every note": (
        [ended("refresh", failed=[failed("payload")] * 2, updated=[])],
        [REFRESH] * 4,
    ),
    "refresh unread": ([ended("refresh", anomalies=_UNREAD)], [REFRESH]),
    # A precondition
    "doctor check": (
        [
            ended(
                "doctor",
                1,
                checks=[
                    {"name": "vault", "status": "ok", "detail": "there", "paths": []},
                    {"name": "root", "status": "failed", "detail": "absent", "paths": []},
                ],
            )
        ],
        ["kboat-doctor"],
    ),
    # What could not be read, and a phase that stopped
    "ingest unread": ([ended("ingest", anomalies=_UNREAD)], [QUEUE]),
    "distill unread": (
        [ended("distill", lifecycle={"counts": {}, "anomalies": _UNREAD, "ambiguous": []})],
        [COMMANDS["distill"]],
    ),
    "pick unread": ([ended("pick", anomalies=_UNREAD)], [COMMANDS["pick"]]),
    "pick's write unread": (
        [ended("pick", written=QUIET["pick"]["written"] | {"anomalies": _UNREAD})],
        [COMMANDS["pick"]],
    ),
    "health unread": ([ended("notebooks", anomalies=_UNREAD)], [COMMANDS["notebooks"]]),
    "distill stopped": ([ended("distill", 1, stopped="no base")], [COMMANDS["distill"]]),
    "pick stopped": ([ended("pick", 1, stopped="no input")], [COMMANDS["pick"]]),
    "pick not written": (
        [ended("pick", 1, written={"status": "lock_unavailable", "error": "e"})],
        [COMMANDS["pick"]],
    ),
    "pick of a note that is gone": (
        [
            ended(
                "pick",
                picks=[{"slug": "f" * 12, "title": "Picked", "reason": "short"}],
                written=QUIET["pick"]["written"] | {"missing": ["f" * 12]},
            )
        ],
        [COMMANDS["pick"]],
    ),
    "health stopped": (
        [ended("notebooks", 1, stopped="no notebook listed")],
        [COMMANDS["notebooks"]],
    ),
    # A phase that did not run its course, or said what cannot be read
    **{f"{p} broke": ([broken(p)], [LOGIN if p == "auth" else COMMANDS[p]]) for p in QUIET},
    "validate exit": ([ended("validate", 1)], [COMMANDS["validate"]]),
    "ingest of another shape": ([ended("ingest", captures=[{"what": "this"}])], [QUEUE]),
    "refresh of another shape": ([ended("refresh", failed=[{"what": "this"}])], [REFRESH]),
    # What no one phase tells
    "backlog blocked": ([_backlog(blocked_oldest_age_days=30)], [None]),
    "backlog summaries": ([_backlog(stalled_summaries=1)], [QUEUE]),
    "backlog repositories": ([_backlog(unrefreshed_repo_oldest_age_days=7)], [REFRESH]),
    "backlog queue": ([_backlog(queued_oldest_age_days=7)], [QUEUE]),
    "backlog ripe sources": ([_backlog(ripe_undistilled=1)], [DISTIL_ALL]),
    "backlog ripe books": ([_backlog(ripe_undistilled_kindles=1)], [DISTIL_ALL]),
    "model calls": (
        [ended("ingest", captures=[capture("retry", calls=[{**CALL, "error": "overloaded"}])])],
        [QUEUE],
    ),
    "model calls of two phases": (
        [
            ended("ingest", captures=[capture("retry", calls=[{**CALL, "error": "overloaded"}])]),
            ended(
                "pick",
                1,
                stopped="not judged",
                calls=[{**CALL, "error": "overloaded"}],
                written=None,
            ),
        ],
        [QUEUE, COMMANDS["pick"]],
    ),
    # Told, whether or not a command takes them again
    "unindexed": ([ended("distill", unindexed=["A note"])], [ANY]),
    "dismissed notebook lost": (
        [
            ended(
                "distill",
                discards=[{"slug": "f" * 12, "title": "T", "state": "lost", "reason": "why"}],
            )
        ],
        [ANY],
    ),
}


@pytest.fixture(autouse=True)
def _logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))


def _found(tmp_path: Path, *ends: Ended) -> list[dict[str, Any]]:
    """The findings on the log of a day that ended so."""
    vault = tmp_path / "vault"
    (vault / "Reviews").mkdir(parents=True)
    run(vault, TODAY, Launcher(*ends), retry_s=0)
    [log] = (tmp_path / "logs").glob("routine-*.json")
    return json.loads(log.read_text(encoding="utf-8"))["findings"]


def _asked(tmp_path: Path, *ends: Ended) -> list[dict[str, Any]]:
    return [f for f in _found(tmp_path, *ends) if f["notify"]]


def _see(finding: dict[str, Any]) -> tuple[str, str | None]:
    named = SEE.fullmatch(finding["see"])
    assert named is not None, finding
    return named[1], named[2]


def _headings(skill: str) -> set[str]:
    return {
        line.lstrip("#").strip()
        for path in (ROOT / "skills" / skill).rglob("*.md")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    }


@pytest.mark.parametrize("day", DAYS)
def test_each_finding_says_where_to_read_what_to_do_and_what_takes_it_again(
    tmp_path: Path, day: str
) -> None:
    ends, commands = DAYS[day]
    asked = _asked(tmp_path, *ends)
    assert len(asked) == len(commands)
    got = [a["command"] if c != ANY else ANY for a, c in zip(asked, commands, strict=True)]
    assert got == commands
    for finding in asked:
        skill, section = _see(finding)
        assert (ROOT / "skills" / skill / "SKILL.md").is_file(), finding
        if section is not None:
            assert section in _headings(skill), finding


_A_CHECK = ("kboat-notes", "How a check ends")
_AN_INGEST = ("kboat-notes", "How an ingest ends")


@pytest.mark.parametrize(
    ("day", "see"),
    [
        ("backlog blocked", ("kboat-rescue", None)),
        ("backlog queue", ("kboat-ingest", None)),
        ("backlog repositories", ("kboat-repos", None)),
        ("backlog ripe sources", ("kboat-distill", None)),
        ("backlog ripe books", ("kboat-distill", None)),
        ("health walled", _A_CHECK),
        ("health restored", _A_CHECK),
        ("pick lost", _A_CHECK),
        ("distilled, notebook gone", _A_CHECK),
        ("backfill gone", _A_CHECK),
        ("capture kept", _AN_INGEST),
        ("capture rejected", _AN_INGEST),
    ],
)
def test_the_reading_named_is_the_one_for_the_finding(
    tmp_path: Path, day: str, see: tuple[str, str | None]
) -> None:
    [finding] = _asked(tmp_path, *DAYS[day][0])
    skill, section = _see(finding)
    assert skill == see[0]
    # None leaves the section open.
    if see[1] is not None:
        assert section == see[1]


# What a finding says


@pytest.mark.parametrize(
    ("end", "parts"),
    [
        (
            ended("distill", sources=[distilled("not_distilled", title="On moss", reason="torn")]),
            ("On moss", "torn"),
        ),
        (
            ended("ingest", captures=[capture("needs_human", reason="torn")]),
            ("https://example.com/a", "torn"),
        ),
        (
            ended("ingest", captures=[capture("needs_human", url=None, reason="torn")]),
            ("Queue/a.md", "torn"),
        ),
        (
            ended("ingest", captures=[capture("retry", calls=[{**CALL, "error": "overloaded"}])]),
            ("model calls", "overloaded"),
        ),
        (ended("distill", 1, stopped="no base"), ("nothing was distilled", "no base")),
        (ended("distill", unindexed=["On moss"]), ("not indexed", "On moss")),
        (
            ended("notebooks", 1, stopped="no notebook listed"),
            ("no notebook was looked into: no notebook listed",),
        ),
        (
            ended("pick", 1, written={"status": "lock_unavailable", "error": "no directory"}),
            ("lock_unavailable", "no directory"),
        ),
        (
            ended("refresh", failed=[failed("payload")]),
            ("o/r", "Repos/x.md", "payload", "it broke"),
        ),
        (broken("auth", stderr="token expired"), ("no report", "token expired")),
        (
            ended(
                "doctor",
                1,
                checks=[
                    {
                        "name": "evicted_files",
                        "status": "failed",
                        "detail": "not on disk",
                        "paths": ["/v/a.md", "/v/b.md"],
                    }
                ],
            ),
            ("evicted_files", "not on disk", "/v/a.md", "/v/b.md"),
        ),
        (_backlog(blocked_oldest_age_days=41), ("blocked_oldest_age_days is 41", "limit of 30")),
        (_backlog(stalled_summaries=3), ("stalled_summaries is 3", "limit of 1")),
    ],
)
def test_a_finding_s_text_names_what_it_is_about_and_why(
    tmp_path: Path, end: Ended, parts: tuple[str, ...]
) -> None:
    [finding] = _asked(tmp_path, end)
    assert [part for part in parts if part not in finding["text"]] == []


def test_an_entry_with_no_reason_is_told_without_one(tmp_path: Path) -> None:
    [finding] = _asked(tmp_path, ended("ingest", captures=[capture("needs_human", reason=None)]))
    assert "None" not in finding["text"]


def test_a_refresh_that_updated_nothing_and_met_only_anomalies_says_so(tmp_path: Path) -> None:
    asked = _asked(tmp_path, ended("refresh", anomalies=_UNREAD, updated=[]))
    assert "no note was refreshed" in [f["text"] for f in asked]


def test_dispositions_that_contradict_are_told_and_notify_no_line(tmp_path: Path) -> None:
    entry = {"slug": "123456789abc", "title": "Both ticked"}
    lifecycle = {"counts": {}, "anomalies": [], "ambiguous": [entry]}
    vault = tmp_path / "vault"
    (vault / "Reviews").mkdir(parents=True)
    launcher = Launcher(ended("distill", lifecycle=lifecycle))
    assert run(vault, TODAY, launcher, wait_s=0, retry_s=0) is None
    [log] = (tmp_path / "logs").glob("routine-*.json")
    [finding] = json.loads(log.read_text(encoding="utf-8"))["findings"]
    assert not finding["notify"]
    assert "Both ticked" in finding["text"]


def test_a_write_that_failed_is_not_told_as_a_read(tmp_path: Path) -> None:
    error = "filed_date write failed: refused"
    anomalies = [{"path": "Sources/a.md", "error": error}]
    lifecycle = {"counts": {}, "anomalies": anomalies, "ambiguous": []}
    [finding] = _asked(tmp_path, ended("distill", lifecycle=lifecycle))
    assert "Sources/a.md" in finding["text"]
    assert error in finding["text"]
    assert "could not be read" not in finding["text"]


def test_a_stopped_pick_s_failed_calls_alone_notify_a_line(tmp_path: Path) -> None:
    # A pick not judged is quiet by itself, and its calls stand on the report, under no entry.
    pick = ended(
        "pick",
        1,
        stopped="the shortlist was not judged: overloaded",
        calls=[{**CALL, "error": "overloaded"}],
        written=None,
    )
    vault = tmp_path / "vault"
    (vault / "Reviews").mkdir(parents=True)
    assert run(vault, TODAY, Launcher(pick), wait_s=0, retry_s=0) == ANOMALY


def test_a_capture_to_be_retried_is_taken_again_by_the_queue(tmp_path: Path) -> None:
    [finding] = _found(tmp_path, ended("ingest", captures=[capture("retry")]))
    assert (finding["notify"], finding["command"]) == (False, QUEUE)


def test_each_source_a_restore_could_not_take_out_is_named(tmp_path: Path) -> None:
    left = ["src-left-1: not deleted: refused", "src-left-2: still listed after its deletion"]
    asked = _asked(tmp_path, ended("notebooks", sources=[checked("retry", left=left)]))
    assert [each for each in left if not any(each in f["text"] for f in asked)] == []


def test_a_pick_of_a_note_that_is_gone_is_named_by_its_slug(tmp_path: Path) -> None:
    [finding] = _asked(tmp_path, *DAYS["pick of a note that is gone"][0])
    assert "ffffffffffff" in finding["text"]


def test_a_phase_with_no_report_is_told_with_more_than_the_last_line_it_wrote(
    tmp_path: Path,
) -> None:
    stderr = (
        "Unexpected error: Storage file not found: /x/storage_state.json\n"
        "Run 'notebooklm login' to authenticate first.\n"
        "This may be a bug. Please report at https://example.com/issues\n"
    )
    [finding] = _asked(tmp_path, broken("auth", exit_code=2, stderr=stderr))
    assert "Storage file not found" in finding["text"]
    assert "Please report at" in finding["text"]


@pytest.mark.parametrize("action", ["create", "append"])
def test_a_concept_note_that_was_not_made_is_told_with_why(tmp_path: Path, action: str) -> None:
    not_made = [{"title": "Some concept", "action": action, "why": "OSError: no space left"}]
    reading = distilled("left_ripe", reason="not every claim was written", not_made=not_made)
    [finding] = _asked(tmp_path, ended("distill", sources=[reading]))
    assert "Some concept: OSError: no space left" in finding["text"]


def test_a_provenance_line_that_was_not_written_is_told_and_not_notified(tmp_path: Path) -> None:
    not_made = [{"title": "Some concept", "action": "provenance", "why": "refused"}]
    [finding] = _found(
        tmp_path, ended("distill", sources=[distilled("distilled", not_made=not_made)])
    )
    assert "Some concept" in finding["text"]
    assert not finding["notify"]


def test_only_a_provenance_line_not_made_is_told_apart_from_its_reading(tmp_path: Path) -> None:
    not_made = [
        {"title": "Some concept", "action": "append", "why": "no space left"},
        {"title": "Other concept", "action": "provenance", "why": "refused"},
    ]
    reading = distilled("left_ripe", not_made=not_made)
    found = _found(tmp_path, ended("distill", sources=[reading]))
    assert [f["notify"] for f in found] == [True, False]
    own, line = (f["text"] for f in found)
    assert "Some concept: no space left" in own
    assert "Other concept" not in own
    assert "Other concept" in line
    assert "Some concept" not in line


def test_a_note_the_pick_could_not_read_both_times_is_told_once(tmp_path: Path) -> None:
    # The pick reads `Sources/` again as it writes, and meets an unreadable note again there.
    unread = {"path": "Sources/a.md", "error": "mangled"}
    unwritten = {"path": "Sources/b.md", "error": "picked write failed: refused"}
    written = QUIET["pick"]["written"] | {"anomalies": [unread, unwritten]}
    asked = _asked(tmp_path, ended("pick", anomalies=[unread], written=written))
    assert [f["text"].split(":")[0] for f in asked] == ["Sources/a.md", "Sources/b.md"]


@pytest.mark.parametrize("notebooklm", [None, "NotebookLM could not be opened: no login"])
def test_a_body_the_pick_could_not_read_is_told_with_why_and_not_notified(
    tmp_path: Path, notebooklm: str | None
) -> None:
    reads = [
        {"slug": "123456789abc", "outcome": "read", "why": None},
        {"slug": "abcdef012345", "outcome": "no_body", "why": "the text holds no body"},
        # One not judged, of which `stopped` tells.
        {"slug": "fedcba987654", "outcome": "not_read", "why": None},
    ]
    found = _found(tmp_path, ended("pick", reads=reads, notebooklm=notebooklm))
    assert [f["notify"] for f in found] == [False] * len(found)
    told = " ".join(f["text"] for f in found)
    assert ("abcdef012345" in told, "the text holds no body" in told) == (True, True)
    assert "123456789abc" not in told
    assert "fedcba987654" not in told
    assert (notebooklm or "") in told


@pytest.mark.parametrize(
    ("state", "reason", "told"),
    [
        ("discard_failed", "the delete was refused", True),
        ("discarded", "the id was not cleared", True),
        ("discarded", None, False),
    ],
)
def test_a_dismissed_notebook_is_told_only_with_a_reason_and_not_notified(
    tmp_path: Path, state: str, reason: str | None, told: bool
) -> None:
    discard = {"slug": "123456789abc", "title": "Dismissed", "state": state, "reason": reason}
    found = _found(tmp_path, ended("distill", discards=[discard]))
    assert [f["notify"] for f in found] == ([False] if told else [])
    assert all("123456789abc" in f["text"] and str(reason) in f["text"] for f in found)


# A notebook the health phase of the same run went on to look into

# The slug each earlier phase reports a lost notebook under.
_DOUBTED = {"ingest": "cccccccccccc", "distill": "dddddddddddd", "pick": "ffffffffffff"}


def _lost_in(phase: str) -> Ended:
    """`phase` ending with a notebook it found lost."""
    return {
        "ingest": ended("ingest", backfill=[filled("lost")]),
        "distill": _reading("not_distilled", "lost"),
        "pick": _picked("lost"),
    }[phase]


@pytest.mark.parametrize("phase", _DOUBTED)
def test_a_notebook_the_health_phase_restored_is_left_to_its_finding_alone(
    tmp_path: Path, phase: str
) -> None:
    looked = _health("restored", slug=_DOUBTED[phase], evidence={"lost": "empty"})
    asked = _asked(tmp_path, _lost_in(phase), looked)
    # A distillation's own ending is no finding about the notebook, so it stays.
    assert [f["phase"] for f in asked] == [
        *(["distill"] if phase == "distill" else []),
        "notebooks",
    ]
    assert _check(_DOUBTED[phase]) not in [f["command"] for f in asked]


@pytest.mark.parametrize("health", ["no entry", "broken", "retry"])
@pytest.mark.parametrize("phase", _DOUBTED)
def test_a_lost_notebook_the_health_phase_did_not_settle_keeps_its_finding(
    tmp_path: Path, phase: str, health: str
) -> None:
    slug = _DOUBTED[phase]
    after = {
        "no entry": ended("notebooks"),
        "broken": broken("notebooks"),
        "retry": _health("retry", slug=slug),
    }[health]
    asked = _asked(tmp_path, _lost_in(phase), after)
    [kept] = [f for f in asked if f["command"] == _check(slug)]
    assert kept["phase"] == phase
    assert "doubted" in kept["text"] or "why" in kept["text"]


@pytest.mark.parametrize("phase", _DOUBTED)
def test_nothing_is_offered_for_a_source_a_restore_left_something_in(
    tmp_path: Path, phase: str
) -> None:
    # A later look would take what was left for the original, and hide the loss.
    after = _health(
        "retry", slug=_DOUBTED[phase], left=["src-1: refused"], evidence={"lost": "empty"}
    )
    asked = _asked(tmp_path, _lost_in(phase), after)
    assert {f["phase"] for f in asked} == {phase, "notebooks"}
    assert [f["command"] for f in asked if f["command"] is not None] == []


def test_a_notebook_the_pick_gave_no_reason_for_is_told_with_nothing_after_its_state(
    tmp_path: Path,
) -> None:
    entry = {"slug": "f" * 12, "state": "lost", "reason": ""}
    [finding] = _asked(tmp_path, ended("pick", notebooks=[entry]))
    assert finding["text"].endswith("lost")


def test_a_backfill_that_could_not_write_is_not_settled_by_a_healthy_notebook(
    tmp_path: Path,
) -> None:
    unwritten = ended("ingest", backfill=[filled("needs_human")])
    [finding] = _asked(tmp_path, unwritten, _health("healthy", slug="cccccccccccc"))
    assert "why needs_human" in finding["text"]


# A distillation kept from the vault or the knowledge base by another program


@pytest.mark.parametrize("kind", ["sources", "books"])
@pytest.mark.parametrize(
    ("reason", "notified"),
    [
        (f"the vault was not written: {VaultLockedError({'pid': 1, 'path': '/x'})}", False),
        ("the vault was not written: Sources/x.md changed while it was judged", True),
    ],
)
def test_a_distillation_is_quiet_only_where_a_held_vault_stopped_it(
    tmp_path: Path, kind: str, reason: str, notified: bool
) -> None:
    entry = distilled("not_distilled", reason=reason, notebook=None)
    [finding] = _found(tmp_path, ended("distill", 0, **{kind: [entry]}))
    assert (finding["notify"], reason in finding["text"]) == (notified, True)


@pytest.mark.usefixtures("brief_lock_wait")
@pytest.mark.parametrize("kind", ["sources", "books"])
def test_a_reading_refused_beside_another_distillation_is_told_and_not_notified(
    tmp_path: Path, kind: str
) -> None:
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    # The refusal comes before any of these is read.
    unused: Any = None
    given: dict[str, Any] = {
        "vault": tmp_path,
        "knowledge": knowledge,
        "today": TODAY,
        "judging": unused,
        "doubting": unused,
    }
    with vault_lock(knowledge):
        if kind == "books":
            report = distil_book(BOOK, **given)
        else:
            report = distil_source("d" * 12, **given, checking=unused, open_nblm=unused)
    assert report["outcome"] == "not_distilled"
    [finding] = _found(tmp_path, ended("distill", 0, **{kind: [report]}))
    assert not finding["notify"]


# A source a restore left something in, and the health phase's own command

_OVERLOADED = [{**CALL, "error": "overloaded"}]
_STOPPED = "no notebook listed"
# What else the health phase reports, and how the finding about it reads.
_HEALTH_OF_ITS_OWN: dict[str, tuple[dict[str, Any], str]] = {
    "model calls": ({}, "model calls"),
    "anomaly": ({"anomalies": _UNREAD}, _UNREAD[0]["path"]),
    "stopped": ({"stopped": _STOPPED}, _STOPPED),
}


@pytest.mark.parametrize("left", [[], ["src-1: refused"]], ids=["nothing left", "left"])
@pytest.mark.parametrize("case", _HEALTH_OF_ITS_OWN)
def test_the_health_phase_is_offered_again_only_where_no_restore_left_anything(
    tmp_path: Path, case: str, left: list[str]
) -> None:
    # Running it again would take what was left for the original, and hide the loss.
    changed, part = _HEALTH_OF_ITS_OWN[case]
    calls = _OVERLOADED if case == "model calls" else []
    # What was left stands on another source than the one that made the calls.
    sources = [checked("retry", calls=calls), checked("retry", slug="a" * 12, left=left)]
    health = ended("notebooks", int(case == "stopped"), sources=sources, **changed)

    found = _found(tmp_path, health)

    [finding] = [f for f in found if part in f["text"]]
    if left:
        assert [f["text"] for f in found if f["command"] == health.command] == []
    else:
        assert finding["command"] == health.command
