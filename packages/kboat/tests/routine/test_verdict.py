"""What each phase's end asks of a person, and whether it is notified."""

import re
import shlex
from typing import Any

import pytest

from kboat.routine.order import stops
from kboat.routine.phase import Ended
from kboat.routine.verdict import calls_failed, judge, judge_backlog
from kboat.studio.phase import Outcome as Quizzed

from .world import (
    CALL,
    LOCKED,
    QUIET,
    broken,
    capture,
    checked,
    distilled,
    ended,
    failed,
    filled,
    quizzed,
    repo,
    stats,
)

FAILED_CALL = {**CALL, "error": "overloaded"}


def _notified(end: Ended) -> bool:
    return any(f.notify for f in judge(end))


@pytest.mark.parametrize("phase", QUIET)
def test_a_phase_with_nothing_to_do_is_quiet(phase: str) -> None:
    assert judge(ended(phase)) == []


@pytest.mark.parametrize("phase", QUIET)
def test_a_phase_that_gave_no_report_is_notified(phase: str) -> None:
    [found] = judge(broken(phase))
    assert found.notify
    assert "it broke" in found.text


@pytest.mark.parametrize("phase", [p for p in QUIET if p != "auth"])
def test_a_phase_that_exits_0_with_no_report_is_notified(phase: str) -> None:
    assert _notified(broken(phase, 0, stderr=""))


@pytest.mark.parametrize("phase", QUIET)
def test_a_phase_cut_off_is_notified(phase: str) -> None:
    cut = Ended(phase, "x", None, None, "", "cut off after 60 s", 60.0)
    [found] = judge(cut)
    assert (found.notify, found.text) == (True, "cut off after 60 s")


@pytest.mark.parametrize("phase", [p for p in QUIET if p != "auth"])
def test_a_nonzero_exit_its_report_does_not_explain_is_notified(phase: str) -> None:
    assert _notified(ended(phase, 1))


@pytest.mark.parametrize("phase", ["refresh", "distill"])
def test_a_phase_refused_a_held_vault_is_left_to_the_next_run(phase: str) -> None:
    refused = Ended(phase, "x", 1, dict(LOCKED), "vault is locked by pid 1", None, 1.0)
    [found] = judge(refused)
    assert not found.notify
    assert not stops(refused)


_CAPTURE_TOLD = ("rejected", "unreadable", "needs_human", "unheard_of")


