"""See whether sources' notebooks still hold their originals, and restore one asked for.

The vault is only read, and `health` and `check` change nothing in NotebookLM either. The
one change `restore` makes there is a source added back into the notebook that lost it, or
that source deleted again (`kboat.notebooks.restore`); no notebook is made or deleted.
"""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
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
from kboat.notebooks.original import Identity, State, look
from kboat.notebooks.restore import Outcome, add_back, broke

_WORKERS = 4

# How long after its start a restore still starts a step. A skill runs it in a foreground
# call that is cut off at ten minutes, and the rest is for the last step and for deleting
# what was added: the upload of a PDF alone may take six, and NotebookLM's client tries
# again by itself.
RESTORE_WITHIN_SECONDS = 300

# What a look leaves the source.
_ENDS = {
    State.FOUND: Outcome.HEALTHY,
    State.LOST: Outcome.LOST,
    State.AMBIGUOUS: Outcome.AMBIGUOUS,
    State.GONE: Outcome.GONE,
    State.FAILED: Outcome.RETRY,
}


@dataclass
class Checked:
    """One source's report: how the look into its notebook ended, and why."""

    slug: str
    title: str | None
    notebooklm_id: str | None
    outcome: Outcome = Outcome.HEALTHY
    # Why the source is not simply healthy; None where it is.
    reason: str | None = None
    # What went wrong without changing the outcome.
    warnings: list[str] = field(default_factory=list)


@dataclass
class Restored(Checked):
    """The same of a source whose original was to be restored, and what was seen on the way."""

    evidence: dict[str, Any] = field(default_factory=dict)
    # Each source the restore added, or may have, that still stands in the notebook.
    left: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)


class _Run:
    """One run over the notebooks of one account."""

    def __init__(self, vault: Path, nblm: NotebookLM) -> None:
        self.vault = vault
        self.nblm = nblm
        self.anomalies: list[dict[str, str]] = []
        self.notebooks: tuple[Notebook, ...] = ()
        self.listed_at = datetime.now(UTC)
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

    def look[T: Checked](self, slug: str, kind: Callable[..., T]) -> tuple[T, Identity]:
        """The report, of `kind`, on a look into the notebook of the source `slug` names, and
        what its note says of the original."""
        fields = (*MEMBERSHIP_FIELDS, "title", "url", "source_type")
        report, _ = list_notes(self.vault, "source", slug=slug, fields=fields)
        unread: list[dict[str, str]] = report["anomalies"]  # ty: ignore[invalid-assignment]
        self.anomalies += [a for a in unread if a not in self.anomalies]
        notes: list[dict[str, Any]] = report["notes"]  # ty: ignore[invalid-assignment]
        held = notes[0]["frontmatter"] if notes else {}

        def text(key: str) -> str | None:
            value = held.get(key)
            return value if isinstance(value, str) else None

        done = kind(slug, text("title"), text("notebooklm_id"))
        source = Identity(done.title, text("source_type"), text("url"))
        if held.get("blocked") is True and done.notebooklm_id:
            done.warnings.append("the note is still `blocked`, though it names a notebook")
        if unread:
            why = "; ".join(a["error"] for a in unread)
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, f"the note could not be read: {why}"
        elif not notes:
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, "no source note holds this slug"
        elif not done.notebooklm_id:
            done.outcome, done.reason = Outcome.NEEDS_HUMAN, "the note names no notebook"
        else:
            try:
                found = look(self.nblm, done.notebooklm_id, source, self.stored)
            except Exception as exc:  # noqa: BLE001
                # The other sources are none the worse for it.
                done.outcome, done.reason = Outcome.NEEDS_HUMAN, broke(exc)
            else:
                done.outcome = _ENDS[found.state]
                done.reason = found.reason
        return done, source

    def report(self, done: list[Checked]) -> dict[str, Any]:
        return {
            "stopped": None,
            "counts": counts(self.sources, self.notebooks),
            "sources": [asdict(d) for d in done],
            "anomalies": self.anomalies,
        }


def health(vault: Path, *, nblm: NotebookLM) -> tuple[dict[str, Any], bool]:
    """The report of a look into the notebook of every source being read that nothing else
    watches, and whether the run was stopped before it looked into any.

    The report's `unreferenced` is None where no list could be made, which is not an
    account with no such notebook.
    """
    run = _Run(vault, nblm)
    stopped = run.read()
    slugs = [s.slug for s in run.sources if s.notebook_id and in_sweep_set(s.frontmatter)]
    done: list[Checked] = []
    if stopped is None:
        with ThreadPoolExecutor(_WORKERS) as pool:
            done = [d for d, _ in pool.map(lambda slug: run.look(slug, Checked), slugs)]
    report = run.report(done) | {
        "stopped": stopped,
        "unreferenced": unreferenced(run.sources, run.notebooks, listed_at=run.listed_at),
    }
    return report, stopped is not None


def check(vault: Path, slug: str, *, nblm: NotebookLM) -> tuple[dict[str, Any], bool]:
    """The report of a look into the notebook of the one source at `slug`, whatever its
    dispositions, and whether the run was stopped before it."""
    return _one(_Run(vault, nblm), lambda run: run.look(slug, Checked)[0])


def restore(
    vault: Path, slug: str, *, nblm: NotebookLM, runner: Runner, text: str | None = None
) -> tuple[dict[str, Any], bool]:
    """The same of the original of the source at `slug` added back, where the look finds it
    gone. `text` is what is added in place of the page."""
    until = time.monotonic() + RESTORE_WITHIN_SECONDS

    def restored(run: _Run) -> Checked:
        done, source = run.look(slug, Restored)
        if done.outcome is not Outcome.LOST:
            return done
        calls = Calls(runner)
        ended = add_back(
            slug,
            source,
            done.notebooklm_id or "",
            vault=vault,
            nblm=nblm,
            calls=calls,
            stored=run.stored,
            until=until,
            text=text,
        )
        done.evidence = {"lost": done.reason, **ended.evidence}
        done.outcome = ended.outcome
        done.reason = ended.reason or done.reason
        done.warnings += ended.warnings
        done.left, done.calls = ended.left, calls.records
        return done

    return _one(_Run(vault, nblm), restored)


def _one(run: _Run, take: Callable[[_Run], Checked]) -> tuple[dict[str, Any], bool]:
    """The report on the one source `take` takes, and whether the run was stopped before."""
    stopped = run.read()
    if stopped is not None:
        return run.report([]) | {"stopped": stopped}, True
    # What the vault's other notes hold is the sweep's to report.
    run.anomalies = []
    return run.report([take(run)]), False
