"""Distil one source or Kindle book: what its reading taught, written into the knowledge base.

The order is what makes a run cut short safe. Everything is judged and composed before the
first write; the infographic and the concept notes are written, then the day's review, then
`distilled_in`, and only a source carrying that link loses its notebook. What is left
without it is ripe again on the next run, whose claims are held against what this one wrote.

The policy is the `kboat-distill` skill's, and the note's fields are the `kboat-notes`
skill's.
"""

import contextlib
import functools
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from kboat.concept.note import FormatError, Reading
from kboat.concept.store import create, rewrite
from kboat.concept.vocabulary import VOCABULARY_FILE, add_tag
from kboat.frontmatter import NOTE_READ_ERRORS, parse_frontmatter, repeated_keys, strip_frontmatter
from kboat.io_utils import atomic_write_bytes, file_present
from kboat.judgement import Calls, NotJudgedError, Talks
from kboat.lifecycle.core import Kindle, Source, compute_plan
from kboat.lifecycle.load import load_kindles, load_sources
from kboat.lock import VaultLockedError, VaultLockUnavailableError, vault_lock
from kboat.model_call import Runner, Talker
from kboat.nblm import Guide, NotebookLM, NotebookLMError, NotebookLMUnavailableError
from kboat.notebooks.original import Identity, State, look
from kboat.notebooks.restore import broke
from kboat.schema import (
    DIR_BY_TYPE,
    INFOGRAPHICS_DIR,
    KINDLE,
    REVIEWS_DIR,
    SOURCE,
    NoteSchema,
    review_link,
)
from kboat.studio.errors import clear_errors
from kboat.write import WROTE_A_NOTE, BadInputError, upsert

from .base import Base, BaseUnreadError, read_base
from .guides import Guides, GuideUnreadError, read_guides
from .judging import Addition, Creation, Extraction, Plan, judge
from .material import Material, UnreadableError, read_book, read_material
from .review import (
    NO_CLAIM_ADDED,
    OPENING_REVISED,
    PROVENANCE_ONLY,
    Section,
    append,
    noted,
    opened,
)

# How the `reason` of what was not distilled begins where a write or a lock stopped it, for
# whoever tells that from a page's words.
BUSY = "another distillation is running"
NOT_WRITTEN = "the vault was not written"
STOPPED_AFTER_REVIEW = "stopped after the review was written"
# How it begins where a deleted notebook was not cleared off the note.
STILL_NAMED = "the note still names it"


class UnknownSourceError(Exception):
    """No note stands at the slug, or it could not be read."""


class _StoppedError(Exception):
    """The reading ends here with nothing written."""


@dataclass(frozen=True)
class _Note:
    """The vault's note of what was read, whose `distilled_in` says that it is distilled."""

    schema: NoteSchema
    slug: str
    path: str
    # The whole note as it was read, where what was read is the note itself.
    text: str | None = None

    @property
    def link(self) -> str:
        return f"[[{self.path.removesuffix('.md')}|{self.schema.type} note]]"


@dataclass
class _Written:
    """What came of the writes to the knowledge base."""

    created: list[Creation]
    added: list[Addition]
    # Each note not written, as `{title, action, why}`.
    not_made: list[dict[str, str]]


def new_report(slug: str, *, dry_run: bool = False) -> dict[str, Any]:
    """The report on a source or book nothing has been done with yet."""
    return {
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
        "review": None,
        "guides": [],
        "calls": [],
    }


