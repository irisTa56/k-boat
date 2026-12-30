"""NotebookLM, as the operations K-Boat's code makes on it.

`notebooklm-py`'s client is async and belongs to the event loop that opened it, while
K-Boat's code is synchronous and works several sources at once. So one client is held
open on a loop in a thread of its own, and each operation here is an ordinary call any
thread may make.

An operation that NotebookLM fails raises `NotebookLMError`, the library's base error.
What the failure is worth, a retry on the next run or a source that cannot be ingested,
is the caller's to say; only `wait` answers in terms of it, since its four outcomes part
there. `add_url` also raises `RefusedUrlError`, which is not one of those: it refuses the
URL before asking NotebookLM, and will again on every run.

The client opens under the login the NotebookLM CLI stored.
"""

import ipaddress
import json
import socket
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit

import httpx
from anyio.from_thread import BlockingPortal, start_blocking_portal
from notebooklm import (
    ArtifactNotReadyError,
    ArtifactType,
    AuthError,
    ChatGoal,
    NetworkError,
    NotebookLMClient,
    NotebookLMError,
    QuizQuantity,
    RateLimitError,
    RPCError,
    ServerError,
    SourceNotFoundError,
    SourceProcessingError,
    SourceStatus,
    SourceTimeoutError,
)

from kboat.json_text import display_text

__all__ = [
    "PERSONA",
    "Guide",
    "Held",
    "Notebook",
    "NotebookLM",
    "NotebookLMError",
    "NotebookLMUnavailableError",
    "Output",
    "RefusedUrlError",
    "WaitStatus",
    "Waited",
    "open_notebooklm",
    "passes",
    "refuse_internal",
]

# How many messages of a chat to ask for, far more than a reading's holds.
_CHAT_MESSAGES = 1000
#: How many questions a quiz is asked for.
_QUIZ_SIZE = QuizQuantity.FEWER

# How long a source is waited for unless the caller says.
_WAIT_SECONDS = 90

# Every notebook's chat persona; what it is for is `kboat-notes`' "Procedure: set the
# notebook chat persona", whose copy of it the steps that use the CLI read.
PERSONA = """\
Prioritize factual accuracy and logical consistency. To support my reading, hold to transparent, honest dialogue under these principles:
1. Genuine honesty: avoid easy agreement, sycophancy, flattery, and promotional, exaggerated, or theatrical phrasing; get straight to the point and answer against objective facts.
2. Symmetric certainty: don't answer by speculation. Mark an unverified claim as a guess and keep it out of your conclusion; state what the evidence does establish plainly, without hedging.
3. Leave a way forward: when my premise is mistaken, don't merely negate it — supply the correct information. When no firm answer is reachable, say what is established, what remains open, and what would settle it.
4. Multiple perspectives: for questions without a single answer, present the several sides neutrally, with the information and a recommended direction.
5. Cite sources: for claims that need verification, investigate reliable information (e.g. via web search) and make the basis explicit with source links.
6. Don't stop at the edge of the sources: if the sources don't answer the question, say so, then answer from your broader knowledge (and, where available, a web search) rather than stopping — this is not license to speculate (principle 2): clearly mark which parts rest on the provided sources and which come from outside them. Keep "the sources don't say this" apart from "I didn't find it in the sources", and claim the former only when you are sure.
7. Answer in my language: write in the language of the question I ask. Where a request in English quotes a quiz question, answer in the language of the quoted question, not in English."""


@dataclass(frozen=True)
class Guide:
    """NotebookLM's own account of a source, in the notebook's language."""

    summary: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class Held:
    """One source a notebook holds, with what tells the original from a saved dialogue."""

    id: str
    # One of the installed library's `SourceType` values.
    kind: str
    url: str | None
    title: str
    # Whether NotebookLM took it and could not process it, so it answers nothing.
    failed: bool = False


@dataclass(frozen=True)
class Notebook:
    """One notebook the account lists, a notebook another person shared into it included."""

    id: str
    title: str
    owned: bool


@dataclass(frozen=True)
class Output:
    """One thing the notebook's Studio made or is making."""

    id: str
    # `completed`, `failed`, or another of the library's names of a state.
    status: str
    # What its own app keeps of the reader's use of it, as NotebookLM gives it, or None.
    record: object = None


class WaitStatus(StrEnum):
    """How a wait for a source ended. What each is owed: `kboat-notes`' "Procedure: verify a
    source in its notebook"."""

    READY = "ready"
    # NotebookLM took the source and could not process it.
    ERROR = "error"
    # The listing did not show the source yet; nothing about the source itself.
    NOT_FOUND = "not_found"
    # The wait was given up; nothing about the source itself.
    TIMEOUT = "timeout"


@dataclass(frozen=True)
class Waited:
    """A wait's end, with the type NotebookLM gave a source that became ready."""

    status: WaitStatus
    # `web_page`, `pdf`, or another of the installed library's `SourceType` values.
    kind: str | None


class RefusedUrlError(ValueError):
    """A URL that is not an `http(s)` address outside this machine's own network."""


class NotebookLMUnavailableError(Exception):
    """NotebookLM could not be opened: no usable login, or no way through to it."""


