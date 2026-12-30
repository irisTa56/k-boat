"""What each phase's end asks of a person, and which of it is worth a notification.

The rule is that whatever is not named here as quiet is notified, so an outcome a phase
gains later, or a report of another shape, reaches a person rather than passing unseen.
What is quiet is a state the pipeline is designed to be in, or a failure the next run
meets again by itself. One of those states may still wait for a person, whom the report
alone then tells.

A finding's command only takes the same thing again: whether that would now go through is
not judged, since the reason stands beside it and names the skill that says what
to do. It has none where nothing is left to take again, or where a second run would hide
what the first one found.

Only the report and the log tell what was found: nothing here reaches the notification,
whose line is fixed (`line`), since much of the text is a page's own.
"""

import shlex
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from math import inf
from typing import Any

from kboat.distill.phase import AWAITING_QUIZ
from kboat.distill.run import BUSY, NOT_WRITTEN, STILL_NAMED, STOPPED_AFTER_REVIEW
from kboat.ingest.backfill import Filled
from kboat.ingest.run import Outcome as Captured
from kboat.lock import HELD
from kboat.notebooks.original import State
from kboat.notebooks.restore import Outcome as Checked
from kboat.repos.catalogue import CATALOGUED
from kboat.repos.catalogue import Outcome as Catalogued
from kboat.repos.refresh import Reason
from kboat.studio.phase import Outcome as Quizzed

from .order import LOST, locked
from .phase import Ended

# The two lines a run may notify. The first signs in again, once a refresh of the login no
# longer does.
LOGIN = "mise run nblm:login"
ANOMALY = "anomaly — check run summary"

# Each set holds the endings that are quiet. The rest of a set's values are notified.
_CAPTURE = frozenset(
    {
        Captured.INGESTED,
        Captured.ALREADY_INGESTED,
        Captured.ALREADY_BLOCKED,
        Captured.ALREADY_DISMISSED,
        Captured.ALREADY_DISTILLED,
        Captured.BLOCKED,
        Captured.RETRY,
    }
)
# Of the quiet endings, those that only a person ends.
_WAITING = frozenset(
    {
        Captured.BLOCKED,
        Captured.ALREADY_BLOCKED,
        # Its capture is gone, and only a person can have the page read again.
        Captured.ALREADY_DISMISSED,
        Captured.ALREADY_DISTILLED,
        Catalogued.NOT_A_REPOSITORY,
    }
)
_REPO = CATALOGUED | {Catalogued.NOT_A_REPOSITORY, Catalogued.RETRY}
_BACKFILL = frozenset({Filled.FILLED, Filled.RETRY})
# A note whose own shape is wrong is told by the validation too, and the age of what no run
# refreshes by the backlog.
_REFRESH: frozenset[Reason] = frozenset({"fetch", "no_such_repo", "note", "vault", "write"})
_READING = frozenset({"distilled"})
_READ = frozenset({"not_read", "no_body"})
_NOTEBOOK = frozenset({Checked.HEALTHY, Checked.RETRY})
# A quiz that is to be answered is the report's to offer, and notifies no one.
_QUIZ = frozenset(
    {
        Quizzed.MADE,
        Quizzed.NOT_MADE,
        Quizzed.DUE,
        Quizzed.WAITING,
        Quizzed.FINISHED,
        Quizzed.DROPPED,
        Quizzed.RETRY,
    }
)
# Of the quiet endings, those that did what was asked, and so are not left to anyone.
_DONE = (
    CATALOGUED
    | {Captured.INGESTED, Filled.FILLED, "distilled", Checked.HEALTHY}
    | {Quizzed.MADE, Quizzed.DUE, Quizzed.WAITING, Quizzed.FINISHED, Quizzed.DROPPED}
)
# The refresh failures that no later run clears, and that one cause can give many notes.
_LASTING: tuple[Reason, ...] = ("payload", "note", "no_such_repo")

