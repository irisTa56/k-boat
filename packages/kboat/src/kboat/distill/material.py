"""What a source's notebook holds of one reading."""

from dataclasses import dataclass, field

from kboat.concept.note import Reading
from kboat.judgement import Calls, NotJudgedError, judge_article, judge_extraction
from kboat.nblm import Guide, NotebookLM, NotebookLMError
from kboat.notebooks.original import Identity, Look, is_original


class UnreadableError(Exception):
    """The original's text could not be had, so there is nothing to distil from."""


@dataclass(frozen=True)
class Material:
    reading: Reading
    # The original's whole text, the one authority on what the source says.
    text: str
    # The dialogues the reader saved, and the questions and answers left in the chat.
    dialogues: tuple[str, ...]
    chat: tuple[tuple[str, str], ...]
    # NotebookLM's account of the notebook, and the one on the reader's own note.
    account: str
    note_summary: str
    # What besides the original could not be read.
    unread: list[str] = field(default_factory=list)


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
    wall. Raises `UnreadableError` where the original's own text is not to be had.
    """
    if found.original is None:
        raise UnreadableError(found.reason or "the notebook does not hold the original")
    try:
        text = nblm.fulltext(notebook_id, found.original.id)
    except NotebookLMError as exc:
        raise UnreadableError(f"the original's text could not be fetched: {exc}") from exc
    _check(calls, identity, text, guide)

    unread: list[str] = []
    dialogues: list[str] = []
    try:
        others = [h for h in nblm.sources(notebook_id) if not is_original(h, identity)]
    except NotebookLMError as exc:
        unread.append(f"the saved dialogues could not be listed: {exc}")
        others = []
    for held in others:
        try:
            dialogues.append(nblm.fulltext(notebook_id, held.id))
        except NotebookLMError as exc:
            unread.append(f"the saved dialogue {held.title!r} could not be read: {exc}")
    chat: tuple[tuple[str, str], ...] = ()
    try:
        chat = nblm.history(notebook_id)
    except NotebookLMError as exc:
        unread.append(f"the chat could not be read: {exc}")
    account = ""
    try:
        account = nblm.summary(notebook_id)
    except NotebookLMError as exc:
        unread.append(f"NotebookLM's summary could not be read: {exc}")
    return Material(reading, text, tuple(dialogues), chat, account, guide.summary, unread)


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