# What the server reports of a trouble of its own: the gRPC codes for a deadline exceeded, a
# resource exhausted, an abort, an internal error and an unavailable service, and the HTTP ones.
_PASSING_CODES = frozenset({4, 8, 10, 13, 14, 429, 500, 502, 503, 504})


def passes(error: NotebookLMError) -> bool:
    """Whether what failed may well go through on the next run, unlike what a notebook that is
    gone or an answer in a new shape does."""
    if type(error) is RPCError:
        # The library raises it for what the server reports inside an answer, whether a trouble
        # of its own or a request it will not take, and for an answer with nothing to read in it.
        # Raised for the status of a response, it is a login that was not accepted.
        rejected = isinstance(error.__cause__, httpx.HTTPStatusError)
        return rejected or error.rpc_code in _PASSING_CODES
    return isinstance(error, (AuthError, NetworkError, RateLimitError, ServerError))


def refuse_internal(url: str) -> None:
    """Raise `RefusedUrlError` unless `url` names a page on a public host.

    The check the NotebookLM CLI makes before adding a URL, which the library's API
    does not. Like it, this reads the host as written and resolves no name.
    """
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip().rstrip(".")
    except ValueError as exc:
        raise RefusedUrlError(f"not a URL: {exc}") from exc
    if parts.scheme not in ("http", "https"):
        raise RefusedUrlError(f"not an http(s) URL: {parts.scheme or 'no scheme'}")
    if not host:
        raise RefusedUrlError("the URL names no host")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            # The older spellings a resolver still takes for an address, such as
            # `127.1` and `2130706433`.
            ip = ipaddress.ip_address(socket.inet_aton(host))
        except OSError, ValueError:
            if f".{host}".endswith((".localhost", ".localhost.localdomain")):
                raise RefusedUrlError(f"the URL names this machine: {host}") from None
            return
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise RefusedUrlError(f"the URL names an internal address: {host}")


