"""Check that sources' notebooks still hold their originals, and restore those that do not.

The vault is only read. In NotebookLM the one change is a source added back into the
notebook that lost it, or that source deleted again (`kboat.notebooks.restore`); no
notebook is made or deleted.
"""

import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from kboat.judgement import Calls
from kboat.model_call import Runner
from kboat.nblm import Notebook, NotebookLM, NotebookLMError
from kboat.note.listing import list_notes
from kboat.notebooks.core import (
    MEMBERSHIP_FIELDS,
    Source,
    counts,
    in_sweep_set,
    unreferenced,
)
from kboat.notebooks.original import Identity, Look, State, look
from kboat.notebooks.restore import Outcome, broke, restore

# The phases whose own reading of a notebook can find its original gone.
PHASES = ("backfill", "distill", "pick")
_SWEEP = "sweep"
_WORKERS = 4

# How long after its start a run over several still starts a restore, and a step of one. The
# daily run cuts it off (`kboat.routine.order`); the rest is for what was started last, and
# for deleting what was added. The upload of a PDF alone may take six minutes, and
# NotebookLM's client tries again by itself.
RESTORE_WITHIN_SECONDS = 2400
STEP_WITHIN_SECONDS = 3000
# The same for a step of the check of one source, which a skill runs in a foreground call
# that is cut off at ten minutes.
CHECK_WITHIN_SECONDS = 300

# What a look that found no original to restore leaves the source.
_ENDS = {
    State.AMBIGUOUS: Outcome.AMBIGUOUS,
    State.GONE: Outcome.GONE,
    State.FAILED: Outcome.RETRY,
}


@dataclass
class Checked:
    """One source's report: how its check ended, why, and what was seen on the way."""

    slug: str
    title: str | None
    notebooklm_id: str | None
    # What put the source in the run: the sweep's own set, or a phase that named it.
    found_by: list[str]
    outcome: Outcome = Outcome.HEALTHY
    # Why the source is not simply healthy; None where it is.
    reason: str | None = None
    # What went wrong without changing the outcome.
    warnings: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    # Each source a restore added, or may have, that still stands in the notebook.
    left: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _Item:
    """One source under check."""

    done: Checked
    source: Identity
    look: Look | None = None

    @property
    def lost(self) -> bool:
        return self.look is not None and self.look.state is State.LOST


class _Run:
    """One run over the notebooks of one account."""

    def __init__(self, vault: Path, nblm: NotebookLM, runner: Runner) -> None:
        self.vault = vault
        self.nblm = nblm
        self.runner = runner
        self.started = time.monotonic()
        self.anomalies: list[dict[str, str]] = []
        self.notebooks: tuple[Notebook, ...] = ()
        self.sources: list[Source] = []
        # Every notebook id the vault's sources name.
        self.stored: frozenset[str] = frozenset()

    def read(self) -> str | None:
        """Read the vault's ids against the account's listing, and say why that tells
        nothing of any one notebook, where it does not."""
        try:
            self.notebooks = self.nblm.notebooks()
        except NotebookLMError as exc:
            return f"the account's notebooks could not be listed: {exc}"
        report, unread = list_notes(self.vault, "source", fields=MEMBERSHIP_FIELDS)
        notes: list[dict[str, Any]] = report["notes"]  # ty: ignore[invalid-assignment]
        self.anomalies += report["anomalies"]  # ty: ignore[unsupported-operator]
        if unread:
            return "the vault's sources could not be read"
        self.sources = [Source(n["slug"], n["frontmatter"]) for n in notes]
        self.stored = frozenset(s.notebook_id for s in self.sources if s.notebook_id)
        if self.stored and self.stored.isdisjoint(nb.id for nb in self.notebooks):
            return "the account lists no notebook the vault names"
        return None

    def item(self, slug: str, found_by: list[str]) -> _Item:
        """The source `slug` names, its check already ended where its note cannot say what
        to look for."""
        fields = (*MEMBERSHIP_FIELDS, "title", "url", "source_type")
        report, _ = list_notes(self.vault, "source", slug=slug, fields=fields)
        unread: list[dict[str, str]] = report["anomalies"]  # ty: ignore[invalid-assignment]
        self.anomalies += [a for a in unread if a not in self.anomalies]
        notes: list[dict[str, Any]] = report["notes"]  # ty: ignore[invalid-assignment]
        held = notes[0]["frontmatter"] if notes else {}

        def text(key: str) -> str | None:
            value = held.get(key)
            return value if isinstance(value, str) else None

        done = Checked(slug, text("title"), text("notebooklm_id"), found_by)
        if unread:
            why = "; ".join(a["error"] for a in unread)
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, f"the note could not be read: {why}"
        elif not notes:
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, "no source note holds this slug"
        elif not done.notebooklm_id:
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, "the note names no notebook"
        elif held.get("blocked") is True:
            done.warnings.append("the note is still `blocked`, though it names a notebook")
        return _Item(done, Identity(done.title, text("source_type"), text("url")))

    def look(self, item: _Item) -> None:
        """Look into the notebook, ending the check unless its original is to be restored."""
        done = item.done
        item.look = None
        if done.outcome is not Outcome.HEALTHY:
            return
        try:
            item.look = look(self.nblm, done.notebooklm_id or "", item.source, self.stored)
        except Exception as exc:  # noqa: BLE001
            # The other sources are none the worse for it.
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, broke(exc)
            return
        done.reason = item.look.reason
        if item.look.state in _ENDS:
            done.outcome = _ENDS[item.look.state]

    def restore(self, item: _Item, within: float, text: str | None = None) -> None:
        """Restore the original, where the look found it gone and it still is, starting no
        step later than `within` seconds from the run's start."""
        done = item.done
        if not item.lost:
            return
        seen = done.reason
        # It may have come back since, and a restore takes what it finds for its own.
        self.look(item)
        if done.outcome is not Outcome.HEALTHY:
            done.evidence["lost"] = seen
        if item.look is None or not item.lost:
            return
        done.evidence["lost"] = item.look.reason
        calls = Calls(self.runner)
        ended = restore(
            done.slug,
            item.source,
            done.notebooklm_id or "",
            vault=self.vault,
            nblm=self.nblm,
            calls=calls,
            stored=self.stored,
            until=self.started + within,
            text=text,
        )
        done.outcome = ended.outcome
        done.reason = ended.reason or item.look.reason
        done.warnings += ended.warnings
        done.evidence |= ended.evidence
        done.left, done.calls = ended.left, calls.records


