"""That each field the reports below hold shows in the day's note, or is named here as left to
the log.

A key added to what a phase reports of the whole run, or to an entry of the refresh or the
pick, has to be added to `_FULL` by hand: only the entries the last test names are checked
against the phases."""

import copy
from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from kboat.distill.run import new_report
from kboat.ingest.backfill import Backfill
from kboat.ingest.run import Ingest
from kboat.notebooks.health import Checked
from kboat.pick.run import _Read
from kboat.repos.catalogue import Catalogued
from kboat.routine.run import run
from kboat.studio.phase import new_entry

from .world import (
    CALL,
    QUIET,
    Launcher,
    capture,
    checked,
    distilled,
    ended,
    failed,
    filled,
    quizzed,
    repo,
)

TODAY = "2026-12-25"

_ARTICLE = {"is_article": True, "quote": "a passage", "reason": "prose"}
_UNREAD = {"path": "Sources/a.md", "error": "mangled"}
_READ = {
    **_Read("eeeeeeeeeeee", why="no notebook").shown(),
    "body_chars": 1,
    "act_early": True,
    "relevance": "high",
    "matched": "an interest",
    "reason": "a match",
}

# Each phase's report with something in every field.
_FULL: dict[str, dict[str, Any]] = {
    "ingest": {
        "captures": [
            capture("ingested", evidence={"title": "T", "article": _ARTICLE}, warnings=["w"]),
            capture("needs_human"),
        ],
        "repos": [repo("created", warnings=["w"]), repo("needs_human")],
        "backfill": [filled("lost"), filled("needs_human")],
        "anomalies": [_UNREAD],
    },
    "refresh": {
        "adopted": [{"from": "Repos/a.md", "to": "Repos/b.md", "was": "o/a", "now": "o/b"}],
        "rename_collisions": [
            {"path": "p", "was": "o/x", "now": "o/y", "conflict": "c", "reason": "taken"}
        ],
        "failed": [failed("payload")],
        "anomalies": [_UNREAD],
    },
    "studio": {
        "stopped": "why it stopped",
        "quizzes": [
            quizzed("due", warnings=["w"], notebook={"state": "discard_failed", "reason": "r"}),
            quizzed("unread", quiz_id="quiz-8"),
        ],
        "anomalies": [_UNREAD],
    },
    "distill": {
        "stopped": "why it stopped",
        "lifecycle": {
            "counts": {"filed_stamped": 1, "filed_cleared": 1},
            "anomalies": [_UNREAD],
            "ambiguous": [{"slug": "ffffffffffff", "title": "Both"}],
        },
        "discards": [{"slug": "s", "title": "T", "state": "discard_failed", "reason": "r"}],
        "sources": [
            distilled(
                "not_distilled",
                warnings=["w"],
                created=[{"title": "Made", "why": "new"}],
                appended=[{"title": "Grown", "why": "near"}],
                not_made=[{"title": "Not made", "action": "create", "why": "taken"}],
                review={"path": "Reviews/a.md"},
                notebook={"state": "lost", "reason": "empty"},
                guides=[{"path": "g.md", "sha256": "0"}],
            )
        ],
        "unindexed": ["Made"],
    },
    "pick": {
        "stopped": "why it stopped",
        "interests": [{"interest": "i", "signal": "s"}],
        "picks": [{"slug": "eeeeeeeeeeee", "title": "Picked", "reason": "short"}],
        "dropped": [{"slug": "d", "title": "D", "stage": "final", "reason": "long"}],
        "reads": [_READ],
        "notebooks": [{"slug": "n", "state": "lost", "reason": "empty"}],
        "notebooklm": "not opened",
        "calls": [CALL],
        "written": {
            "assessed": ["a"],
            "picked": ["eeeeeeeeeeee"],
            "missing": ["m"],
            "reset": 1,
            "anomalies": [{"path": "Sources/b.md", "error": "refused"}],
        },
        "anomalies": [_UNREAD],
    },
    "notebooks": {
        "stopped": "why it stopped",
        "sources": [
            checked(
                "restored",
                evidence={"lost": "empty", "article": _ARTICLE},
                warnings=["w"],
                left=["a stray"],
                calls=[CALL],
            )
        ],
        "unreferenced": [{"id": "nb-2", "title": "Nobody's"}],
        "anomalies": [_UNREAD],
    },
    "validate": {"violations": [{"path": "p", "field": "f", "code": "c", "detail": "d"}]},
}

