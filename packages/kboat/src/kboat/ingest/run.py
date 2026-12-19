"""Ingest one captured web page: its source note, and the notebook that holds it.

The steps and what each ending is owed are `kboat-notes`' "Procedure: create or update a
source note"; this runs them in its order. The note is written before the notebook
exists, so a run cut short leaves a source the next one completes, and a notebook is kept
only once the note names it: nothing else refers to it, so one left behind would be lost.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum, auto
from pathlib import Path
from typing import Any

import httpx

from kboat.canonical import canonical_url
from kboat.ingest.judgement import (
    Calls,
    Description,
    choose_title,
    describe,
    judge_article,
)
from kboat.ingest.page import PageKind, fetch_page
from kboat.json_text import display_text
from kboat.lock import VaultLockedError, vault_lock
from kboat.naming import note_slug
from kboat.nblm import (
    Guide,
    NotebookLM,
    NotebookLMError,
    RefusedUrlError,
    WaitStatus,
)
from kboat.note.listing import list_notes
from kboat.schema import SOURCE
from kboat.write import WROTE_A_NOTE, BadInputError, upsert


class Outcome(StrEnum):
    """How one capture ended. The capture itself is kept after the last three alone."""

    INGESTED = auto()
    # A note already at the slug settled it, and nothing was fetched or written.
    ALREADY_INGESTED = auto()
    ALREADY_BLOCKED = auto()
    ALREADY_DISMISSED = auto()
    ALREADY_DISTILLED = auto()
    # In the DLQ, for `kboat-rescue`.
    BLOCKED = auto()
    # A PDF, or a PDF link answered with a bot challenge: not this path's to ingest.
    PDF = auto()
    # A passing failure, which the next run may not meet.
    RETRY = auto()
    # No run clears it.
    NEEDS_HUMAN = auto()


@dataclass
class Ingest:
    """One capture's report: how it ended, why, and what was seen on the way."""

    url: str
    slug: str
    outcome: Outcome = Outcome.INGESTED
    # Why the source was not ingested; None where it was, or already had been.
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
) -> Ingest:
    """Ingest the page at `url`, captured under `link_text`.

    Takes the vault lock for each note write and not between them, since the notebook
    takes minutes; a caller must not hold it. Raises `ValueError` for a `url` that
    `note_slug` can give no slug.
    """
    done = Ingest(url, note_slug(url))
    run = _Run(done, vault=vault, today=today, http=http, nblm=nblm, calls=calls)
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

    def ingest(self, link_text: str) -> None:
        self._stop_on_a_settled_note()
        title = self._title(link_text)
        identity = {
            "type": "source",
            "title": title,
            "source_type": "web_page",
            "url": self.done.url,
            "reading_link": self.done.url,
        }
        self._write(identity)
        notebook_id = self._notebooklm("create", lambda: self.nblm.create_notebook(title))
        kept = False
        try:
            self._fill(notebook_id, identity)
            kept = True
        finally:
            if not kept:
                self._delete(notebook_id)

    def _stop_on_a_settled_note(self) -> None:
        """Stop where the note at the slug settles the capture, or cannot be read to say."""
        fields = ("url", "blocked", "dismiss", "distilled_date", "notebooklm_id")
        report, _ = list_notes(self.vault, "source", slug=self.done.slug, fields=fields)
        if anomalies := report["anomalies"]:
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"the note could not be read: {anomalies}")
        notes = report["notes"]
        if not isinstance(notes, list) or not notes:
            return
        held = notes[0]["frontmatter"]
        stored = held.get("url")
        if not isinstance(stored, str) or canonical_url(stored) != canonical_url(self.done.url):
            raise _StoppedError(
                Outcome.NEEDS_HUMAN, f"the note at this slug holds another url: {stored!r}"
            )
        notebook = held.get("notebooklm_id")
        for settled, outcome in (
            (held.get("blocked") is True, Outcome.ALREADY_BLOCKED),
            (held.get("dismiss") is True, Outcome.ALREADY_DISMISSED),
            (held.get("distilled_date") and not notebook, Outcome.ALREADY_DISTILLED),
            (notebook, Outcome.ALREADY_INGESTED),
        ):
            if settled:
                raise _StoppedError(outcome, None)

    def _title(self, link_text: str) -> str:
        """Fetch the page, stop where it is no page, and settle its title."""
        try:
            page = fetch_page(self.http, self.done.url)
        except RefusedUrlError as exc:
            raise _StoppedError(Outcome.NEEDS_HUMAN, str(exc)) from exc
        self.done.evidence["page"] = asdict(page)
        if page.kind is PageKind.UNDECIDED:
            raise _StoppedError(Outcome.RETRY, page.error)
        if page.kind is not PageKind.WEB_PAGE:
            raise _StoppedError(Outcome.PDF, page.error or "the URL serves a PDF")
        if page.error is not None:
            self.done.warnings.append(f"the page was not read for its title: {page.error}")
        title, error = choose_title(self.calls, page.titles, link_text)
        if error is not None:
            self.done.warnings.append(f"the title is the link's text: {error}")
        self.done.evidence["title"] = title
        return title

    def _fill(self, notebook_id: str, identity: dict[str, Any]) -> None:
        """Put the source into its notebook, check it, and name the notebook on the note."""
        try:
            self.nblm.set_persona(notebook_id)
        except NotebookLMError as exc:
            self.done.warnings.append(f"the chat persona was not set: {exc}")
        source_id = self._notebooklm("add", lambda: self._add(notebook_id))
        waited = self._notebooklm("wait", lambda: self.nblm.wait(notebook_id, source_id))
        self.done.evidence["notebooklm"] = asdict(waited)
        if waited.status is WaitStatus.ERROR:
            self._block(identity, "NotebookLM could not process the page")
        if waited.status is not WaitStatus.READY:
            raise _StoppedError(Outcome.RETRY, f"the wait for the source ended in {waited.status}")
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
        fields: dict[str, Any] = {"notebooklm_id": notebook_id}
        try:
            described = describe(self.calls, identity["title"], guide())
        except NotebookLMError as exc:
            described = f"no source guide: {exc}"
        if isinstance(described, Description):
            fields |= {"summary": described.summary, "topics": list(described.topics)}
        else:
            # Left out rather than written empty: the note may hold a good one.
            self.done.warnings.append(f"summary and topics were not captured: {described}")
        self._write({"url": self.done.url, **fields})
        self.done.evidence["note"] = fields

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

    def _block(self, identity: dict[str, Any], reason: str) -> None:
        """Record the source in the DLQ and stop."""
        self._write({**identity, "blocked": True})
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
        try:
            with vault_lock(self.vault):
                self._stop_on_a_settled_note()
                result = upsert(SOURCE, self.vault, record, today=self.today)
        except VaultLockedError as exc:
            raise _StoppedError(Outcome.RETRY, str(exc)) from exc
        except (OSError, BadInputError) as exc:
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"the note was not written: {exc}") from exc
        if result["status"] not in WROTE_A_NOTE:
            raise _StoppedError(Outcome.NEEDS_HUMAN, f"the note was not written: {result}")

    @staticmethod
    def _notebooklm[T](step: str, call: Callable[[], T]) -> T:
        """Make a NotebookLM call whose failure says nothing of the source itself."""
        try:
            return call()
        except NotebookLMError as exc:
            raise _StoppedError(Outcome.RETRY, f"NotebookLM {step} failed: {exc}") from exc