# Where a reader finds what to do, by phase, and for what has a section of its own.
_SEE = {
    "doctor": '`kboat-vault-conventions`, "Vault preconditions"',
    "auth": '`kboat-notes`, "Environment"',
    "ingest": "`kboat-ingest`",
    "refresh": '`kboat-repos`, "Step 2: relay the report"',
    "studio": '`kboat-notes`, "Studio outputs"',
    "distill": '`kboat-distill`, "Step 2: report"',
    "pick": '`kboat-recall`, "Daily pick mode"',
    "notebooks": "`kboat-notebook-health`",
    "validate": '`kboat-notes`, "Schema authority and validation"',
}
_AN_INGEST = '`kboat-notes`, "How an ingest ends"'
_A_CHECK = '`kboat-notes`, "How a check ends"'
_A_DISCARD = '`kboat-notes`, "Procedure: discard a source\'s notebook"'
_A_REPO = '`kboat-repos`, "Procedure: catalogue a repo"'
_BACKLOG = '`kboat-notes`, "Backlog stats"'
_MODEL_CALLS = '`kboat-notes`, "Environment"'

# How old, or how many, a backlog is once it no longer moves by itself, and what to read then.
# The blocked sources are given longest, as a person works those; the rest every run takes up,
# by the command beside them.
_LIMITS = {
    "blocked_oldest_age_days": (30, "`kboat-rescue`", None),
    "stalled_summaries": (1, _BACKLOG, "kboat-ingest queue"),
    "unrefreshed_repo_oldest_age_days": (7, _SEE["refresh"], "kboat-repos refresh"),
    "queued_oldest_age_days": (7, _SEE["ingest"], "kboat-ingest queue"),
}

_LOCK_REFUSED = "another run held the vault"
# How a reading's reason begins where another run held what it needed. Further on, the same
# words may be a page's own.
_HELD = tuple(f"{why}: {HELD}" for why in (BUSY, NOT_WRITTEN, STOPPED_AFTER_REVIEW))
# How much of what a phase wrote to stderr is told as why it failed; the log holds more.
_STDERR_LINES = 3


@dataclass(frozen=True)
class Finding:
    """One thing a run left for someone, or for the next run."""

    phase: str
    text: str
    notify: bool
    # What takes the same thing again, to run by hand.
    command: str | None = None
    # The skill that says what to do, and its section; the phase's own where a judge names none.
    see: str = ""
    # Whether this is why the phase exited nonzero.
    explains_exit: bool = False
    # The slug of the source this is about, where what the health phase left in its notebook
    # would mislead the command.
    source: str | None = None
    # Whether it is about that source's notebook alone, so that a later look settles it.
    notebook: bool = False
    # Whether it waits for a person though it is not worth a notification, as no run mends it.
    waits: bool = False

    @property
    def needs_a_person(self) -> bool:
        return self.notify or self.waits


def findings(ends: dict[str, Ended]) -> list[Finding]:
    """What the phases left, taken together."""
    found = [f for end in ends.values() for f in judge(end)]
    found += judge_backlog(ends.get("validate"), ends.get("distill"))
    return settled([*found, *calls_failed(ends.values())], ends.get("notebooks"))


def judge(end: Ended) -> list[Finding]:
    """What the phase left, the notified and the quiet.

    This and `findings` raise where a report is of another shape, which `kboat.routine.run`
    finds out as each phase ends.
    """
    return [f if f.see else replace(f, see=_SEE[end.phase]) for f in _judged(end)]


def _judged(end: Ended) -> list[Finding]:
    def told(text: str) -> Finding:
        return Finding(end.phase, text, notify=True, command=end.command)

    if end.broke is not None:
        return [told(_with(end.broke, end.stderr))]
    if end.report is None:
        if end.phase == "auth" and end.exit_code == 0:
            return []
        failed = told(_with(f"exited {end.exit_code} with no report", end.stderr))
        return [replace(failed, command=LOGIN) if end.phase == "auth" else failed]
    if locked(end):
        return [Finding(end.phase, _LOCK_REFUSED, notify=False, command=end.command)]
    found = list(_JUDGES[end.phase](end.report, end.command))
    if end.exit_code != 0 and not any(f.notify or f.explains_exit for f in found):
        found.append(told(_with(f"exited {end.exit_code}", end.stderr)))
    return found