# What a person reads the log for, if ever: where the thing stands beside what is shown of
# it, what led to a judgement that is shown, and counts of what went as designed.
_LEFT_TO_THE_LOG = {
    "ingest": {
        *("captures.path", "captures.capture", "repos.path", "repos.capture"),
        *("captures.evidence.article.is_article", "captures.evidence.article.quote"),
    },
    "refresh": {"updated", "adopted.from", "rename_collisions.was"},
    "studio": set(),
    "distill": {
        *("today", "sources.url", "sources.dry_run", "sources.not_made.action"),
        "sources.review.path",
        *("sources.guides.path", "sources.guides.sha256"),
    },
    "pick": {
        *("interests.interest", "interests.signal"),
        *("dropped.slug", "dropped.title", "dropped.stage", "dropped.reason"),
        *("reads.body_chars", "reads.act_early", "reads.relevance"),
        *("reads.matched", "reads.reason", "written.assessed", "written.reset"),
    },
    "notebooks": {
        *("counts.stored_ids", "counts.resolved_ids"),
        *("sources.notebooklm_id", "sources.found_by", "sources.evidence.lost"),
        *("sources.evidence.article.is_article", "sources.evidence.article.quote"),
    },
    "validate": {"counts.total"},
}


def _leaves(held: object, at: tuple[str | int, ...] = ()) -> Iterator[tuple[str | int, ...]]:
    inside = (
        held.items()
        if isinstance(held, dict)
        else enumerate(held)
        if isinstance(held, list)
        else ()
    )
    if held and isinstance(held, dict | list):
        for key, value in inside:
            yield from _leaves(value, (*at, key))
    elif held not in (None, [], {}, ""):
        yield at


def _changed(report: dict[str, Any], at: tuple[str | int, ...]) -> dict[str, Any]:
    """`report` with another value at `at`."""
    report = copy.deepcopy(report)
    held: Any = report
    for key in at[:-1]:
        held = held[key]
    was = held[at[-1]]
    if isinstance(was, bool):
        held[at[-1]] = not was
    else:
        held[at[-1]] = was + 987 if isinstance(was, int) else "another value"
    return report


@pytest.mark.parametrize("phase", _FULL)
def test_each_field_of_a_report_is_shown_or_left_to_the_log_on_purpose(
    phase: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))

    def note(report: dict[str, Any]) -> list[str]:
        vault = tmp_path / "vault"
        (vault / "Reviews").mkdir(parents=True, exist_ok=True)
        path = vault / "Reviews" / f"{TODAY}.md"
        path.unlink(missing_ok=True)
        run(vault, today=TODAY, launch=Launcher(ended(phase, **report)), wait_s=0.01, retry_s=0)
        # The log's own path and the hour differ from one run to the next.
        return [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.startswith(("## Run ", "> - log of the run: "))
        ]

    full = copy.deepcopy(QUIET[phase]) | _FULL[phase]
    as_it_is = note(full)
    shown: dict[str, bool] = {}
    for at in _leaves(full):
        field = ".".join(key for key in at if isinstance(key, str))
        shown[field] = shown.get(field, False) or note(_changed(full, at)) != as_it_is
    assert {field for field, is_shown in shown.items() if not is_shown} == _LEFT_TO_THE_LOG[phase]


def test_the_reports_above_hold_every_field_the_phases_give_an_entry() -> None:
    def named(kind: Any, *more: str) -> set[str]:
        return {f.name for f in fields(kind)} | set(more)

    ingest, distill = _FULL["ingest"], _FULL["distill"]
    assert set(ingest["captures"][0]) == named(Ingest, "path", "capture", "calls")
    assert set(ingest["repos"][0]) - {"evidence"} == named(
        Catalogued, "path", "capture", "calls"
    ) - {"evidence"}
    assert set(ingest["backfill"][0]) == named(Backfill, "calls")
    assert set(distill["sources"][0]) == set(new_report("s"))
    assert set(_FULL["notebooks"]["sources"][0]) == named(Checked)
    assert set(_FULL["studio"]["quizzes"][0]) == set(new_entry("s", None, None, None))
