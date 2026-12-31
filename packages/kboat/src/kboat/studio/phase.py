"""The Studio phase: a quiz and an infographic made for each source marked `distill`, and
where each quiz made before stands.

The policy is the `kboat-notes` skill's, "Studio outputs". The phase runs before the
distillation, so that the first round comes in the days a reading waits for it.
"""

import time
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from contextlib import AbstractContextManager
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from kboat.distill.run import NO_QUIZ, discard_reviewed, stamp
from kboat.frontmatter import NOTE_READ_ERRORS
from kboat.lifecycle.core import Source
from kboat.lifecycle.load import load_sources
from kboat.lock import VaultLockedError, vault_lock
from kboat.model_call import Runner
from kboat.nblm import NotebookLM, NotebookLMError, NotebookLMUnavailableError, passes
from kboat.notebooks.original import Identity, State, look
from kboat.notebooks.restore import broke
from kboat.schema import SOURCE
from kboat.write import BadInputError

from .check import Checking, QuizFailedError
from .check import State as Checked
from .errors import clear_errors, open_errors, write_errors
from .record import UnreadRecordError, read
from .rounds import standing


class Outcome(StrEnum):
    """Where a source's quiz stands after the run."""

    # Asked for in this run, and offered for its first round.
    MADE = "made"
    # Not made, and asked for again on the next run.
    NOT_MADE = "not_made"
    # Its round is to be completed.
    DUE = "due"
    # Its next round is not due yet.
    WAITING = "waiting"
    # Every round is complete.
    FINISHED = "finished"
    # The reader wants no more of it.
    DROPPED = "dropped"
    # NotebookLM or the vault did not answer this once, or the first quiz asked for failed, so
    # it is left to the next run.
    RETRY = "retry"
    # It or its notebook is not there, or its answers are not in the shape known.
    UNREAD = "unread"
    # The note would not take the quiz's id, NotebookLM failed to make one in a way that does
    # not pass, or an error nobody foresaw: the next run would meet it again, and may leave
    # another quiz in the notebook.
    BROKE = "broke"


# Those in which the reader is to answer it.
OFFERED = frozenset({Outcome.MADE, Outcome.DUE})
# Those after which a distilled source's notebook has nothing left to wait for.
_DONE = frozenset({Outcome.FINISHED, Outcome.DROPPED})


def run_phase(
    *,
    vault: Path,
    today: str,
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
    runner: Runner | None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], bool]:
    """The phase's report, and whether something it needs could not be read. The quizzes are
    checked through `runner`, where one is given.

    One source that fails leaves the others to be dealt with. The vault lock is taken around
    each write, and a caller must not hold it.
    """
    sources, anomalies, unread = load_sources(vault)
    entries: list[dict[str, Any]] = []
    report: dict[str, Any] = {"stopped": None, "quizzes": entries, "anomalies": anomalies}
    reviewed = [s for s in sources if _is_reviewed(s)]
    if not reviewed:
        return report, unread
    stored = frozenset(s.notebooklm_id for s in sources if s.notebooklm_id)
    try:
        with open_nblm() as nblm:
            checking = Checking(nblm, runner, clock, sleep, started=clock()) if runner else None
            for source in reviewed:
                entries.append(_one(vault, nblm, source, today, stored))
            # Once all are asked for, since NotebookLM makes them while the first is checked.
            for source, entry in zip(reviewed, entries, strict=True):
                if checking and _to_check(source, entry):
                    try:
                        checking.check(source, entry)
                    except QuizFailedError as exc:
                        # Its id stays, by which the next run has it made again. The reader
                        # is asked about it only where it was itself made for one that failed.
                        first = source.quiz_id is None
                        outcome = Outcome.RETRY if first else Outcome.NOT_MADE
                        entry |= {"outcome": outcome, "reason": str(exc), "round": None}
                    else:
                        _note_check(vault, source, entry, today)
    except NotebookLMUnavailableError as exc:
        report["stopped"] = f"NotebookLM could not be opened: {exc}"
        return report, True
    for entry in entries:
        try:
            entry["open_errors"] = open_errors(vault, entry["slug"])
        except OSError as exc:
            entry["warnings"].append(f"the notes on its errors could not be listed: {exc}")
    return report, unread