def settled(findings: Iterable[Finding], health: Ended | None) -> list[Finding]:
    """`findings` without what the earlier phases met of a notebook that the health phase
    has since looked into, whose own finding says how that ended, and without a command
    that what a restore left behind would mislead."""
    entries = (health.report or {}).get("sources", ()) if health is not None else ()
    # A look that did not get through settles nothing.
    looked = {e.get("slug") for e in entries if e.get("outcome") != Checked.RETRY}
    # Whatever looks again would take what a restore left for the original.
    left = {e.get("slug") for e in entries if e.get("left")}
    again = health.command if health is not None and left else None
    return [
        replace(f, command=None) if f.source in left or f.command == again else f
        for f in findings
        if not (f.notebook and f.source in looked)
    ]


def judge_backlog(validated: Ended | None, distilled: Ended | None) -> list[Finding]:
    """The counts of `kboat-validate --stats` that say a backlog no longer moves by itself,
    and the one that mostly waits for a person from the start.

    What is still ripe counts only beyond what the distillation has said of it: each reading
    it did not finish, or that it did not run its course.
    """
    if validated is None or validated.report is None:
        return []
    kinds = {"ripe_undistilled": "sources", "ripe_undistilled_kindles": "books"}
    ran = distilled is not None and distilled.exit_code == 0
    report = distilled.report if ran else None
    told = {
        key: inf if report is None else sum(1 for e in report[kind] if e["outcome"] != "distilled")
        for key, kind in kinds.items()
    }
    stats = validated.report["stats"]
    over = [
        (f"{key} is {stats[key]}, at a limit of {limit}", see, again)
        for key, (limit, see, again) in _LIMITS.items()
        if (stats[key] or 0) >= limit
    ]
    over += [
        (
            f"{key} is {left}, of which this run's distillation told {count}",
            _SEE["distill"],
            "kboat-distill run",
        )
        for key, count in told.items()
        if (left := stats[key] or 0) > count
    ]
    found = [Finding("backlog", text, True, again, see) for text, see, again in over]
    if lost := stats["summary_unrecoverable"]:
        text = f"summary_unrecoverable is {lost}"
        found.append(Finding("backlog", text, notify=False, see=_BACKLOG, waits=True))
    return found


def calls_failed(ends: Iterable[Ended]) -> list[Finding]:
    """That no model call of the run was answered, which a phase alone may take for a
    passing failure."""
    made = [(end, calls) for end in ends if (calls := model_calls(end))]
    if any(c["error"] is None for _, calls in made for c in calls):
        return []
    return [
        Finding(
            "model calls",
            f"all {len(calls)} model calls of {end.phase} failed, the last with: {calls[-1]['error']}",
            notify=True,
            # By hand the studio phase calls no model, so its command would seem to put it right.
            command=None if end.phase == "studio" else end.command,
            see=_MODEL_CALLS,
        )
        for end, calls in made
    ]


def model_calls(end: Ended) -> list[dict[str, Any]]:
    """Every model call on the phase's report."""
    calls = [call for entry in each_entry(end) for call in entry.get("calls", ())]
    return calls + list((end.report or {}).get("calls", ()))


def each_entry(end: Ended) -> list[dict[str, Any]]:
    """Whatever the phase's report lists one by one, of any kind."""
    kinds = [kind for kind in (end.report or {}).values() if isinstance(kind, list)]
    return [entry for kind in kinds for entry in kind if isinstance(entry, dict)]


def refused(why: str) -> Finding:
    """That the vault did not take the day's report."""
    text = f"the report is not in the vault: {why}"
    return Finding("report", text, notify=True, see=_SEE["doctor"])


