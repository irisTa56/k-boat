"""Distil one source: what its reading taught, written into the knowledge base.

The order is what makes a run cut short safe. Everything is judged and composed before the
first write; the concept notes are written, then the day's review, then `distilled_date`,
and only a source carrying that date loses its notebook. A source left without it is ripe
again on the next run, whose claims are held against what this one wrote.

The policy is the `kboat-distill` skill's, and the note's fields are the `kboat-notes`
skill's.
"""

import contextlib
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from kboat.concept.note import FormatError, NoteShapeError, Reading
from kboat.concept.store import (
    NoteChangedError,
    NotLandedError,
    TitleTakenError,
    create,
    rewrite,
)
from kboat.concept.vocabulary import VOCABULARY_FILE, add_tag
from kboat.frontmatter import NOTE_READ_ERRORS, parse_frontmatter
from kboat.io_utils import file_present
from kboat.judgement import Calls, NotJudgedError
from kboat.lifecycle.core import Source, compute_plan
from kboat.lifecycle.load import load_sources
from kboat.lock import VaultLockedError, VaultLockUnavailableError, vault_lock
from kboat.model_call import Runner
from kboat.nblm import Guide, NotebookLM, NotebookLMError, NotebookLMUnavailableError
from kboat.notebooks.original import Identity, State, look
from kboat.schema import DIR_BY_TYPE, REVIEWS_DIR, SOURCE
from kboat.write import WROTE_A_NOTE, BadInputError, upsert

from .base import Base, BaseUnreadError, read_base
from .judging import Addition, Creation, Extraction, Plan, extract, reconcile
from .material import Material, UnreadableError, read_material
from .review import (
    NO_CLAIM_ADDED,
    OPENING_REVISED,
    PROVENANCE_ONLY,
    Listed,
    Section,
    append,
    listed,
    noted,
    take_out,
)

# What can keep one write from landing, a note changed under the run among them.
_NOT_WRITTEN = (
    OSError,
    UnicodeDecodeError,
    FormatError,
    NoteShapeError,
    NoteChangedError,
    NotLandedError,
    TitleTakenError,
)


class UnknownSourceError(Exception):
    """No source note stands at the slug, or it could not be read."""


class _StoppedError(Exception):
    """The source ends here with nothing written."""


@dataclass
class _Written:
    """What came of the writes to the knowledge base."""

    created: list[Creation]
    added: list[Addition]
    # Each note not written, as `{title, action, why}`.
    not_made: list[dict[str, str]]


def distil_source(
    slug: str,
    *,
    vault: Path,
    knowledge: Path,
    today: str,
    judging: Runner,
    checking: Runner,
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
    dry_run: bool,
) -> dict[str, Any]:
    """Distil the source at `slug` and return its report.

    `judging` draws and places the claims, `checking` tells an article from a wall. With
    `dry_run` nothing is written and the source need not be ripe. Raises
    `UnknownSourceError` where there is no such source to report on.

    Where an earlier run put notes off, this one makes those its review still lists and
    settles the source.

    Two distillations at once would make one concept twice, so a run holds a lock of its
    own on the knowledge base throughout. The vault lock is taken only once the model has
    judged, and a caller must not hold it.
    """
    report: dict[str, Any] = {
        "slug": slug,
        "title": None,
        "url": None,
        "dry_run": dry_run,
        "outcome": "not_distilled",
        "reason": None,
        "warnings": [],
        "notebook": None,
        "created": [],
        "appended": [],
        "not_made": [],
        "deferred": [],
        "review": None,
        "calls": [],
    }
    deciding, checks = Calls(judging), Calls(checking)
    try:
        # Reading alone needs no lock, and a dry run must be able to sit beside a real one.
        with contextlib.nullcontext() if dry_run else _base_lock(knowledge):
            # Under the lock, since the run it waited out may have distilled this source.
            source, stored, unripe = _find(vault, slug, date.fromisoformat(today))
            report |= {"title": source.title, "url": source.url}
            if unripe is not None and not dry_run:
                raise _StoppedError(unripe)
            base = _base(knowledge)
            with _opened(open_nblm) as nblm:
                material = _read(nblm, checks, vault, source, stored, report)
                found = _listed(vault, material.reading)
                extraction, plan = _judge(deciding, material, base, today, found)
                report["warnings"] += plan.warnings
                report["deferred"] = [{"title": d.title, "about": d.about} for d in plan.deferred]
                if dry_run:
                    _plan_report(report, material, extraction, plan, found)
                    return report
                _carry_out(
                    vault, today, nblm, source, material, base, extraction, plan, found, report
                )
    except _StoppedError as stop:
        report["reason"] = str(stop)
    finally:
        report["calls"] = checks.records + deciding.records
    return report


