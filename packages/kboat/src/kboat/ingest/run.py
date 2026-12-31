"""Ingest one captured URL, a web page or a PDF: its source note, and the notebook it gets.

The note is written before the notebook exists, so a run cut short leaves a source the
next one completes, and a notebook is kept only once the note names it: nothing else
refers to it, so one left behind would be lost. A PDF's file is saved ahead of both, and
a file already at its name is used rather than replaced, since a person may have put it
there.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum, auto
from pathlib import Path
from typing import Any, NoReturn

import httpx

from kboat.canonical import canonical_url
from kboat.ingest.judgement import Description, choose_pdf_title, choose_title, describe
from kboat.ingest.page import Page, PageKind, fetch_page
from kboat.ingest.pdf import UnusablePdfError, pdf_stands, read_head
from kboat.io_utils import atomic_write_bytes, unread_dir
from kboat.json_text import display_text
from kboat.judgement import Calls, NotJudgedError, judge_article, judge_extraction
from kboat.lock import VaultLockedError, vault_lock
from kboat.naming import note_slug
from kboat.nblm import (
    Guide,
    NotebookLM,
    NotebookLMError,
    RefusedUrlError,
    Waited,
    WaitStatus,
)
from kboat.note.listing import list_notes
from kboat.schema import PDFS_DIR, SOURCE
from kboat.write import WROTE_A_NOTE, BadInputError, upsert


class Outcome(StrEnum):
    """How one capture ended. The capture itself is kept after the last two alone."""

    INGESTED = auto()
    # A note already at the slug settled it, and nothing was fetched or written.
    ALREADY_INGESTED = auto()
    ALREADY_BLOCKED = auto()
    ALREADY_DISMISSED = auto()
    ALREADY_DISTILLED = auto()
    # In the DLQ, for `kboat-rescue`.
    BLOCKED = auto()
    # A PDF NotebookLM could not process: its file is kept, and it gets no notebook.
    REJECTED = auto()
    # A PDF whose extracted text cannot be used: its file and its notebook are kept.
    UNREADABLE = auto()
    # A passing failure, which the next run may not meet.
    RETRY = auto()
    # No run clears it.
    NEEDS_HUMAN = auto()


# The outcomes after which no note stands for the capture yet, so it is to be kept.
UNSETTLED = frozenset({Outcome.RETRY, Outcome.NEEDS_HUMAN})


@dataclass
class Ingest:
    """One capture's report: how it ended, why, and what was seen on the way."""

    url: str
    slug: str
    outcome: Outcome = Outcome.INGESTED
    # Why the source is not there to be read and asked about; None where it is.
    reason: str | None = None
    # What went wrong without changing the outcome.
    warnings: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)


class _StoppedError(Exception):
    """The item ends here, with this outcome and reason."""

    def __init__(self, outcome: Outcome, reason: str | None) -> None:
        super().__init__(reason)
        self.outcome = outcome
        self.reason = reason


def ingest_page(
    url: str,
    link_text: str,
    *,
    vault: Path,
    today: str,
    http: httpx.Client,
    nblm: NotebookLM,
    calls: Calls,
    rebuild: bool = False,
) -> Ingest:
    """Ingest the page or PDF at `url`, captured under `link_text`.

    `rebuild` builds the notebook for a source whose note stands without one, a distilled
    source among them: the note says what it is and keeps its title.

    Takes the vault lock for each note write and not between them, since the notebook
    takes minutes; a caller must not hold it. Raises `ValueError` for a `url` that
    `note_slug` can give no slug.
    """
    done = Ingest(url, note_slug(url))
    run = _Run(done, vault=vault, today=today, http=http, nblm=nblm, calls=calls, rebuild=rebuild)
    try:
        run.ingest(" ".join(display_text(link_text).split()) or url)
    except _StoppedError as stop:
        done.outcome, done.reason = stop.outcome, stop.reason
    return done