@pytest.mark.parametrize(
    ("end", "notified"),
    [
        *(
            (ended("ingest", captures=[capture(outcome)]), outcome in _CAPTURE_TOLD)
            for outcome in (
                *("ingested", "already_ingested", "already_blocked", "already_dismissed"),
                *("already_distilled", "blocked", "rejected", "unreadable", "retry"),
                *("needs_human", "unheard_of"),
            )
        ),
        *(
            (ended("ingest", repos=[repo(outcome)]), outcome in ("needs_human", "unheard_of"))
            for outcome in (
                *("created", "updated", "not_a_repository", "retry", "needs_human", "unheard_of"),
            )
        ),
        *(
            (ended("ingest", backfill=[filled(outcome)]), outcome not in ("filled", "retry"))
            for outcome in (
                *("filled", "retry", "lost", "ambiguous", "gone", "needs_human", "unheard_of"),
            )
        ),
        (ended("ingest", 1, anomalies=[{"path": "Queue", "error": "absent"}]), True),
        (ended("ingest", anomalies=[{"path": "Sources/x.md", "error": "mangled"}]), True),
        *(
            (ended("refresh", failed=[failed(reason)]), reason in ("payload", "unheard_of"))
            for reason in (
                *("fetch", "no_such_repo", "vault", "note", "write", "payload", "unheard_of"),
            )
        ),
        # One cause behind several notes, and one no later run clears.
        *(
            (ended("refresh", failed=[failed(reason)] * 2), reason in ("no_such_repo", "note"))
            for reason in ("fetch", "vault", "write", "no_such_repo", "note")
        ),
        (ended("refresh", failed=[failed("fetch")], updated=[]), True),
        (ended("refresh", updated=[]), False),
        (ended("refresh", anomalies=[{"path": "Repos/x.md", "error": "mangled"}]), True),
        *(
            (ended("distill", sources=[distilled(o)]), o != "distilled")
            for o in ("distilled", "awaiting_quiz", "left_ripe", "not_distilled", "unheard_of")
        ),
        (ended("distill", books=[distilled("not_distilled")]), True),
        *(
            (
                ended("distill", sources=[distilled("distilled", notebook={**_nb, "reason": "w"})]),
                told,
            )
            for _nb, told in (
                ({"state": "retained"}, False),
                ({"state": "discard_failed"}, True),
                ({"state": "discarded"}, True),
                ({"state": "lost"}, True),
            )
        ),
        (ended("distill", 1, stopped="the base could not be read"), True),
        (ended("distill", unindexed=["A note"]), True),
        (
            ended(
                "distill",
                lifecycle={
                    "counts": {},
                    "anomalies": [{"path": "p", "error": "e"}],
                    "ambiguous": [],
                },
            ),
            True,
        ),
        *(
            (
                ended(
                    "distill",
                    discards=[{"slug": "f" * 12, "title": "T", "state": state, "reason": "why"}],
                ),
                state == "lost",
            )
            # The next run takes a dismissed source's notebook again.
            for state in ("discarded", "retained", "discard_failed", "lost")
        ),
        # A state this code does not know is told, though no reason came with it.
        (
            ended(
                "distill",
                discards=[{"slug": "f" * 12, "title": "T", "state": "lost", "reason": None}],
            ),
            True,
        ),
        (ended("pick", 1, stopped="a required input could not be read"), True),
        (
            ended(
                "pick",
                1,
                stopped="the shortlist was not judged: overloaded",
                calls=[CALL, FAILED_CALL],
                written=None,
            ),
            False,
        ),
        (ended("pick", 1, written=dict(LOCKED)), False),
        (
            ended(
                "pick",
                1,
                written={"status": "lock_unavailable", "error": "cannot take the vault lock: x"},
            ),
            True,
        ),
        (ended("pick", notebooklm="no login"), False),
        *(
            (
                ended("pick", reads=[{"slug": "f" * 12, "outcome": outcome, "why": why}]),
                outcome == "a_new_outcome",
            )
            for outcome, why in (
                ("read", None),
                ("no_body", "why"),
                ("not_read", None),
                ("a_new_outcome", "why"),
            )
        ),
        # A quiet finding beside it does not explain the exit.
        (ended("ingest", 1, captures=[capture("retry")]), True),
        (ended("pick", notebooks=[{"slug": "f" * 12, "state": "lost", "reason": "why"}]), True),
        *(
            (ended("notebooks", sources=[checked(outcome)]), outcome not in ("healthy", "retry"))
            for outcome in (
                *("healthy", "retry", "restored", "walled", "file_unusable", "mismatch"),
                *("ambiguous", "gone", "needs_human", "unheard_of"),
            )
        ),
        # The original was found gone, though the restore is the next run's.
        (ended("notebooks", sources=[checked("retry", evidence={"lost": "empty"})]), True),
        (ended("notebooks", 1, stopped="the account lists no notebook the vault names"), True),
        (ended("notebooks", unreferenced=[{"id": "nb", "title": "By hand"}]), False),
        (ended("validate", violations=[{"path": "p", "field": "f", "code": "bad_enum"}]), False),
        (
            ended(
                "doctor",
                checks=[{"name": "evicted_files", "status": "warning", "detail": "d", "paths": []}],
            ),
            False,
        ),
        (
            ended(
                "doctor",
                1,
                checks=[{"name": "root", "status": "failed", "detail": "absent", "paths": []}],
            ),
            True,
        ),
    ],
)
def test_all_but_the_ends_named_as_quiet_are_notified(end: Ended, notified: bool) -> None:
    assert _notified(end) is notified


def test_a_rename_blocked_by_a_note_this_run_moved_away_is_quiet() -> None:
    collision = {
        "path": "Repos/a.md",
        "was": "o/a",
        "now": "o/b",
        "conflict": "Repos/b.md",
        "reason": "taken",
    }
    moved = {"from": "Repos/b.md", "to": "Repos/c.md", "was": "o/b", "now": "o/c"}
    stayed = {**moved, "to": "Repos/b.md"}
    assert _notified(ended("refresh", rename_collisions=[collision]))
    assert not _notified(ended("refresh", rename_collisions=[collision], adopted=[moved]))
    assert _notified(ended("refresh", rename_collisions=[collision], adopted=[stayed]))
    other = {**collision, "reason": "unheard_of"}
    assert _notified(ended("refresh", rename_collisions=[other], adopted=[moved]))


@pytest.mark.parametrize(
    ("end", "stopped"),
    [
        (broken("doctor"), True),
        (ended("doctor", 1), True),
        (ended("doctor"), False),
        (broken("auth"), True),
        (broken("ingest"), False),
        (broken("refresh", stderr="vault lock unavailable: cannot take the vault lock: no directory"), True),
        (
            ended(
                "ingest",
                captures=[capture("needs_human", reason="[Errno 2] cannot take the vault lock: x")],
            ),
            True,
        ),
        (
            ended(
                "ingest",
                repos=[repo("needs_human", reason="the note was not written: cannot take the "
                "vault lock: x")],
            ),
            True,
        ),
        # A page's own words are no word of the lock.
        (
            ended("ingest", captures=[capture("blocked", reason="cannot take the vault lock")]),
            False,
        ),
        (ended("pick", 1, written={"status": "lock_unavailable", "error": "cannot take the vault lock: x"}), True),
        (ended("pick", 1, written=dict(LOCKED)), False),
    ],
)  # fmt: skip
def test_what_no_later_phase_can_work_without_ends_the_run(end: Ended, stopped: bool) -> None:
    assert stops(end) is stopped