def line(found: Sequence[Finding]) -> str | None:
    """What to notify of `found`, if anything."""
    notified = [f for f in found if f.notify]
    if not notified:
        return None
    return LOGIN if notified[0].command == LOGIN else ANOMALY


def _with(text: str, stderr: str) -> str:
    # The last line alone may be a tool's parting hint, with what went wrong above it.
    said = " / ".join(stderr.splitlines()[-_STDERR_LINES:])
    return f"{text}: {said}" if said else text


def _named(entry: dict[str, Any]) -> str:
    """What a reader finds the entry by."""
    where = entry.get("title") or entry.get("url") or entry.get("path") or ""
    return f"{entry.get('slug') or ''} {where}".strip()


def _anomalies(phase: str, anomalies: Sequence[dict[str, str]], again: str) -> list[Finding]:
    return [
        # The error says whether it was read or written.
        Finding(phase, f"{a['path']}: {a['error']}", True, again)
        for a in anomalies
    ]


def _ended(
    phase: str, entry: dict[str, Any], quiet: frozenset[str], command: str | None
) -> list[Finding]:
    """The finding of one entry's `outcome`, unless it did what was asked."""
    outcome = entry["outcome"]
    if outcome in _DONE:
        return []
    text = f"{outcome}: {_named(entry)}"
    if entry.get("reason"):
        text = f"{text}: {entry['reason']}"
    waits = outcome in _WAITING
    return [Finding(phase, text, notify=outcome not in quiet, command=command, waits=waits)]


def _doctor(report: dict[str, Any], again: str) -> Iterable[Finding]:
    for check in report["checks"]:
        if check["status"] != "ok":
            text = f"{check['name']}: {check['detail']}"
            if check["paths"]:
                text = f"{text}: {', '.join(check['paths'])}"
            warned = check["status"] == "warning"
            yield Finding("doctor", text, not warned, again, waits=warned)


def _ingest(report: dict[str, Any], again: str) -> Iterable[Finding]:
    for entry in report["captures"]:
        # The others' captures are gone. The queue takes a kept one with its link text.
        kept = entry["outcome"] in (Captured.RETRY, Captured.NEEDS_HUMAN)
        for found in _ended("ingest", entry, _CAPTURE, again if kept else None):
            yield replace(found, see=_AN_INGEST)
    for entry in report["repos"]:
        # Whatever its outcome is, one without a note keeps its capture.
        for found in _ended("ingest", entry, _REPO, again):
            yield replace(found, see=_A_REPO)
    for entry in report["backfill"]:
        if entry["outcome"] in LOST:
            for found in _checked("ingest", entry, _BACKFILL):
                yield replace(found, source=entry["slug"], notebook=True)
        else:
            # Any other failure is the note's, which a look into the notebook does not settle.
            yield from _ended("ingest", entry, _BACKFILL, again)
    yield from _anomalies("ingest", report["anomalies"], again)


def _refresh(report: dict[str, Any], again: str) -> Iterable[Finding]:
    failed = report["failed"]
    for entry in failed:
        text = f"{entry['reason']}: {entry['owner_repo']} ({entry['path']}): {entry['error']}"
        # The validation has a box for a note whose shape is wrong.
        waits = entry["reason"] == "no_such_repo"
        yield Finding("refresh", text, entry["reason"] not in _REFRESH, again, waits=waits)
    moved = {a["from"] for a in report["adopted"] if a["from"] != a["to"]}
    for entry in report["rename_collisions"]:
        text = (
            f"{entry['path']} is now {entry['now']}, but {entry['conflict']} is in the way "
            f"({entry['reason']})"
        )
        # The name came free later in the same run.
        freed = entry["reason"] == "taken" and entry["conflict"] in moved
        yield Finding("refresh", text, not freed, again)
    yield from _anomalies("refresh", report["anomalies"], again)
    if (failed or report["anomalies"]) and not report["updated"]:
        yield Finding("refresh", "no note was refreshed", True, again)
    for reason in _LASTING:
        if (many := sum(1 for e in failed if e["reason"] == reason)) > 1:
            yield Finding("refresh", f"{many} notes failed alike: {reason}", True, again)