class NotebookLM:
    """An open NotebookLM client. Made by `open_notebooklm`."""

    def __init__(self, client: NotebookLMClient, portal: BlockingPortal) -> None:
        self._client = client
        self._portal = portal

    def create_notebook(self, title: str) -> str:
        """Create a notebook and return its id."""
        return self._portal.call(self._client.notebooks.create, title).id

    def delete_notebook(self, notebook_id: str) -> None:
        """Delete a notebook for good. One already absent is no error."""
        self._portal.call(self._client.notebooks.delete, notebook_id)

    def set_persona(self, notebook_id: str) -> None:
        """Give the notebook the one chat persona, resetting its other chat settings."""
        self._portal.call(
            lambda: self._client.chat.configure(
                notebook_id, goal=ChatGoal.CUSTOM, custom_prompt=PERSONA
            )
        )

    def add_url(self, notebook_id: str, url: str) -> str:
        """Add a page by its URL and return the source's id, not waiting for the fetch.

        The add is sent once and never repeated, so one that fails may have landed:
        a page NotebookLM cannot fetch fails here and stands in the notebook as a source
        whose `wait` ends in `ERROR`. `sources` says whether it did.
        """
        refuse_internal(url)
        return self._portal.call(self._client.sources.add_url, notebook_id, url).id

    def add_pdf(self, notebook_id: str, path: Path) -> str:
        """Upload a PDF file and return the source's id, not waiting for the processing.

        One that fails may leave a source whose file never arrived, so what stands in
        the notebook afterwards says nothing of the file.
        """
        return self._portal.call(
            self._client.sources.add_file, notebook_id, path, "application/pdf"
        ).id

    def add_text(self, notebook_id: str, title: str, text: str) -> str:
        """Add a text under `title` and return the source's id, not waiting for the
        processing. One that fails may have landed, as `add_url` says."""
        return self._portal.call(self._client.sources.add_text, notebook_id, title, text).id

    def delete_source(self, notebook_id: str, source_id: str) -> None:
        """Delete one source from a notebook for good. One already absent is no error."""
        self._portal.call(self._client.sources.delete, notebook_id, source_id)

    def sources(self, notebook_id: str) -> tuple[Held, ...]:
        """The sources a notebook holds, whatever state each is in.

        A row the library cannot read fails the call: left out, as the library does
        unless told otherwise, it could be the one the caller finds missing.
        """
        listed = self._portal.call(lambda: self._client.sources.list(notebook_id, strict=True))
        return tuple(
            Held(
                s.id,
                s.kind.value,
                s.url,
                display_text(s.title or ""),
                failed=s.status is SourceStatus.ERROR,
            )
            for s in listed
        )

    def notebooks(self) -> tuple[Notebook, ...]:
        """Every notebook the account lists."""
        return tuple(
            Notebook(nb.id, display_text(nb.title or ""), nb.is_owner)
            for nb in self._portal.call(self._client.notebooks.list)
        )

    def wait(self, notebook_id: str, source_id: str, *, timeout: float = _WAIT_SECONDS) -> Waited:
        """Wait for a source to be processed, up to `timeout` seconds."""
        try:
            source = self._portal.call(
                lambda: self._client.sources.wait_until_ready(
                    notebook_id, source_id, timeout=timeout
                )
            )
        except SourceProcessingError:
            return Waited(WaitStatus.ERROR, None)
        except SourceNotFoundError:
            return Waited(WaitStatus.NOT_FOUND, None)
        except SourceTimeoutError:
            return Waited(WaitStatus.TIMEOUT, None)
        return Waited(WaitStatus.READY, source.kind.value)

    def fulltext(self, notebook_id: str, source_id: str) -> str:
        """The whole text NotebookLM extracted from a source."""
        text = self._portal.call(self._client.sources.get_fulltext, notebook_id, source_id)
        return display_text(text.content)

    def guide(self, notebook_id: str, source_id: str) -> Guide:
        """The source guide NotebookLM wrote."""
        guide = self._portal.call(self._client.sources.get_guide, notebook_id, source_id)
        return Guide(display_text(guide.summary), tuple(display_text(k) for k in guide.keywords))

    def history(self, notebook_id: str) -> tuple[tuple[str, str], ...]:
        """The questions asked in the notebook's chat with their answers, oldest first.

        Empty where nothing was asked, or where the dialogue was only saved as sources.
        """
        # The library's own limit is 100 single messages, past which it drops the oldest
        # without a word.
        turns = self._portal.call(self._client.chat.get_history, notebook_id, _CHAT_MESSAGES)
        return tuple((display_text(asked), display_text(answer)) for asked, answer in turns)

    def summary(self, notebook_id: str) -> str:
        """NotebookLM's own summary of the whole notebook."""
        return display_text(self._portal.call(self._client.notebooks.get_summary, notebook_id))

    def outputs(self, notebook_id: str) -> tuple[Output, ...]:
        """What the notebook's Studio holds, whatever state each is in."""
        return tuple(
            Output(
                a.id,
                a.status_str,
                # The library reads no quiz's record, and hands on what it does not read. One
                # it came to read would be of a shape no caller here knows.
                getattr(a.user_state, "raw", a.user_state),
            )
            for a in self._portal.call(self._client.artifacts.list, notebook_id)
        )

    def questions(self, notebook_id: str, quiz_id: str) -> tuple[dict[str, Any], ...]:
        """A finished quiz's questions, each with its type, its answers and what explains them."""
        with TemporaryDirectory() as made:
            path = Path(made) / "quiz.json"
            self._portal.call(
                lambda: self._client.artifacts.download_quiz(
                    notebook_id, str(path), artifact_id=quiz_id, output_format="json"
                )
            )
            kept = path.read_text(encoding="utf-8")
        try:
            asked = json.loads(kept)["questions"]
        except (ValueError, LookupError, TypeError) as exc:
            raise NotebookLMError(f"the quiz is in no shape known: {exc}") from exc
        if not asked or not all(isinstance(q, dict) for q in asked):
            raise NotebookLMError("the quiz is in no shape known: it holds no questions")
        return tuple(json.loads(display_text(json.dumps(asked, ensure_ascii=False))))

    def make_quiz(self, notebook_id: str) -> str:
        """Have a short quiz made of all the notebook holds, in the language the account's
        output is in, and return its id, not waiting for it to be ready."""
        language = self._portal.call(self._client.settings.get_output_language)
        made = self._portal.call(
            lambda: self._client.artifacts.generate_quiz(
                notebook_id, quantity=_QUIZ_SIZE, language=language
            )
        )
        return made.task_id

    def make_infographic(self, notebook_id: str) -> None:
        """Have an infographic made of all the notebook holds, in the language the account's
        output is in, not waiting for it to be ready."""
        language = self._portal.call(self._client.settings.get_output_language)
        self._portal.call(
            lambda: self._client.artifacts.generate_infographic(notebook_id, language=language)
        )

    def infographic(self, notebook_id: str) -> bytes | None:
        """The image of the notebook's newest finished infographic, or None where it holds none.

        Raises where the ones it holds are unfinished or failed."""
        with TemporaryDirectory() as made:
            path = Path(made) / "infographic.png"
            try:
                self._portal.call(
                    self._client.artifacts.download_infographic, notebook_id, str(path)
                )
            except ArtifactNotReadyError as exc:
                kind = ArtifactType.INFOGRAPHIC
                if self._portal.call(self._client.artifacts.list, notebook_id, kind):
                    raise NotebookLMError("the notebook holds one unfinished or failed") from exc
                return None
            return path.read_bytes()


@contextmanager
def open_notebooklm() -> Generator[NotebookLM]:
    """Open NotebookLM under the stored login for as long as the block runs."""
    with start_blocking_portal() as portal, ExitStack() as stack:
        try:
            client = stack.enter_context(
                portal.wrap_async_context_manager(NotebookLMClient.from_storage())
            )
        except (NotebookLMError, httpx.HTTPError, OSError, ValueError) as exc:
            # The library raises each of these while loading a login: a file not there
            # or not readable as one, a sign-in page, a refused connection.
            raise NotebookLMUnavailableError(f"{type(exc).__name__}: {exc}") from exc
        yield NotebookLM(client, portal)