def distil_source(
    slug: str,
    *,
    vault: Path,
    knowledge: Path,
    today: str,
    judging: Talker,
    doubting: Runner,
    checking: Runner,
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
    dry_run: bool = False,
    guides: Sequence[Path] = (),
) -> dict[str, Any]:
    """Distil the source at `slug` and return its report.

    `judging` draws and places the claims, `doubting` checks what it wrote against the source,
    `checking` tells an article from a wall, and `guides` are the reader's guides to writing
    that `judging` is to follow. With `dry_run` nothing is written and the source need not be
    ripe. Raises `UnknownSourceError` where there is no such source to report on.

    Two distillations at once would make one concept twice, so a run holds a lock of its
    own on the knowledge base throughout. The vault lock is taken only once the model has
    judged, and a caller must hold neither.
    """
    report = new_report(slug, dry_run=dry_run)
    deciding, checks = Talks(judging, doubting), Calls(checking)
    with _reported(report, checks, deciding), _base_lock(knowledge, dry_run=dry_run):
        # Under the lock, since the run it waited out may have distilled this source.
        source, stored, unripe = _find(vault, slug, date.fromisoformat(today))
        report |= {"title": source.title, "url": source.url}
        if unripe is not None and not dry_run:
            raise _StoppedError(unripe)
        base, told = _base(knowledge), _guides(guides, report)
        with _opened(open_nblm) as nblm:
            material = _read(nblm, checks, vault, source, stored, report)
            note = _Note(SOURCE, source.slug, source.path)
            picture = functools.partial(_picture, nblm, source, report)
            if _distil(vault, today, note, deciding, material, base, told, report, picture):
                report["notebook"] = _retire(vault, nblm, source, today)
    return report


def distil_book(
    asin: str,
    *,
    vault: Path,
    knowledge: Path,
    today: str,
    judging: Talker,
    doubting: Runner,
    dry_run: bool = False,
    guides: Sequence[Path] = (),
) -> dict[str, Any]:
    """Distil the Kindle book at `asin` from the body of its note, as `distil_source` does a
    source from its notebook, and return a report with the same keys."""
    report = new_report(asin, dry_run=dry_run)
    deciding = Talks(judging, doubting)
    with _reported(report, deciding), _base_lock(knowledge, dry_run=dry_run):
        book = _find_book(vault, asin)
        report["title"] = book.title
        if not dry_run:
            if not book.is_ripe:
                raise _StoppedError("the book is not ripe for distillation")
            if book.repeated_keys:
                raise _StoppedError(_twice(book.repeated_keys))
        if not book.title:
            raise _StoppedError("the note has no title")
        try:
            text = (vault / book.path).read_text(encoding="utf-8")
            material = read_book(Reading(book.title, f"ASIN:{asin}"), strip_frontmatter(text))
        except (UnreadableError, FormatError, *NOTE_READ_ERRORS) as exc:
            raise _StoppedError(str(exc)) from exc
        base, told = _base(knowledge), _guides(guides, report)
        note = _Note(KINDLE, asin, book.path, text)
        _distil(vault, today, note, deciding, material, base, told, report)
    return report


@contextlib.contextmanager
def _reported(report: dict[str, Any], *made: Calls | Talks) -> Generator[None]:
    """Put in `report` why the run ended early, if it did, and the model calls it made."""
    try:
        yield
    except _StoppedError as stop:
        report["reason"] = str(stop)
    except UnknownSourceError:
        raise
    except Exception as exc:  # noqa: BLE001
        # What was written before it is in the report, and the phase has others to distil.
        report["reason"] = broke(exc)
    finally:
        report["calls"] = [record for calls in made for record in calls.records]


def _distil(
    vault: Path,
    today: str,
    note: _Note,
    talks: Talks,
    material: Material,
    base: Base,
    guides: Guides,
    report: dict[str, Any],
    picture: Callable[[], bytes | None] = lambda: None,
) -> bool:
    """Judge what was read and write it, with the infographic `picture` gives, and say
    whether `note` is stamped for it."""
    try:
        # Before the model is asked, and before a note is written that no review would tell of.
        opened(vault, today)
    except (OSError, UnicodeDecodeError) as exc:
        raise _StoppedError(f"the day's review could not be read: {exc}") from exc
    extraction, plan = _judge(talks, material, base, today, guides)
    report["warnings"] += plan.warnings
    if report["dry_run"]:
        _plan_report(report, note, material, extraction, plan)
        return False
    # Only now, since one asked for in this same run is still being made as the judging starts.
    image = picture()
    return _carry_out(vault, today, note, material, base, extraction, plan, report, image)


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
        return source, stored, _twice(source.repeated_keys)
    return source, stored, "the source is not ripe for distillation"


