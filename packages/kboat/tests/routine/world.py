"""The reports a day's phases print, for tests of what a run makes of them."""

import copy
import itertools
import json
from datetime import date
from typing import Any

from kboat.routine.phase import Ended
from kboat.validate.stats import compute_stats

CALL = {"purpose": "title", "session_id": "s-1", "model": "model-1", "error": None}
LOCKED = {"status": "locked", "holder": {"pid": 1}}


def capture(outcome: str, **more: Any) -> dict[str, Any]:
    return {
        "path": "Queue/a.md",
        "url": "https://example.com/a",
        "slug": "aaaaaaaaaaaa",
        "outcome": outcome,
        "reason": None if outcome == "ingested" else f"why {outcome}",
        "warnings": [],
        "evidence": {},
        "capture": "removed",
        "calls": [CALL],
        **more,
    }


def repo(outcome: str, **more: Any) -> dict[str, Any]:
    return capture(outcome, url="https://github.com/o/r", slug="bbbbbbbbbbbb", **more)


def filled(outcome: str) -> dict[str, Any]:
    return {
        "slug": "cccccccccccc",
        "title": "Old",
        "outcome": outcome,
        "reason": None if outcome == "filled" else f"why {outcome}",
        "calls": [CALL],
    }


def distilled(outcome: str, **more: Any) -> dict[str, Any]:
    return {
        "slug": "dddddddddddd",
        "title": "Read",
        "url": "https://example.com/d",
        "dry_run": False,
        "outcome": outcome,
        "reason": None if outcome == "distilled" else f"why {outcome}",
        "warnings": [],
        "created": [],
        "appended": [],
        "not_made": [],
        "review": None,
        "notebook": {"state": "discarded", "reason": None},
        "calls": [CALL],
        **more,
    }


def checked(outcome: str, **more: Any) -> dict[str, Any]:
    return {
        "slug": "eeeeeeeeeeee",
        "title": "Being read",
        "notebooklm_id": "nb-1",
        "found_by": ["sweep"],
        "outcome": outcome,
        "reason": None if outcome == "healthy" else f"why {outcome}",
        "warnings": [],
        "evidence": {},
        "left": [],
        "calls": [],
        **more,
    }


def quizzed(outcome: str, **more: Any) -> dict[str, Any]:
    return {
        "slug": "999999999999",
        "title": "Quizzed",
        "notebooklm_id": "nb-9",
        "quiz_id": "quiz-9",
        "outcome": outcome,
        "reason": None if outcome in ("made", "due") else f"why {outcome}",
        "round": 2,
        "grades": {"correct": 5, "incorrect": 1},
        "warnings": [],
        "notebook": None,
        **more,
    }


def failed(reason: str) -> dict[str, str]:
    return {"path": "Repos/x.md", "owner_repo": "o/r", "reason": reason, "error": "it broke"}


# What each phase prints on a day with nothing to do.
QUIET: dict[str, dict[str, Any]] = {
    "doctor": {"vault": "/v", "ok": True, "checks": [], "counts": {}},
    "auth": {},
    "ingest": {"captures": [], "repos": [], "backfill": [], "anomalies": [], "log": "/l/i.json"},
    "refresh": {
        "counts": {"total": 2, "gone": 1, "updated": 2},
        "updated": ["Repos/x.md", "Repos/y.md"],
        "adopted": [],
        "rename_collisions": [],
        "failed": [],
        "anomalies": [],
    },
    "studio": {"stopped": None, "quizzes": [], "anomalies": [], "log": "/l/s.json"},
    "distill": {
        "today": "2026-12-25",
        "stopped": None,
        "lifecycle": {"counts": {}, "anomalies": [], "ambiguous": []},
        "discards": [],
        "sources": [],
        "books": [],
        "unindexed": [],
        "log": "/l/d.json",
    },
    "pick": {
        "stopped": None,
        "interests": [],
        "picks": [],
        "dropped": [],
        "reads": [],
        "notebooks": [],
        "notebooklm": None,
        "calls": [],
        "written": {"assessed": [], "picked": [], "missing": [], "reset": 0, "anomalies": []},
        "anomalies": [],
        "log": "/l/p.json",
    },
    "notebooks": {
        "reports": {},
        "stopped": None,
        "counts": {"stored_ids": 1, "resolved_ids": 1},
        "sources": [],
        "unreferenced": [],
        "anomalies": [],
        "log": "/l/n.json",
    },
    "validate": {
        "violations": [],
        "counts": {"total": 0, "by_code": {}},
        # An empty vault's, computed so that a renamed count reaches these tests.
        "stats": compute_stats(
            [], [], date(2026, 12, 25), repo_refreshed=[], captures=[]
        ).to_json(),
    },
}


# What a person types to run each phase again.
COMMANDS = {
    "doctor": "kboat-doctor",
    "auth": "notebooklm auth refresh --verify --quiet",
    "ingest": "kboat-ingest queue",
    "refresh": "kboat-repos refresh",
    "studio": "kboat-studio run",
    "distill": "kboat-distill run",
    "pick": "kboat-pick run",
    "notebooks": "kboat-notebooks health",
    "validate": "kboat-validate --stats",
}


def ended(phase: str, exit_code: int | None = 0, **changed: Any) -> Ended:
    """`phase` as it ends on a quiet day, but for the keys `changed`."""
    # The login's refresh prints nothing, so a phase with no key here has no report.
    report = copy.deepcopy(QUIET[phase]) | changed
    return Ended(
        phase=phase,
        command=COMMANDS[phase],
        exit_code=exit_code,
        report=report or None,
        stderr="",
        broke=None,
        seconds=1.0,
    )


def broken(phase: str, exit_code: int | None = 1, stderr: str = "it broke") -> Ended:
    """`phase` ending with no report."""
    return Ended(phase, COMMANDS[phase], exit_code, None, stderr, None, 1.0)


class Launcher:
    """Ends each phase as the test says, and quietly where it says nothing."""

    def __init__(self, *ends: Ended) -> None:
        self.ends = {e.phase: e for e in ends}
        self.launched: list[tuple[str, list[str]]] = []
        self.limits: list[tuple[str, float]] = []

    def __call__(self, phase: str, argv: list[str], *, seconds: float) -> Ended:
        self.limits.append((phase, seconds))
        self.launched.append((phase, argv))
        return self.ends.get(phase) or ended(phase)

    @property
    def phases(self) -> list[str]:
        return [phase for phase, _ in self.launched]


def stats(**changed: Any) -> dict[str, Any]:
    return json.loads(json.dumps(QUIET["validate"]["stats"])) | changed


def phases_of(note: str) -> str:
    """The newest run's list of phases, out of the callout that folds it."""
    _, _, after = note.partition("\n> [!info]- Phases (")
    folded = itertools.takewhile(lambda line: line.startswith("> "), after.split("\n")[1:])
    return "\n" + "\n".join(line.removeprefix("> ") for line in folded)
