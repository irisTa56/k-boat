"""Add a source's original back into the notebook that lost it.

The notebook did not fail, so it is neither rebuilt nor deleted, and what its reader
saved into it stays. What is added is checked before it is left there, and deleted on
any other ending: a wall left in place would carry the note's own URL, and every later
look would take it for the original.
"""

import time
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field
from enum import StrEnum, auto
from pathlib import Path
from typing import Any

from kboat.canonical import canonical_url
from kboat.ingest.pdf import UnusablePdfError, pdf_stands
from kboat.io_utils import unread_dir
from kboat.judgement import Calls, NotJudgedError, judge_article, judge_extraction
from kboat.nblm import Held, NotebookLM, NotebookLMError, RefusedUrlError, WaitStatus
from kboat.notebooks.original import DIALOGUE, Identity, State, look
from kboat.schema import PDFS_DIR

# How often, and how far apart, the notebook is listed for a source whose add failed. It
# can be missing from the listing for a moment, or stand there with no type and no URL.
_LISTINGS = 5
_APART_SECONDS = 3
# How NotebookLM's client types a row that says nothing of its type yet.
_UNSETTLED = "unknown"


class Outcome(StrEnum):
    """How a look into one source's notebook ended, or a restore of its original.

    A look alone ends in no other than healthy, lost, retry, ambiguous, gone or needs_human,
    and a restore never in lost."""

    HEALTHY = auto()
    # The notebook stands, and nothing in it could be the original.
    LOST = auto()
    # The original was gone, and is back.
    RESTORED = auto()
    # A passing failure, which the next run may not meet.
    RETRY = auto()
    # The page at the note's URL no longer gives NotebookLM the article.
    WALLED = auto()
    # The PDF to add is missing, or is one NotebookLM cannot process or read.
    FILE_UNUSABLE = auto()
    # NotebookLM typed the source as something the note does not say it is.
    MISMATCH = auto()
    # The notebook holds something that could be the original and is not shown to be.
    AMBIGUOUS = auto()
    # The account no longer has the notebook.
    GONE = auto()
    # No run clears it.
    NEEDS_HUMAN = auto()


@dataclass
class Restore:
    """How a restore ended, and what was seen on the way."""

    outcome: Outcome = Outcome.RESTORED
    reason: str | None = None
    warnings: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    # Each source the restore added, or may have, that still stands in the notebook.
    left: list[str] = field(default_factory=list)


class _StoppedError(Exception):
    """The restore ends here, with this outcome and reason."""

    def __init__(self, outcome: Outcome, reason: str) -> None:
        super().__init__(reason)
        self.outcome = outcome
        self.reason = reason