@pytest.mark.parametrize(
    ("changed", "distill", "notified"),
    [
        ({}, ended("distill"), False),
        ({"blocked_oldest_age_days": 29}, ended("distill"), False),
        ({"blocked_oldest_age_days": 30}, ended("distill"), True),
        ({"stalled_summaries": 1}, ended("distill"), True),
        ({"unrefreshed_repo_oldest_age_days": 6}, ended("distill"), False),
        ({"unrefreshed_repo_oldest_age_days": 7}, ended("distill"), True),
        ({"queued_oldest_age_days": 6}, ended("distill"), False),
        ({"queued_oldest_age_days": 7}, ended("distill"), True),
        ({"ripe_undistilled": 1}, ended("distill"), True),
        ({"ripe_undistilled": 1}, ended("distill", sources=[distilled("left_ripe")]), False),
        ({"ripe_undistilled": 2}, ended("distill", sources=[distilled("left_ripe")]), True),
        # A reading distilled is ripe no more, so it accounts for none of those that are.
        ({"ripe_undistilled": 1}, ended("distill", sources=[distilled("distilled")]), True),
        ({"ripe_undistilled_kindles": 1}, ended("distill"), True),
        ({"ripe_undistilled_kindles": 1}, ended("distill", books=[distilled("left_ripe")]), False),
        # The phase that did not run its course has said so itself.
        ({"ripe_undistilled": 1}, broken("distill"), False),
        ({"ripe_undistilled": 1}, None, False),
        ({"ripe_undistilled": 1}, ended("distill", 1, stopped="no base"), False),
        ({"ripe_undistilled": 1}, Ended("distill", "x", 1, dict(LOCKED), "", None, 1.0), False),
    ],
)
def test_a_backlog_that_no_longer_moves_is_notified(
    changed: dict[str, Any], distill: Ended | None, notified: bool
) -> None:
    found = judge_backlog(ended("validate", stats=stats(**changed)), distill)
    assert bool(found) is notified
    assert all(f.notify for f in found)


def test_a_run_whose_every_model_call_failed_is_notified() -> None:
    failing = ended("ingest", captures=[capture("retry", calls=[FAILED_CALL])])
    working = ended("distill", sources=[distilled("distilled")])
    assert [f.notify for f in calls_failed([failing])] == [True]
    assert calls_failed([failing, working]) == []
    assert calls_failed([working, failing]) == []
    assert calls_failed([ended("ingest")]) == []


def test_each_phase_whose_calls_all_failed_is_told_with_its_own_command() -> None:
    timed_out = {**CALL, "error": "timed out"}
    ingest = ended(
        "ingest", captures=[capture("retry", calls=[FAILED_CALL, FAILED_CALL, timed_out])]
    )
    pick = ended("pick", 1, stopped="not judged", calls=[timed_out, FAILED_CALL], written=None)
    found = calls_failed([ingest, ended("refresh"), pick])
    assert [(f.notify, f.command) for f in found] == [
        (True, ingest.command),
        (True, pick.command),
    ]
    told = [("ingest", "3", "timed out"), ("pick", "2", "overloaded")]
    for finding, (phase, count, error) in zip(found, told, strict=True):
        assert phase in finding.text
        assert re.search(rf"\b{count}\b", finding.text), finding.text
        assert error in finding.text


def test_studio_s_calls_all_failed_are_told_with_no_command() -> None:
    # Run by hand, `kboat-studio run` calls no model, so it would succeed with nothing checked.
    studio = ended("studio", quizzes=[quizzed("due", calls=[FAILED_CALL])])
    [found] = calls_failed([studio])
    assert (found.notify, found.command) == (True, None)
    assert "studio" in found.text
    assert "overloaded" in found.text


def test_a_note_s_name_in_a_command_is_one_word_to_the_shell() -> None:
    slug = "it's a copy; 2"
    [found] = judge(ended("distill", sources=[distilled("not_distilled", slug=slug)]))
    assert found.command is not None
    assert shlex.split(found.command) == ["kboat-distill", "source", slug]


def test_a_source_kept_with_its_notebook_is_quiet() -> None:
    kept = {"state": "retained", "reason": "keep"}
    assert judge(ended("distill", sources=[distilled("distilled", notebook=kept)])) == []


def test_a_reading_the_distillation_told_of_is_not_told_again_as_backlog() -> None:
    refused = ended("distill", sources=[distilled("not_distilled")])
    assert judge_backlog(ended("validate", stats=stats(ripe_undistilled=1)), refused) == []


@pytest.mark.parametrize("outcome", list(Quizzed))
def test_only_a_quiz_a_person_has_to_look_into_is_notified(outcome: Quizzed) -> None:
    told = _notified(ended("studio", quizzes=[quizzed(outcome)]))
    assert told == (outcome in (Quizzed.UNREAD, Quizzed.BROKE))


@pytest.mark.parametrize(
    ("notebook", "notified"),
    [
        ({"state": "discarded", "reason": None}, False),
        ({"state": "retained", "reason": "kept"}, False),
        # The next run discards it.
        ({"state": "discard_failed", "reason": "refused"}, False),
        ({"state": "discarded", "reason": "the note still names it"}, True),
    ],
)
def test_a_notebook_a_quiz_let_go_of_is_notified_where_no_run_mends_it(
    notebook: dict[str, str | None], notified: bool
) -> None:
    assert _notified(ended("studio", quizzes=[quizzed("finished", notebook=notebook)])) == notified