def _studio(report: dict[str, Any], again: str) -> Iterable[Finding]:
    if report["stopped"] is not None:
        yield Finding("studio", f"no quiz was looked into: {report['stopped']}", True, again)
    for entry in report["quizzes"]:
        # One that failed holds the notebook, which only the reader's dropping it ends where it
        # cannot be made again.
        failed = entry["outcome"] == Quizzed.NOT_MADE and entry["quiz_id"] is not None
        for found in _ended("studio", entry, _QUIZ, again):
            yield replace(found, waits=failed)
        notebook = entry["notebook"]
        if notebook is None or notebook["reason"] is None or notebook["state"] == "retained":
            continue
        state, why = notebook["state"], notebook["reason"]
        if state == "discard_failed" or why.startswith(f"{STILL_NAMED}: {HELD}"):
            # The next run takes it again, and finds nothing wrong in a notebook deleted before.
            text = f"the notebook of {_named(entry)}: {state}: {why}"
            yield Finding("studio", text, notify=False, command=again)
        else:
            yield _notebook("studio", entry, state, why)
    yield from _anomalies("studio", report["anomalies"], again)


def _distill(report: dict[str, Any], again: str) -> Iterable[Finding]:
    if report["stopped"] is not None:
        text = f"nothing was distilled or discarded: {report['stopped']}"
        yield Finding("distill", text, True, again)
    for source in report["discards"]:
        # The next run takes one it could not discard again.
        quiet = source["state"] in ("discarded", "retained", "discard_failed")
        if source["reason"] or not quiet:
            text = f"{source['state']}: {_named(source)}: {source['reason']}"
            yield Finding("distill", text, not quiet, again)
    for kind, one in (("sources", "source"), ("books", "book")):
        for entry in report[kind]:
            notebook = entry["notebook"]
            # Taken by itself, a source with no quiz is distilled without one.
            awaits = entry["outcome"] == AWAITING_QUIZ
            this = (
                "kboat-studio run" if awaits else shlex.join(["kboat-distill", one, entry["slug"]])
            )
            held = (entry["reason"] or "").startswith(_HELD)
            missed = [n for n in entry["not_made"] if n["action"] != "provenance"]
            why = "".join(f"; {n['title']}: {n['why']}" for n in missed)
            for found in _ended("distill", entry, _READING, this):
                # The next run takes what another one kept from the vault or the knowledge base.
                notify = found.notify and not held
                yield replace(found, text=found.text + why, notify=notify, source=entry["slug"])
            if notebook is not None and _wants_a_look(notebook):
                yield _notebook("distill", entry, notebook["state"], notebook["reason"])
            for note in entry["not_made"]:
                # The reading's own ending tells of the others.
                if note["action"] == "provenance":
                    text = f"{note['title']} does not say that {_named(entry)} repeats it"
                    text = f"{text}, for kboat-curate"
                    yield Finding("distill", text, notify=False, waits=True)
    for title in report["unindexed"]:
        yield Finding("distill", f"Basic Memory has not indexed {title}", True, again)
    for entry in report["lifecycle"]["ambiguous"]:
        # The validation has a box for it.
        yield Finding("distill", f"its dispositions contradict: {_named(entry)}", notify=False)
    yield from _anomalies("distill", report["lifecycle"]["anomalies"], again)


def _wants_a_look(notebook: dict[str, Any]) -> bool:
    """Whether a notebook was left as no later run will find and mend it."""
    state = notebook["state"]
    # A look that did not get through says nothing of the notebook, and the reading's own
    # outcome tells that it was not distilled.
    if state in ("retained", State.FAILED.name.lower()):
        return False
    return state != "discarded" or notebook["reason"] is not None