def _find_book(vault: Path, asin: str) -> Kindle:
    books, anomalies, unread = load_kindles(vault)
    folder = DIR_BY_TYPE["kindle"]
    if unread:
        why = next((a["error"] for a in anomalies if a["path"] == folder), "")
        raise _StoppedError(f"{folder} could not be read: {why}")
    book = next((b for b in books if b.slug == asin), None)
    if book is None:
        why = [a["error"] for a in anomalies if a["path"] == f"{folder}/{asin}.md"]
        raise UnknownSourceError(": ".join([f"no book's note to read at {asin}", *why]))
    return book


def _twice(keys: tuple[str, ...]) -> str:
    return f"the note names a key twice: {', '.join(keys)}"


@contextlib.contextmanager
def _base_lock(knowledge: Path, *, dry_run: bool) -> Generator[None]:
    if dry_run:
        # Reading alone needs no lock, and must be able to sit beside a real run.
        yield
        return
    try:
        with vault_lock(knowledge):
            yield
    except VaultLockedError as exc:
        raise _StoppedError(f"{BUSY}: {exc}") from exc
    except VaultLockUnavailableError as exc:
        raise _StoppedError(f"the knowledge base could not be locked: {exc}") from exc


def _base(knowledge: Path) -> Base:
    try:
        return read_base(knowledge)
    except BaseUnreadError as exc:
        raise _StoppedError(str(exc)) from exc


def _guides(paths: Sequence[Path], report: dict[str, Any]) -> Guides:
    try:
        guides = read_guides(paths)
    except GuideUnreadError as exc:
        raise _StoppedError(str(exc)) from exc
    report["guides"] = guides.used
    return guides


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
        report["notebook"] = found.shown()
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


def _judge(
    talks: Talks,
    material: Material,
    base: Base,
    today: str,
    guides: Guides,
) -> tuple[Extraction, Plan]:
    try:
        return judge(talks, material, base, today, guides.instructions)
    except NotJudgedError as exc:
        raise _StoppedError(f"the reading was not judged: {exc}") from exc


def _plan_report(
    report: dict[str, Any],
    note: _Note,
    material: Material,
    extraction: Extraction,
    plan: Plan,
) -> None:
    """What a run would write, each note with the text it would have."""
    report["outcome"] = "dry_run"
    report["created"] = [{"title": c.title, "why": c.why, "text": c.text} for c in plan.creations]
    report["appended"] = [
        {"title": a.title, "why": a.why, "text": a.compose(a.read)} for a in plan.additions
    ]
    written = _Written(plan.creations, plan.additions, [])
    section = _section(note, material, extraction, plan, written)
    report["review"] = {"path": None, "text": section.text}


def _carry_out(
    vault: Path,
    today: str,
    note: _Note,
    material: Material,
    base: Base,
    extraction: Extraction,
    plan: Plan,
    report: dict[str, Any],
    image: bytes | None,
) -> bool:
    """Write the plan and the review, and stamp `note` where nothing of it is left to write."""
    try:
        # Taken before the concept notes are written, though they lie outside the vault: a
        # vault held by another run would leave them told in no review.
        with vault_lock(vault):
            read = note.text
            if read is not None and (vault / note.path).read_text(encoding="utf-8") != read:
                # A passage added since would never be distilled once the note is stamped.
                raise BadInputError(f"{note.path} changed while it was judged")
            infographic = _keep(vault, note.slug, image, report) if image else None
            report["outcome"] = "left_ripe"
            written = _write_notes(base, plan, today)
            report["created"] = [{"title": c.title, "why": c.why} for c in written.created]
            report["appended"] = [{"title": a.title, "why": a.why} for a in written.added]
            report["not_made"] = written.not_made
            unfinished = [n["title"] for n in written.not_made if n["action"] != "provenance"]
            section = _section(note, material, extraction, plan, written)
            section.infographic = infographic
            review, twice = append(vault, today, section)
            if twice:
                report["warnings"].append("the day's review already held a section of this reading")
            report["review"] = {"path": f"{REVIEWS_DIR}/{review.name}", "text": section.text}
            if unfinished:
                report["reason"] = f"not every claim was written: {unfinished}"
                return False
            stamp(vault, note.schema, note.slug, {"distilled_in": review_link(today)}, today)
            report["outcome"] = "distilled"
    except (VaultLockedError, BadInputError, *NOTE_READ_ERRORS) as exc:
        told = STOPPED_AFTER_REVIEW if report["review"] else NOT_WRITTEN
        report["reason"] = f"{told}: {exc}"
        return False
    return True