@dataclass
class _Run:
    done: Ingest
    vault: Path
    today: str
    http: httpx.Client
    nblm: NotebookLM
    calls: Calls
    rebuild: bool

    @property
    def file(self) -> Path:
        """Where a PDF source's file stands."""
        return self.vault / PDFS_DIR / f"{self.done.slug}.pdf"

    def ingest(self, link_text: str) -> None:
        self._stop_on_a_settled_note()
        identity = self._held_identity() if self.rebuild else self._identity(link_text)
        self._keep_reading_link(identity)
        self._write(identity)
        notebook_id = self._notebooklm(
            "create", lambda: self.nblm.create_notebook(identity["title"])
        )
        kept = False
        try:
            self._fill(notebook_id, identity)
            kept = True
        finally:
            if not kept:
                self._delete(notebook_id)

    def _note(self, *fields: str) -> tuple[dict[str, Any] | None, object]:
        """These fields of the note at the slug, None where none stands there, and what
        could not be read of it."""
        report, _ = list_notes(self.vault, "source", slug=self.done.slug, fields=fields)
        notes = report["notes"]
        held = notes[0]["frontmatter"] if isinstance(notes, list) and notes else None
        return held, report["anomalies"]

    def _stop_on_a_settled_note(self) -> None:
        """Stop where the note at the slug settles the capture, or cannot be read to say."""
        held, unread = self._note("url", "blocked", "dismiss", "distilled_in", "notebooklm_id")
        if unread:
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"the note could not be read: {unread}")
        if held is None:
            return
        stored = held.get("url")
        if not isinstance(stored, str) or canonical_url(stored) != canonical_url(self.done.url):
            raise _StoppedError(
                Outcome.NEEDS_HUMAN, f"the note at this slug holds another url: {stored!r}"
            )
        notebook = held.get("notebooklm_id")
        for settled, outcome in (
            (held.get("blocked") is True, Outcome.ALREADY_BLOCKED),
            (held.get("dismiss") is True, Outcome.ALREADY_DISMISSED),
            (
                held.get("distilled_in") and not notebook and not self.rebuild,
                Outcome.ALREADY_DISTILLED,
            ),
            (notebook, Outcome.ALREADY_INGESTED),
        ):
            if settled:
                raise _StoppedError(outcome, None)

    def _held_identity(self) -> dict[str, Any]:
        """What a rebuild builds from, which is all on the note and its file."""
        held, _ = self._note("title", "source_type")
        title, source_type = (held or {}).get("title"), (held or {}).get("source_type")
        if not isinstance(title, str) or source_type not in ("web_page", "pdf"):
            raise _StoppedError(Outcome.NEEDS_HUMAN, "no note with a title and a type to rebuild")
        if source_type == "pdf" and not self._file_stands():
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"no file at {PDFS_DIR}/{self.file.name}")
        return self._as(source_type, title)

    def _keep_reading_link(self, identity: dict[str, Any]) -> None:
        """Leave a link the reader has moved on, which says how far they have read."""
        held, _ = self._note("source_type", "reading_link")
        link = (held or {}).get("reading_link")
        same_type = (held or {}).get("source_type") == identity["source_type"]
        if same_type and link and link != self.done.url:
            identity["reading_link"] = link

    def _identity(self, link_text: str) -> dict[str, Any]:
        """What the capture is, asking the site unless the note and its file say already."""
        held, _ = self._note("source_type")
        if (held or {}).get("source_type") == "pdf" and self._file_stands():
            return self._as("pdf", self._pdf_title(link_text))
        try:
            page = fetch_page(self.http, self.done.url)
        except RefusedUrlError as exc:
            raise _StoppedError(Outcome.NEEDS_HUMAN, str(exc)) from exc
        self.done.evidence["page"] = {
            "kind": page.kind,
            "titles": page.titles,
            "error": page.error,
        }
        match page.kind:
            case PageKind.UNDECIDED:
                raise _StoppedError(Outcome.RETRY, page.error)
            case PageKind.BLOCKED_PDF if not self._file_stands():
                self._block(
                    self._as("pdf", link_text),
                    f"a bot check stands where the PDF was asked for: {page.error}",
                )
            case PageKind.PDF | PageKind.BLOCKED_PDF:
                if page.kind is PageKind.PDF:
                    self._save(page)
                return self._as("pdf", self._pdf_title(link_text))
        if page.error is not None:
            self.done.warnings.append(f"the page was not read for its title: {page.error}")
        title, error = choose_title(self.calls, page.titles, link_text)
        return self._as("web_page", self._titled(title, error))

    def _as(self, source_type: str, title: str) -> dict[str, Any]:
        link = f"[[{self.file.name}]]" if source_type == "pdf" else self.done.url
        return {
            "type": "source",
            "title": title,
            "source_type": source_type,
            "url": self.done.url,
            "reading_link": link,
        }

    def _titled(self, title: str, error: str | None) -> str:
        if error is not None:
            self.done.warnings.append(f"the title is the link's text: {error}")
        self.done.evidence["title"] = title
        return title

    def _pdf_title(self, link_text: str) -> str:
        head = read_head(self.file)
        if isinstance(head, str):
            return self._titled(link_text, head)
        return self._titled(*choose_pdf_title(self.calls, head, link_text))

    def _file_stands(self) -> bool:
        """Whether a PDF holds the file's name. Stops where anything else does."""
        shown = f"{PDFS_DIR}/{self.file.name}"
        try:
            return pdf_stands(self.file)
        except UnusablePdfError as exc:
            why = str(exc)
        except OSError as exc:
            why = f"could not be read: {exc}"
        raise _StoppedError(Outcome.NEEDS_HUMAN, f"{shown} {why}")

    def _save(self, page: Page) -> None:
        """Save the file the page served, unless one stands at its name already."""
        if page.pdf is None:
            raise _StoppedError(Outcome.NEEDS_HUMAN, page.error)

        def save(pdf: bytes) -> None:
            # An absent folder is a vault that has not synced, and not one to add it to.
            try:
                next(self.file.parent.iterdir(), None)
            except OSError as exc:
                raise _StoppedError(
                    Outcome.NEEDS_HUMAN, f"{PDFS_DIR} could not be read: {unread_dir(exc)}"
                ) from exc
            if not self._file_stands():
                atomic_write_bytes(self.file, pdf)

        pdf = page.pdf
        self._locked("the PDF", lambda: save(pdf))

    def _fill(self, notebook_id: str, identity: dict[str, Any]) -> None:
        """Put the source into its notebook, check it, and name the notebook on the note."""
        try:
            self.nblm.set_persona(notebook_id)
        except NotebookLMError as exc:
            self.done.warnings.append(f"the chat persona was not set: {exc}")
        fill = self._fill_pdf if identity["source_type"] == "pdf" else self._fill_page
        source_id, unusable = fill(notebook_id, identity)
        fields: dict[str, Any] = {"notebooklm_id": notebook_id}
        if identity["source_type"] == "web_page" and not self.rebuild:
            # Shown for today from the moment it can be read and asked about; the next daily
            # pick clears it. A pick is never a PDF (`kboat.validate`).
            fields["picked"] = True
        try:
            guide = self.nblm.guide(notebook_id, source_id)
            described = describe(self.calls, identity["title"], guide)
        except NotebookLMError as exc:
            described = f"no source guide: {exc}"
        if isinstance(described, Description):
            fields |= {"summary": described.summary, "topics": list(described.topics)}
        else:
            # Left out rather than written empty: the note may hold a good one.
            self.done.warnings.append(f"summary and topics were not captured: {described}")
        self._write({"url": self.done.url, **fields})
        self.done.evidence["note"] = fields
        if unusable is not None:
            self.done.outcome, self.done.reason = Outcome.UNREADABLE, unusable

    def _fill_page(self, notebook_id: str, identity: dict[str, Any]) -> tuple[str, None]:
        """Add the page and stop unless its notebook holds the article."""
        source_id = self._notebooklm("add", lambda: self._add(notebook_id))
        waited = self._wait(notebook_id, source_id)
        if waited.status is WaitStatus.ERROR:
            self._block(identity, "NotebookLM could not process the page")
        if waited.kind == "pdf":
            self._block({**identity, "source_type": "pdf"}, "NotebookLM typed the source a PDF")
        if waited.kind != "web_page":
            self.done.warnings.append(f"NotebookLM typed the source {waited.kind}")
        text = self._notebooklm("fulltext", lambda: self.nblm.fulltext(notebook_id, source_id))

        def guide() -> Guide:
            return self.nblm.guide(notebook_id, source_id)

        article = self._notebooklm(
            "guide", lambda: judge_article(self.calls, identity["title"], text, guide)
        )
        if isinstance(article, str):
            raise _StoppedError(Outcome.RETRY, f"the article was not judged: {article}")
        self.done.evidence["article"] = asdict(article)
        if not article.is_article:
            self._block(identity, f"a wall, not the article: {article.reason}")
        if article.quote is None:
            self.done.warnings.append("no passage of the article was found in the text")
        return source_id, None

    def _fill_pdf(self, notebook_id: str, identity: dict[str, Any]) -> tuple[str, str | None]:
        """Upload the file, and say why its text cannot be used, if it cannot.

        Neither ending that leaves the PDF unusable is the DLQ's: the file is here to be
        read, and fetching it again would end the same way.
        """
        source_id = self._notebooklm("upload", lambda: self.nblm.add_pdf(notebook_id, self.file))
        if self._wait(notebook_id, source_id).status is WaitStatus.ERROR:
            raise _StoppedError(Outcome.REJECTED, "NotebookLM could not process the PDF")
        text = self._notebooklm("fulltext", lambda: self.nblm.fulltext(notebook_id, source_id))
        try:
            unusable = judge_extraction(self.calls, identity["title"], text)
        except NotJudgedError as exc:
            self.done.warnings.append(f"the extracted text was not judged: {exc}")
            unusable = None
        return source_id, unusable

    def _wait(self, notebook_id: str, source_id: str) -> Waited:
        """Wait for the source, and stop where the wait settled nothing."""
        waited = self._notebooklm("wait", lambda: self.nblm.wait(notebook_id, source_id))
        self.done.evidence["notebooklm"] = asdict(waited)
        if waited.status not in (WaitStatus.READY, WaitStatus.ERROR):
            raise _StoppedError(Outcome.RETRY, f"the wait for the source ended in {waited.status}")
        return waited

    def _add(self, notebook_id: str) -> str:
        """Add the page, and where that fails, find the source it may have left.

        The notebook is this run's own, so a source in it is the one just added, and the
        wait for it tells a page NotebookLM cannot fetch from a passing failure.
        """
        try:
            return self.nblm.add_url(notebook_id, self.done.url)
        except NotebookLMError:
            landed = self.nblm.sources(notebook_id)
            if not landed:
                raise
            return landed[0].id

    def _block(self, identity: dict[str, Any], reason: str) -> NoReturn:
        """Record the source in the DLQ, to be read at its site, and stop."""
        self._write({**identity, "reading_link": self.done.url, "blocked": True})
        raise _StoppedError(Outcome.BLOCKED, reason)

    def _delete(self, notebook_id: str) -> None:
        try:
            self.nblm.delete_notebook(notebook_id)
        except NotebookLMError as exc:
            self.done.warnings.append(f"notebook {notebook_id} was left behind: {exc}")

    def _write(self, fields: dict[str, Any]) -> None:
        """Merge `fields` onto the source's note, or stop.

        The note is read again under the lock each write takes, since another run may
        have settled it meanwhile, and a notebook it names must not be overwritten.
        """
        record = {"slug": self.done.slug, "fields": fields}

        def write() -> dict[str, object]:
            self._stop_on_a_settled_note()
            return upsert(SOURCE, self.vault, record, today=self.today)

        result = self._locked("the note", write)
        if result["status"] not in WROTE_A_NOTE:
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"the note was not written: {result}")

    def _locked[T](self, what: str, write: Callable[[], T]) -> T:
        """Run `write` holding the vault lock, or stop."""
        try:
            with vault_lock(self.vault):
                return write()
        except VaultLockedError as exc:
            raise _StoppedError(Outcome.RETRY, str(exc)) from exc
        except (OSError, BadInputError) as exc:
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"{what} was not written: {exc}") from exc

    @staticmethod
    def _notebooklm[T](step: str, call: Callable[[], T]) -> T:
        """Make a NotebookLM call whose failure says nothing of the source itself."""
        try:
            return call()
        except NotebookLMError as exc:
            raise _StoppedError(Outcome.RETRY, f"NotebookLM {step} failed: {exc}") from exc