def _find(vault: Path, slug: str, today: date) -> tuple[Source, frozenset[str], str | None]:
    """The source, every notebook id the vault stores, and why the source is not ripe."""
    sources, anomalies, unread = load_sources(vault)
    folder = DIR_BY_TYPE["source"]
    if unread:
        why = next((a["error"] for a in anomalies if a["path"] == folder), "")
        raise _StoppedError(f"{folder} could not be read: {why}")
    source = next((s for s in sources if s.slug == slug), None)
    if source is None:
        why = [a["error"] for a in anomalies if a["path"] == f"{folder}/{slug}.md"]
        raise UnknownSourceError(": ".join([f"no source note to read at {slug}", *why]))
    stored = frozenset(s.notebooklm_id for s in sources if s.notebooklm_id)
    plan = compute_plan(sources, today)
    if any(s.slug == slug for s in plan.ripe):
        return source, stored, None
    if source.repeated_keys:
        return source, stored, f"the note names a key twice: {', '.join(source.repeated_keys)}"
    return source, stored, "the source is not ripe for distillation"


@contextlib.contextmanager
def _base_lock(knowledge: Path) -> Generator[None]:
    try:
        with vault_lock(knowledge):
            yield
    except VaultLockedError as exc:
        raise _StoppedError(f"another distillation is running: {exc.holder}") from exc
    except VaultLockUnavailableError as exc:
        raise _StoppedError(f"the knowledge base could not be locked: {exc}") from exc


def _base(knowledge: Path) -> Base:
    try:
        return read_base(knowledge)
    except BaseUnreadError as exc:
        raise _StoppedError(str(exc)) from exc


@contextlib.contextmanager
def _opened(
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
) -> Generator[NotebookLM]:
    try:
        with open_nblm() as nblm:
            yield nblm
    except NotebookLMUnavailableError as exc:
        raise _StoppedError(f"NotebookLM could not be opened: {exc}") from exc


def _read(
    nblm: NotebookLM,
    calls: Calls,
    vault: Path,
    source: Source,
    stored: frozenset[str],
    report: dict[str, Any],
) -> Material:
    notebook_id = source.notebooklm_id
    if notebook_id is None:
        raise _StoppedError("the note names no notebook")
    if not source.title or not source.url:
        raise _StoppedError("the note has no title or no url")
    identity = Identity(source.title, source.source_type, source.url)
    found = look(nblm, notebook_id, identity, stored)
    if found.state is not State.FOUND:
        report["notebook"] = {"state": found.state.name.lower(), "reason": found.reason}
    try:
        reading = Reading(source.title, source.url)
        guide = _guide(vault, source)
        material = read_material(nblm, calls, notebook_id, found, identity, reading, guide)
    except (UnreadableError, FormatError, *NOTE_READ_ERRORS) as exc:
        raise _StoppedError(str(exc)) from exc
    report["warnings"] += material.unread
    return material


def _guide(vault: Path, source: Source) -> Guide:
    """The account of the source its note keeps."""
    held = parse_frontmatter((vault / source.path).read_text(encoding="utf-8"))
    summary, topics = held.get("summary"), held.get("topics")
    return Guide(
        summary if isinstance(summary, str) else "",
        tuple(t for t in topics if isinstance(t, str)) if isinstance(topics, list) else (),
    )