def _picture(nblm: NotebookLM, source: Source, report: dict[str, Any]) -> bytes | None:
    """The notebook's infographic, or None where there is none to have."""
    try:
        return nblm.infographic(source.notebooklm_id or "")
    except Exception as exc:  # noqa: BLE001
        # Whatever it was, the reading is worth writing without its picture.
        report["warnings"].append(f"no infographic: {type(exc).__name__}: {exc}")
        return None


def _keep(vault: Path, slug: str, image: bytes, report: dict[str, Any]) -> str | None:
    """Save the infographic and return its file's name, or tell why it was not saved."""
    path = vault / INFOGRAPHICS_DIR / f"{slug}.png"
    try:
        atomic_write_bytes(path, image)
    except OSError as exc:
        report["warnings"].append(f"the infographic was not saved: {exc}")
        return None
    return path.name


def _write_notes(base: Base, plan: Plan, today: str) -> _Written:
    done = _Written([], [], [])

    def attempt(action: str, title: str, write: Callable[[], object]) -> bool:
        try:
            write()
        except Exception as exc:  # noqa: BLE001
            # Whatever it was, the review must still tell of the notes that were written.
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


def _section(
    note: _Note,
    material: Material,
    extraction: Extraction,
    plan: Plan,
    written: _Written,
) -> Section:
    placed = [c for item in (*written.created, *written.added) for c in item.claims]
    drawn = [extraction.claims[c] for c in placed]
    not_made = [
        f"{n['title']} — {n['action']} not made"
        for n in written.not_made
        if n["action"] != "provenance"
    ]
    return Section(
        material.reading,
        note.link,
        created=[c.title for c in written.created],
        appended=[_grown(a) for a in written.added],
        related=plan.related,
        # One the source states too is the source's, and needs no word of the dialogue.
        kept=[d.gist for d in drawn if d.dialogue == "as_stated" and not d.claim.grounded],
        corrected=[d.gist for d in drawn if d.dialogue == "corrected"],
        skipped=plan.skipped,
        uncreated=[
            *not_made,
            *plan.left,
            *extraction.set_aside,
        ],
        merges=plan.merges,
    )


def _grown(addition: Addition) -> str:
    if not addition.claims:
        return f"{addition.title} — {PROVENANCE_ONLY if addition.provenance else NO_CLAIM_ADDED}"
    entry = noted(addition.title, addition.added)
    return f"{entry} — {OPENING_REVISED}" if addition.revised else entry


def stamp(vault: Path, schema: NoteSchema, slug: str, fields: dict[str, Any], today: str) -> None:
    """Set `fields` on the note that stands at `slug`.

    Raises `BadInputError`, or what a note's read raises, where they were not set. The caller
    holds the vault lock.
    """
    path = f"{DIR_BY_TYPE[schema.type]}/{slug}.md"
    # `upsert` would make a note where the reader has just removed one.
    if not file_present(vault / path):
        raise BadInputError(f"{path} is gone")
    result = upsert(schema, vault, {"slug": slug, "fields": fields}, today=today)
    if result["status"] not in WROTE_A_NOTE:
        raise BadInputError(f"the note was not written: {result}")