def _pick(report: dict[str, Any], again: str) -> Iterable[Finding]:
    if report["stopped"] is not None:
        # A judgment not given leaves yesterday's pick, and is asked for again tomorrow. An
        # input not read stops the run before any is asked for.
        asked = bool(report["calls"])
        yield Finding(
            "pick",
            f"nothing was picked: {report['stopped']}",
            not asked,
            again,
            explains_exit=asked,
        )
    if report["notebooklm"] is not None:
        text = f"no body was read: {report['notebooklm']}"
        yield Finding("pick", text, notify=False)
    for entry in report["reads"]:
        # One not judged has no `why`: `stopped` tells of it.
        if entry["outcome"] != "read" and entry["why"] is not None:
            text = f"the body of {entry['slug']} was not read: {entry['why']}"
            yield Finding("pick", text, entry["outcome"] not in _READ)
    for entry in report["notebooks"]:
        yield _notebook("pick", entry, entry["state"], entry["reason"] or None)
    yield from _anomalies("pick", report["anomalies"], again)
    written = report["written"] or {}
    if written.get("status") == "locked":
        yield Finding("pick", _LOCK_REFUSED, False, again, explains_exit=True)
    elif written.get("status") is not None:
        yield Finding("pick", f"{written['status']}: {written.get('error')}", True, again)
    for slug in written.get("missing", ()):
        yield Finding("pick", f"{slug} was picked, but no note stands there", True, again)
    # The write reads `Sources/` again, and meets there what the pick's own reading did.
    unread = [a for a in written.get("anomalies", ()) if a not in report["anomalies"]]
    yield from _anomalies("pick", unread, again)


def _notebooks(report: dict[str, Any], again: str) -> Iterable[Finding]:
    if report["stopped"] is not None:
        text = f"no notebook was looked into: {report['stopped']}"
        yield Finding("notebooks", text, True, again)
    for entry in report["sources"]:
        # A loss is told even where it is mended or will be: what the reader asked of the
        # notebook meanwhile was answered without the original.
        lost = "lost" in entry["evidence"]
        quiet = frozenset() if lost else _NOTEBOOK
        # What a restore left carries the note's URL, so another check takes it for the
        # original and tells of no loss.
        for left in entry["left"]:
            text = f"still in the notebook of {_named(entry)}, to delete by hand: {left}"
            yield Finding("notebooks", text, notify=True, see=_A_CHECK)
        for found in _checked("notebooks", entry, quiet):
            yield replace(found, command=None) if entry["left"] else found
    yield from _anomalies("notebooks", report["anomalies"], again)


def _validate(report: dict[str, Any], again: str) -> Iterable[Finding]:
    # A violation is a note for a person to mend at leisure, and the report lists it.
    _ = report["violations"], report["stats"]
    return ()


def _checked(phase: str, entry: dict[str, Any], quiet: frozenset[str]) -> Iterable[Finding]:
    """The finding of one look into a notebook."""
    # A restore leaves nothing to look into again.
    again = None if entry["outcome"] == Checked.RESTORED else _check(entry["slug"])
    for found in _ended(phase, entry, quiet, again):
        yield replace(found, see=_A_CHECK)


def _notebook(phase: str, entry: dict[str, Any], state: str, reason: str | None) -> Finding:
    """What a phase that was there for the reading met of its notebook."""
    text = f"the notebook of {_named(entry)}: {state}"
    if reason is not None:
        text = f"{text}: {reason}"
    if state in ("discard_failed", "discarded"):
        # A check asks after the original, which a source distilled no longer needs.
        return Finding(phase, f"{text} (to clean up by hand)", notify=True, see=_A_DISCARD)
    slug = entry["slug"]
    return Finding(phase, text, True, _check(slug), see=_A_CHECK, source=slug, notebook=True)


def _check(slug: str) -> str:
    return shlex.join(["kboat-notebooks", "check", slug])


_JUDGES: dict[str, Callable[[dict[str, Any], str], Iterable[Finding]]] = {
    "doctor": _doctor,
    "auth": lambda _, again: (),
    "ingest": _ingest,
    "refresh": _refresh,
    "studio": _studio,
    "distill": _distill,
    "pick": _pick,
    "notebooks": _notebooks,
    "validate": _validate,
}