def _listed(vault: Path, reading: Reading) -> Listed | None:
    try:
        return listed(vault, reading)
    except (OSError, UnicodeDecodeError) as exc:
        raise _StoppedError(f"the reviews could not be read: {exc}") from exc


def _judge(
    calls: Calls, material: Material, base: Base, today: str, found: Listed | None
) -> tuple[Extraction, Plan]:
    # A listed note made since, by whatever hand, asks for nothing more.
    approved = None
    if found is not None:
        approved = [title for title in found.titles if base.held_as(title) is None]
    try:
        extraction = extract(calls, material, base, approved)
        return extraction, reconcile(calls, material, base, extraction, today, approved)
    except NotJudgedError as exc:
        raise _StoppedError(f"the reading was not judged: {exc}") from exc


def _plan_report(
    report: dict[str, Any],
    material: Material,
    extraction: Extraction,
    plan: Plan,
    found: Listed | None,
) -> None:
    """What a run would write, each note with the text it would have."""
    report["outcome"] = "dry_run"
    report["created"] = [{"title": c.title, "why": c.why, "text": c.text} for c in plan.creations]
    report["appended"] = [
        {"title": a.title, "why": a.why, "text": a.compose(a.read)} for a in plan.additions
    ]
    written = _Written(plan.creations, plan.additions, [])
    section = _section(material, extraction, plan, written, found)
    report["review"] = {"path": None, "text": section.text}


def _carry_out(
    vault: Path,
    today: str,
    nblm: NotebookLM,
    source: Source,
    material: Material,
    base: Base,
    extraction: Extraction,
    plan: Plan,
    found: Listed | None,
    report: dict[str, Any],
) -> None:
    try:
        # Taken before the concept notes are written, though they lie outside the vault: a
        # vault held by another run would leave them told in no review.
        with vault_lock(vault):
            written = _write_notes(base, plan, today)
            report["outcome"] = "left_ripe"
            report["created"] = [{"title": c.title, "why": c.why} for c in written.created]
            report["appended"] = [{"title": a.title, "why": a.why} for a in written.added]
            report["not_made"] = written.not_made
            unfinished = [n["title"] for n in written.not_made if n["action"] != "provenance"]
            section = _section(material, extraction, plan, written, found)
            if append(vault, today, section) and found is None:
                report["warnings"].append("the day's review already held a section of this source")
            report["review"] = {"path": f"{REVIEWS_DIR}/{today}.md", "text": section.text}
            if unfinished or plan.deferred:
                report["reason"] = (
                    f"not every claim was written: {unfinished + [d.title for d in plan.deferred]}"
                )
                return
            _stamp(vault, source, {"distilled_date": today}, today)
            report["outcome"] = "distilled"
            if found is not None:
                _take_out(found, material.reading, report)
            # Read now, since the reader may have ticked `keep` while the run went on.
            retained = _retained(vault, source)
    except (VaultLockedError, BadInputError, *NOTE_READ_ERRORS) as exc:
        told = (
            "stopped after the review was written"
            if report["review"]
            else "the vault was not written"
        )
        report["reason"] = f"{told}: {exc}"
        return
    if retained is not None:
        report["notebook"] = {"state": "retained", "reason": retained}
        return
    report["notebook"] = _discard(vault, nblm, source, today)


def _write_notes(base: Base, plan: Plan, today: str) -> _Written:
    done = _Written([], [], [])

    def attempt(action: str, title: str, write: Callable[[], object]) -> bool:
        try:
            write()
        except _NOT_WRITTEN as exc:
            why = f"{type(exc).__name__}: {exc}"
            done.not_made.append({"title": title, "action": action, "why": why})
            return False
        return True

    recorded: set[str] = set()

    def make(creation: Creation) -> None:
        # The vocabulary first, so that no note carries a tag it does not hold.
        for new in creation.new_tags:
            if new.tag not in recorded:
                path = base.root / VOCABULARY_FILE

                def adding(text: str, new: Any = new) -> str:
                    on = date.fromisoformat(today)
                    return add_tag(text, new.tag, new.family, new.reason, on)

                rewrite(path, path.read_text(encoding="utf-8"), adding)
                recorded.add(new.tag)
        create(base.root, creation.title, creation.text)

    for creation in plan.creations:
        if attempt("create", creation.title, lambda c=creation: make(c)):
            done.created.append(creation)
    for addition in plan.additions:
        action = "append" if addition.claims else "provenance"
        path = base.path(addition.title)
        if attempt(
            action, addition.title, lambda a=addition, p=path: rewrite(p, a.read, a.compose)
        ):
            done.added.append(addition)
    return done