def health(
    vault: Path,
    *,
    nblm: NotebookLM,
    runner: Runner,
    reported: Mapping[str, Sequence[str] | None],
) -> tuple[dict[str, Any], bool]:
    """The report of a run over the sources being read and those `reported`, and whether
    the run was stopped before it looked into any notebook.

    `reported` holds, for each of `PHASES`, the slugs it named, or None where the caller
    did not say. Restores go one at a time, so a run cut off leaves at most one notebook
    with a source unchecked.

    The report's `unreferenced` is None where no list could be made, which is not an
    account with no such notebook.
    """
    run = _Run(vault, nblm, runner)
    stopped = run.read()
    items: list[_Item] = []
    if stopped is None:
        found: dict[str, list[str]] = {
            s.slug: [_SWEEP] for s in run.sources if s.notebook_id and in_sweep_set(s.frontmatter)
        }
        for phase in PHASES:
            for slug in reported.get(phase) or ():
                by = found.setdefault(slug, [])
                if phase not in by:
                    by.append(phase)
        items = [run.item(slug, by) for slug, by in found.items()]
        with ThreadPoolExecutor(_WORKERS) as pool:
            list(pool.map(run.look, items))
        for item in items:
            if item.lost and time.monotonic() >= run.started + RESTORE_WITHIN_SECONDS:
                item.done.outcome = Outcome.RETRY
                item.done.evidence["lost"] = item.done.reason
                item.done.reason = "not restored: the run's time limit had passed"
            else:
                run.restore(item, STEP_WITHIN_SECONDS)
    return {
        "reports": {p: _said(reported.get(p)) for p in PHASES},
        "stopped": stopped,
        "counts": counts(run.sources, run.notebooks),
        "sources": [asdict(i.done) for i in items],
        "unreferenced": unreferenced(run.sources, run.notebooks),
        "anomalies": run.anomalies,
    }, stopped is not None


def check(
    vault: Path, slug: str, *, nblm: NotebookLM, runner: Runner, text: str | None = None
) -> tuple[dict[str, Any], bool]:
    """The report on the one source at `slug`, whatever its dispositions, and whether the
    run was stopped before it looked into the notebook.

    `text` is what `restore` adds in place of the page.
    """
    run = _Run(vault, nblm, runner)
    stopped = run.read()
    # What the vault's other notes hold is the sweep's to report.
    run.anomalies = run.anomalies if stopped else []
    sources: list[dict[str, Any]] = []
    if stopped is None:
        item = run.item(slug, [])
        run.look(item)
        run.restore(item, CHECK_WITHIN_SECONDS, text)
        sources = [asdict(item.done)]
    return {
        "stopped": stopped,
        "counts": counts(run.sources, run.notebooks),
        "sources": sources,
        "anomalies": run.anomalies,
    }, stopped is not None


def _said(slugs: Sequence[str] | None) -> list[str] | str:
    return "not_given" if slugs is None else list(slugs)