def new_entry(
    slug: str, title: str | None, notebook_id: str | None, quiz_id: str | None
) -> dict[str, Any]:
    """The report on a source whose quiz nothing is known of yet."""
    return {
        "slug": slug,
        "title": title,
        "notebooklm_id": notebook_id,
        "quiz_id": quiz_id,
        "outcome": Outcome.BROKE,
        "reason": None,
        # The round to complete next.
        "round": None,
        "warnings": [],
        # What became of the notebook, where the quiz no longer holds it, or what a look found
        # where it does not show the original.
        "notebook": None,
        # What this run's look for errors came to, if it made one, and the model calls it took.
        "check": None,
        "calls": [],
        # The questions that may be wrong and that the reader has not dealt with.
        "open_errors": [],
    }


def _note_check(vault: Path, source: Source, entry: dict[str, Any], today: str) -> None:
    """Put what the check of the quiz found in the vault, and then the day on the source's
    note. Where the vault takes either not, the quiz counts as not checked."""
    check = entry["check"]
    if check["state"] == Checked.NOT_CHECKED:
        return
    try:
        with vault_lock(vault):
            try:
                write_errors(vault, source.slug, source.title, check["faults"])
                stamp(vault, SOURCE, source.slug, {"quiz_checked_date": today}, today)
            except (BadInputError, *NOTE_READ_ERRORS):
                # The next check would put them back over what the reader marked in them.
                clear_errors(vault, source.slug)
                raise
    except (VaultLockedError, BadInputError, *NOTE_READ_ERRORS) as exc:
        why = f"what the check found could not be noted: {exc}"
        entry["check"] = check | {"state": Checked.NOT_CHECKED, "reason": why}


def _to_check(source: Source, entry: dict[str, Any]) -> bool:
    """Whether the quiz is offered and was not checked yet."""
    outcome = entry["outcome"]
    # The day on the note is that of the quiz before this one, where another was just made.
    return outcome == Outcome.MADE or (outcome in OFFERED and source.quiz_checked_date is None)


def _is_reviewed(source: Source) -> bool:
    """Whether the source has a quiz, or is to get one."""
    return (
        source.distill
        and not source.dismiss
        and not source.blocked
        and source.notebooklm_id is not None
        and (source.quiz_id is not None or source.distilled_in is None)
    )