def _told_if_it_breaks[**P](
    discard: Callable[P, dict[str, str | None]],
) -> Callable[P, dict[str, str | None]]:
    """Have an unforeseen error of `discard` told as a notebook left to clean up."""

    @functools.wraps(discard)
    def told(*args: P.args, **kwargs: P.kwargs) -> dict[str, str | None]:
        try:
            return discard(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            return {"state": "discard_failed", "reason": broke(exc)}

    return told


# What clears a quiz off a note.
NO_QUIZ: dict[str, Any] = {
    "quiz_id": None,
    "quiz_dropped": False,
    "quiz_completed_dates": None,
    "quiz_checked_date": None,
}


@_told_if_it_breaks
def _retire(vault: Path, nblm: NotebookLM, source: Source, today: str) -> dict[str, str | None]:
    """Discard the notebook of a source just distilled, unless its note says to keep it or
    its quiz holds it."""
    # Read now, since the reader may have ticked `keep` while the run went on.
    retained = _retained(vault, source)
    if retained is not None:
        return {"state": "retained", "reason": retained}
    return _discard(vault, nblm, source, today)


def _retained(vault: Path, source: Source, *, quizzed: bool = False) -> str | None:
    """Why the notebook stays, by the note as it is now, or None where it goes.

    A quiz holds it unless `quizzed` says that the reader is done with that.
    """
    text = (vault / source.path).read_text(encoding="utf-8")
    if repeated := repeated_keys(text):
        # Which line was meant is not known, and the note would not let go of the notebook.
        return _twice(tuple(repeated))
    held = parse_frontmatter(text)
    if held.get("quiz_id") and not quizzed:
        return "its quiz is not done with"
    if not held.get("distilled_in"):
        # Cleared since the run began, to have the source distilled again.
        return "the note says no more that it is distilled"
    if held.get("keep") is True:
        return "the source is marked `keep`"
    if (
        held.get("distill") is not True
        or held.get("dismiss") is True
        or held.get("notebooklm_id") != source.notebooklm_id
    ):
        return "the note changed under the run"
    return None


@_told_if_it_breaks
def discard_reviewed(
    vault: Path, nblm: NotebookLM, source: Source, today: str
) -> dict[str, str | None]:
    """Discard the notebook of a distilled source whose quiz is done with, unless its note
    says to keep it, and say what became of it as `discard_dismissed` does."""
    retained = _retained(vault, source, quizzed=True)
    if retained is not None:
        return {"state": "retained", "reason": retained}
    return _discard(vault, nblm, source, today)


@_told_if_it_breaks
def discard_dismissed(
    vault: Path, nblm: NotebookLM, slug: str, today: str
) -> dict[str, str | None]:
    """Discard the notebook of a dismissed source past its cooldown, and say what became of
    it as `{state, reason}`.

    The note is read again first, since the reader may have changed it since it was listed.
    The caller holds no vault lock.
    """
    sources, anomalies, _ = load_sources(vault)
    listed_still = compute_plan(sources, date.fromisoformat(today)).dismiss_discard
    source = next((s for s in listed_still if s.slug == slug), None)
    if source is None:
        folder = DIR_BY_TYPE["source"]
        for unread in anomalies:
            if unread["path"] in (folder, f"{folder}/{slug}.md"):
                why = f"{unread['path']} could not be read: {unread['error']}"
                return {"state": "discard_failed", "reason": why}
        return {"state": "retained", "reason": "the note changed under the run"}
    return _discard(vault, nblm, source, today)


def _discard(vault: Path, nblm: NotebookLM, source: Source, today: str) -> dict[str, str | None]:
    """Delete the notebook and clear it off the note. What fails is left to clean up."""
    try:
        nblm.delete_notebook(source.notebooklm_id or "")
    except NotebookLMError as exc:
        return {"state": "discard_failed", "reason": str(exc)}
    try:
        with vault_lock(vault):
            # The errors first, since the note still naming the quiz has the next run come back.
            clear_errors(vault, source.slug)
            # A quiz's id names nothing without its notebook.
            stamp(vault, SOURCE, source.slug, {"notebooklm_id": None} | NO_QUIZ, today)
    except (VaultLockedError, BadInputError, *NOTE_READ_ERRORS) as exc:
        return {"state": "discarded", "reason": f"{STILL_NAMED}: {exc}"}
    return {"state": "discarded", "reason": None}
