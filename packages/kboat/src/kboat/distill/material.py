"""What a source's notebook, or a Kindle book's note, holds of one reading."""

import re
from dataclasses import dataclass, field

from kboat.concept.note import Reading
from kboat.judgement import Calls, NotJudgedError, judge_article, judge_extraction
from kboat.nblm import Guide, NotebookLM, NotebookLMError
from kboat.notebooks.original import Identity, Look, is_original


class UnreadableError(Exception):
    """The original or a dialogue about it could not be read, so the reading is not whole."""


@dataclass(frozen=True)
class Material:
    reading: Reading
    # The original's whole text, the one authority on what the source says; of a book, the
    # body of its note.
    text: str
    # The dialogues the reader saved, and the questions and answers left in the chat.
    dialogues: tuple[str, ...]
    chat: tuple[tuple[str, str], ...]
    # NotebookLM's account of the notebook, and the one on the reader's own note.
    account: str
    note_summary: str
    # What could not be read and is not missed: NotebookLM's own account.
    unread: list[str] = field(default_factory=list)
    # Whether `text` holds passages the reader copied among comments of their own.
    book: bool = False
    # Whether a quiz in the notebook reviews it, in place of a summary.
    quizzed: bool = False


_IMAGE = re.compile(r"!\[\[[^\]]*\]\]|!\[[^\]]*\]\([^)]*\)")


def read_book(reading: Reading, body: str) -> Material:
    """What the `body` of a book's note holds, or `UnreadableError` where that is no text."""
    if not _IMAGE.sub("", body).strip():
        raise UnreadableError("the note holds no text to distil")
    return Material(reading, body.strip(), (), (), "", "", book=True)


def read_material(
    nblm: NotebookLM,
    calls: Calls,
    notebook_id: str,
    found: Look,
    identity: Identity,
    reading: Reading,
    guide: Guide,
) -> Material:
    """Read the notebook whose original `found` names.

    `guide` is the account of the source its note keeps, for telling an article from a
    wall. Raises `UnreadableError` where the original's text or a dialogue is not to be had.
    """
    if found.original is None:
        raise UnreadableError(found.reason or "the notebook does not hold the original")
    try:
        text = nblm.fulltext(notebook_id, found.original.id)
    except NotebookLMError as exc:
        raise UnreadableError(f"the original's text could not be fetched: {exc}") from exc
    _check(calls, identity, text, guide)

    # Discarding the notebook loses the dialogues with it, so none may go unread.
    try:
        dialogues = tuple(
            nblm.fulltext(notebook_id, held.id)
            for held in nblm.sources(notebook_id)
            if not is_original(held, identity)
        )
        chat = nblm.history(notebook_id)
    except NotebookLMError as exc:
        raise UnreadableError(f"the reader's dialogues could not be read: {exc}") from exc
    # The library gives an empty text for one it could not make out, and raises nothing.
    if not all(d.strip() for d in dialogues):
        raise UnreadableError("a dialogue the reader saved came back with no text")
    unread: list[str] = []
    account = ""
    try:
        account = nblm.summary(notebook_id)
    except NotebookLMError as exc:
        unread.append(f"NotebookLM's summary could not be read: {exc}")
    return Material(reading, text, dialogues, chat, account, guide.summary, unread)


def _check(calls: Calls, identity: Identity, text: str, guide: Guide) -> None:
    title = identity.title or ""
    if identity.source_type == "pdf":
        try:
            unusable = judge_extraction(calls, title, text)
        except NotJudgedError as exc:
            raise UnreadableError(f"the extracted text was not judged: {exc}") from exc
        if unusable is not None:
            raise UnreadableError(f"the extracted text does not read: {unusable}")
        return
    article = judge_article(calls, title, text, lambda: guide)
    if isinstance(article, str):
        raise UnreadableError(f"the article was not judged: {article}")
    if not article.is_article:
        raise UnreadableError(f"a wall, not the article: {article.reason}")