def _one(
    vault: Path,
    nblm: NotebookLM,
    source: Source,
    today: str,
    stored: AbstractSet[str],
) -> dict[str, Any]:
    entry = new_entry(source.slug, source.title, source.notebooklm_id, source.quiz_id)
    try:
        if source.quiz_id is not None and source.quiz_dropped:
            entry["outcome"] = Outcome.DROPPED
        elif source.quiz_id is None or _failed(vault, nblm, source, today, entry):
            _make(vault, nblm, source, today, stored, entry)
        if entry["outcome"] in _DONE and source.distilled_in is not None:
            entry["notebook"] = discard_reviewed(vault, nblm, source, today)
    except NotebookLMError as exc:
        entry |= {"outcome": Outcome.RETRY if passes(exc) else Outcome.UNREAD, "reason": str(exc)}
    except (VaultLockedError, httpx.HTTPError) as exc:
        # The library lets httpx's own error through where it could not renew the login.
        entry |= {"outcome": Outcome.RETRY, "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001
        entry |= {"outcome": Outcome.BROKE, "reason": broke(exc)}
    return entry


def _make(
    vault: Path,
    nblm: NotebookLM,
    source: Source,
    today: str,
    stored: AbstractSet[str],
    entry: dict[str, Any],
) -> None:
    """Have the quiz made, and its id put on the note, and an infographic with the first."""
    notebook_id = source.notebooklm_id or ""
    if source.repeated_keys:
        # The note would not take the quiz's id, and the next run would make another.
        why = f"the note names a key twice: {', '.join(source.repeated_keys)}"
        entry |= {"outcome": Outcome.NOT_MADE, "reason": why}
        return
    # A notebook that lost its original would be asked about whatever else it holds.
    identity = Identity(source.title or "", source.source_type, source.url)
    found = look(nblm, notebook_id, identity, stored)
    if found.state is not State.FOUND:
        entry |= {"outcome": Outcome.NOT_MADE, "reason": found.reason}
        if found.state is not State.FAILED:
            entry["notebook"] = found.shown()
        return
    try:
        nblm.set_persona(notebook_id)
    except NotebookLMError as exc:
        entry["warnings"].append(f"the chat persona was not set: {exc}")
    try:
        if source.quiz_id is not None:
            # First, so that a refusal leaves no quiz made that the note does not name.
            with vault_lock(vault):
                clear_errors(vault, source.slug)
        quiz_id = nblm.make_quiz(notebook_id)
        with vault_lock(vault):
            stamp(vault, SOURCE, source.slug, NO_QUIZ | {"quiz_id": quiz_id}, today)
    except (NotebookLMError, VaultLockedError) as exc:
        passing = isinstance(exc, VaultLockedError) or passes(exc)
        entry |= {"outcome": Outcome.NOT_MADE if passing else Outcome.BROKE, "reason": str(exc)}
        return
    entry |= {"outcome": Outcome.MADE, "quiz_id": quiz_id, "round": 1}
    if source.quiz_id is not None:
        entry["warnings"].append("the quiz made before had failed, and this is another")
    else:
        try:
            nblm.make_infographic(notebook_id)
        except Exception as exc:  # noqa: BLE001
            # Whatever it was, the quiz made before it stands.
            why = f"{type(exc).__name__}: {exc}"
            entry["warnings"].append(f"no infographic was asked for: {why}")


def _failed(
    vault: Path, nblm: NotebookLM, source: Source, today: str, entry: dict[str, Any]
) -> bool:
    """See where the quiz made before stands, and whether it is to be made again."""
    day = date.fromisoformat(today)
    try:
        completed = tuple(date.fromisoformat(d) for d in source.quiz_completed_dates)
    except ValueError as exc:
        why = f"the note's `quiz_completed_dates` could not be read: {exc}"
        entry |= {"outcome": Outcome.BROKE, "reason": why}
        return False
    stands = standing(completed, (), frozenset(), day)
    # What NotebookLM keeps is read for a round at hand alone.
    if stands.due:
        held = nblm.outputs(source.notebooklm_id or "")
        quiz = next((o for o in held if o.id == source.quiz_id), None)
        if quiz is None:
            entry |= {"outcome": Outcome.UNREAD, "reason": "the notebook holds no such quiz"}
            return False
        if quiz.status == "failed":
            # Its id stays on the note until another's replaces it: once the source is distilled
            # and past getting a first quiz, that id is what has this one made again.
            return True
        try:
            answers = read(quiz.record)
        except UnreadRecordError as exc:
            why = f"its answers could not be read: {exc}"
            entry |= {"outcome": Outcome.UNREAD, "reason": why}
            return False
        stands = standing(completed, answers.attempts, answers.hidden, day)
        if stands.completed != completed:
            dates = [d.isoformat() for d in stands.completed]
            with vault_lock(vault):
                stamp(vault, SOURCE, source.slug, {"quiz_completed_dates": dates}, today)
    entry["round"] = stands.round
    if stands.round is None:
        entry["outcome"] = Outcome.FINISHED
    else:
        entry["outcome"] = Outcome.DUE if stands.due else Outcome.WAITING
    return False