def add_back(
    slug: str,
    source: Identity,
    notebook_id: str,
    *,
    vault: Path,
    nblm: NotebookLM,
    calls: Calls,
    stored: Collection[str],
    until: float,
    text: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Restore:
    """Add the original of `source` back into the notebook.

    The notebook holds nothing but saved dialogues, which `look` has said: any other source
    found in it later is taken for new. `text` is the article as a person's browser
    showed it, added in place of the page at the URL.

    No step of the check starts once `time.monotonic()` has passed `until`: a run killed
    with a source unchecked would leave it to read as the original from then on.
    """
    done = Restore()
    run = _Run(done, slug, source, notebook_id, vault, nblm, calls, stored, until, text, sleep)
    kept = False
    try:
        run.fill()
        kept = True
    except _StoppedError as stop:
        done.outcome, done.reason = stop.outcome, stop.reason
    except Exception as exc:  # noqa: BLE001
        # Reported like any other ending, since what was added is still to be named.
        done.outcome, done.reason = Outcome.NEEDS_HUMAN, broke(exc)
    finally:
        if not kept:
            run.undo()
    return done


def broke(exc: Exception) -> str:
    """The reason an error nobody foresaw ended a source's check."""
    return f"an unexpected error: {type(exc).__name__}: {exc}"


@dataclass
class _Run:
    done: Restore
    slug: str
    source: Identity
    notebook_id: str
    vault: Path
    nblm: NotebookLM
    calls: Calls
    stored: Collection[str]
    until: float
    text: str | None
    sleep: Callable[[float], None]
    # The sources this restore put into the notebook.
    added: list[str] = field(default_factory=list)

    def fill(self) -> None:
        """Add the original and check it, or stop."""
        if self.source.source_type == "pdf":
            if self.text is not None:
                raise _StoppedError(
                    Outcome.NEEDS_HUMAN, "a PDF is restored from its file, not from a text"
                )
            self._fill_pdf()
        elif self.source.source_type == "web_page":
            self._fill_page()
        else:
            raise _StoppedError(
                Outcome.NEEDS_HUMAN, f"the note's source_type is {self.source.source_type!r}"
            )
        self._confirm()

    def _fill_page(self) -> None:
        title, url, text = self.source.title or "", self.source.url, self.text
        if text is not None:
            if not title:
                raise _StoppedError(Outcome.NEEDS_HUMAN, "the note has no title to add it under")
            source_id = self._add(lambda: self.nblm.add_text(self.notebook_id, title, text))
            unprocessed = Outcome.NEEDS_HUMAN, "NotebookLM could not process the text"
        else:
            if not url:
                raise _StoppedError(Outcome.NEEDS_HUMAN, "the note has no url to add")
            source_id = self._add(lambda: self.nblm.add_url(self.notebook_id, url))
            unprocessed = Outcome.WALLED, "NotebookLM could not process the page"
        kind = self._wait(source_id, *unprocessed)
        if kind == "pdf":
            raise _StoppedError(Outcome.MISMATCH, "NotebookLM typed the page a PDF")
        if text is None and kind != "web_page":
            self.done.warnings.append(f"NotebookLM typed the source {kind}")
        body = self._fulltext(source_id)
        article = self._ask(
            "guide",
            lambda: judge_article(
                self.calls, title, body, lambda: self.nblm.guide(self.notebook_id, source_id)
            ),
        )
        if isinstance(article, str):
            raise _StoppedError(Outcome.RETRY, f"the article was not judged: {article}")
        self.done.evidence["article"] = asdict(article)
        if not article.is_article:
            raise _StoppedError(Outcome.WALLED, f"a wall, not the article: {article.reason}")
        if article.quote is None:
            # An ingest keeps such a source and says so. Here the note already reads as a
            # healthy one, so a wall kept by mistake would never be looked at again.
            raise _StoppedError(Outcome.RETRY, "no passage of the article was found in the text")

    def _fill_pdf(self) -> None:
        file = self.vault / PDFS_DIR / f"{self.slug}.pdf"
        shown = f"{PDFS_DIR}/{file.name}"
        try:
            # An absent folder is a vault that has not synced, not a file that is missing.
            next(file.parent.iterdir(), None)
        except OSError as exc:
            reason = f"{PDFS_DIR} could not be read: {unread_dir(exc)}"
            raise _StoppedError(Outcome.NEEDS_HUMAN, reason) from exc
        try:
            stands = pdf_stands(file)
        except UnusablePdfError as exc:
            raise _StoppedError(Outcome.FILE_UNUSABLE, f"{shown} {exc}") from exc
        if not stands:
            raise _StoppedError(Outcome.FILE_UNUSABLE, f"no file at {shown}")
        source_id = self._add(lambda: self.nblm.add_pdf(self.notebook_id, file))
        kind = self._wait(source_id, Outcome.FILE_UNUSABLE, "NotebookLM could not process the PDF")
        if kind != "pdf":
            raise _StoppedError(Outcome.MISMATCH, f"NotebookLM typed the PDF {kind}")
        text = self._fulltext(source_id)
        try:
            unusable = self._ask(
                "extraction", lambda: judge_extraction(self.calls, self.source.title or "", text)
            )
        except NotJudgedError as exc:
            raise _StoppedError(Outcome.RETRY, f"the extracted text was not judged: {exc}") from exc
        self.done.evidence["extraction"] = unusable or "readable"
        if unusable is not None:
            raise _StoppedError(Outcome.FILE_UNUSABLE, unusable)

    def _add(self, add: Callable[[], str]) -> str:
        """Make the add, and where it fails, find the source it may have left.

        A page NotebookLM cannot fetch fails here too, and the wait for the source it
        leaves tells that from a passing failure.
        """
        try:
            source_id = add()
        except RefusedUrlError as exc:
            raise _StoppedError(Outcome.NEEDS_HUMAN, str(exc)) from exc
        except NotebookLMError as exc:
            self._find_added()
            if len(self.added) == 1 and self.source.source_type != "pdf":
                return self.added[0]
            raise _StoppedError(Outcome.RETRY, f"NotebookLM add failed: {exc}") from exc
        self.added.append(source_id)
        return source_id

    def _find_added(self) -> None:
        """Find what a failed add left in the notebook.

        The reader may have saved a dialogue meanwhile, so a source is taken for this
        restore's own only by what was handed to the add.
        """
        unsettled: list[Held] = []
        error: NotebookLMError | None = None
        for n in range(_LISTINGS):
            if n:
                self.sleep(_APART_SECONDS)
            try:
                held = self.nblm.sources(self.notebook_id)
            except NotebookLMError as exc:
                error = exc
                continue
            error = None
            self.added = [h.id for h in held if self._is_ours(h)]
            if self.added:
                return
            unsettled = [h for h in held if h.kind == _UNSETTLED]
        self.done.left += [
            f"{h.id}: a source whose type never settled, which may be the one added"
            for h in unsettled
        ]
        if error is not None:
            self.done.left.append(f"the add failed, and the listing after it: {error}")
        elif not unsettled:
            self.done.warnings.append("the add failed and left no source that a listing showed")

    def _is_ours(self, held: Held) -> bool:
        if held.kind == DIALOGUE:
            return False
        if self.source.source_type == "pdf":
            return held.kind == "pdf" or held.title == f"{self.slug}.pdf"
        if self.text is not None:
            # A dialogue can bear the article's title, and is not known for one until typed.
            settled = held.kind != _UNSETTLED
            return settled and held.url is None and held.title == self.source.title
        if held.url is None or self.source.url is None:
            return False
        return canonical_url(held.url) == canonical_url(self.source.url)

    def _wait(self, source_id: str, outcome: Outcome, unprocessed: str) -> str | None:
        """The type NotebookLM gave the source, or stop: with `outcome` where it could not
        process it, and for another try where the wait settled nothing."""
        waited = self._ask("wait", lambda: self.nblm.wait(self.notebook_id, source_id))
        self.done.evidence["notebooklm"] = asdict(waited)
        if waited.status is WaitStatus.ERROR:
            raise _StoppedError(outcome, unprocessed)
        if waited.status is not WaitStatus.READY:
            raise _StoppedError(Outcome.RETRY, f"the wait for the source ended in {waited.status}")
        return waited.kind

    def _fulltext(self, source_id: str) -> str:
        return self._ask("fulltext", lambda: self.nblm.fulltext(self.notebook_id, source_id))

    def _confirm(self) -> None:
        """Stop unless the next look will know what was added for the original."""
        looked = look(self.nblm, self.notebook_id, self.source, self.stored)
        if looked.state is State.FAILED:
            # The source was read and judged, so only this last look is missing.
            self.done.warnings.append(f"the restored notebook was not listed: {looked.reason}")
        elif looked.original is None or looked.original.id not in self.added:
            raise _StoppedError(
                Outcome.NEEDS_HUMAN,
                f"what was added does not read as the original: {looked.reason}",
            )

    def undo(self) -> None:
        """Delete what this restore added, and name whatever of it still stands."""
        for source_id in self.added:
            try:
                self.nblm.delete_source(self.notebook_id, source_id)
            except Exception as exc:  # noqa: BLE001
                # Whatever stopped the deletion, the source stands.
                self.done.left.append(f"{source_id}: not deleted: {exc}")
                continue
            self._see_deleted(source_id)

    def _see_deleted(self, source_id: str) -> None:
        for n in range(_LISTINGS):
            if n:
                self.sleep(_APART_SECONDS)
            try:
                held = self.nblm.sources(self.notebook_id)
            except Exception as exc:  # noqa: BLE001
                # The deletion went through, and this only looks at it.
                self.done.warnings.append(f"the deletion of {source_id} was not confirmed: {exc}")
                return
            if all(h.id != source_id for h in held):
                return
        self.done.left.append(f"{source_id}: still listed after its deletion")

    def _ask[T](self, step: str, call: Callable[[], T]) -> T:
        """Take one step of the check, a NotebookLM failure in which says nothing of the source."""
        if time.monotonic() >= self.until:
            raise _StoppedError(Outcome.RETRY, f"the time limit had passed before the {step}")
        try:
            return call()
        except NotebookLMError as exc:
            raise _StoppedError(Outcome.RETRY, f"NotebookLM {step} failed: {exc}") from exc