def _take_out(found: Listed, reading: Reading, report: dict[str, Any]) -> None:
    try:
        take_out(found, reading)
    except (OSError, UnicodeDecodeError) as exc:
        report["warnings"].append(f"the list dealt with still stands in {found.path.name}: {exc}")


def _section(
    material: Material,
    extraction: Extraction,
    plan: Plan,
    written: _Written,
    found: Listed | None,
) -> Section:
    placed = [c for item in (*written.created, *written.added) for c in item.claims]
    drawn = [extraction.claims[c] for c in placed]
    not_made = [
        f"{n['title']} — {n['action']} not made"
        for n in written.not_made
        if n["action"] != "provenance"
    ]
    # The next run makes nothing the list does not name.
    unmade = [c for c in plan.creations if c not in written.created] if plan.deferred else []
    return Section(
        material.reading,
        plan.summary,
        created=[c.title for c in written.created],
        deferred=[noted(d.title, d.about) for d in (*unmade, *plan.deferred)],
        appended=[_grown(a) for a in written.added],
        related=plan.related,
        # One the source states too is the source's, and needs no word of the dialogue.
        kept=[d.gist for d in drawn if d.dialogue == "as_stated" and not d.claim.grounded],
        corrected=[d.gist for d in drawn if d.dialogue == "corrected"],
        skipped=plan.skipped,
        candidates=[
            *not_made,
            *plan.left,
            *extraction.set_aside,
        ],
        merges=plan.merges,
        continues=found.day if found is not None else None,
    )


def _grown(addition: Addition) -> str:
    if not addition.claims:
        return f"{addition.title} — {PROVENANCE_ONLY if addition.provenance else NO_CLAIM_ADDED}"
    entry = noted(addition.title, addition.added)
    return f"{entry} — {OPENING_REVISED}" if addition.revised else entry


def _stamp(vault: Path, source: Source, fields: dict[str, Any], today: str) -> None:
    # `upsert` would make a note where the reader has just removed one.
    if not file_present(vault / source.path):
        raise BadInputError("the source's note is gone")
    result = upsert(SOURCE, vault, {"slug": source.slug, "fields": fields}, today=today)
    if result["status"] not in WROTE_A_NOTE:
        raise BadInputError(f"the note was not written: {result}")


def _retained(vault: Path, source: Source) -> str | None:
    """Why the notebook stays, by the note as it is now, or None where it goes."""
    held = parse_frontmatter((vault / source.path).read_text(encoding="utf-8"))
    if held.get("keep") is True:
        return "the source is marked `keep`"
    if (
        held.get("distill") is not True
        or held.get("dismiss") is True
        or held.get("notebooklm_id") != source.notebooklm_id
    ):
        return "the note changed under the run"
    return None


def _discard(vault: Path, nblm: NotebookLM, source: Source, today: str) -> dict[str, str | None]:
    """Delete the notebook and clear it off the note. What fails is left to clean up."""
    try:
        nblm.delete_notebook(source.notebooklm_id or "")
    except NotebookLMError as exc:
        return {"state": "discard_failed", "reason": str(exc)}
    try:
        with vault_lock(vault):
            _stamp(vault, source, {"notebooklm_id": None}, today)
    except (VaultLockedError, BadInputError, *NOTE_READ_ERRORS) as exc:
        return {"state": "discarded", "reason": f"the note still names it: {exc}"}
    return {"state": "discarded", "reason": None}
