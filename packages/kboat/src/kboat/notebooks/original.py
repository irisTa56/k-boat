"""Whether a source's notebook still holds the original it was made for.

A notebook also collects the dialogues its reader saves into it, and NotebookLM has
dropped an original from one that stands otherwise unchanged. The rule telling an
original from the rest is `kboat-notes`' "One notebook per source (1:1)".
"""

from collections.abc import Collection
from dataclasses import dataclass
from enum import Enum, auto

from kboat.canonical import canonical_url
from kboat.nblm import Held, NotebookLM, NotebookLMError

# How NotebookLM types a dialogue the reader saved into the notebook, which is the one
# thing there that can never be the original.
DIALOGUE = "gemini_chat"


@dataclass(frozen=True)
class Identity:
    """What a source note says that tells its original."""

    title: str | None
    source_type: str | None
    url: str | None


class State(Enum):
    """What a look into a notebook found."""

    FOUND = auto()
    # The notebook stands and holds nothing that could be the original.
    LOST = auto()
    # The notebook holds something that could be the original and is not shown to be.
    AMBIGUOUS = auto()
    # The account no longer has the notebook.
    GONE = auto()
    # The look could not be made, which says nothing of the notebook.
    FAILED = auto()


@dataclass(frozen=True)
class Look:
    state: State
    # The original, where it was found.
    original: Held | None
    # Why the original was not found; None where it was.
    reason: str | None

    def shown(self) -> dict[str, str | None]:
        """What a report says of a notebook this look did not find the original in."""
        return {"state": self.state.name.lower(), "reason": self.reason}


def is_original(held: Held, source: Identity) -> bool:
    """Whether this is the source the notebook was made for."""
    if held.kind == DIALOGUE:
        return False
    if source.source_type == "pdf":
        return held.kind == "pdf"
    if held.url is None:
        # A rescued page, uploaded as text under the note's title.
        return bool(source.title) and held.title == source.title
    return source.url is not None and canonical_url(held.url) == canonical_url(source.url)


def look(nblm: NotebookLM, notebook_id: str, source: Identity, stored: Collection[str]) -> Look:
    """Look for `source`'s original in its notebook.

    `stored` is every notebook id the vault's sources name, which is what tells a
    notebook that is gone from a listing of another account.
    """
    try:
        held = nblm.sources(notebook_id)
    except NotebookLMError as exc:
        state, reason = _unlisted(nblm, notebook_id, stored, exc)
        return Look(state, None, reason)
    return seen(held, source)


def seen(held: Collection[Held], source: Identity) -> Look:
    """What a notebook holding `held` shows of `source`'s original."""
    matches = [h for h in held if is_original(h, source)]
    if len(matches) == 1 and not matches[0].failed:
        return Look(State.FOUND, matches[0], None)
    lost = all(h.kind == DIALOGUE for h in held)
    return Look(State.LOST if lost else State.AMBIGUOUS, None, f"the notebook holds {shown(held)}")


def shown(held: Collection[Held]) -> str:
    """The sources a notebook holds, as a report names them."""
    each = (f"{h.kind} {h.title!r}{' (failed to process)' if h.failed else ''}" for h in held)
    return ", ".join(each) or "nothing"


def _unlisted(
    nblm: NotebookLM, notebook_id: str, stored: Collection[str], exc: NotebookLMError
) -> tuple[State, str]:
    """What it means that a notebook's sources could not be listed."""
    unknown = State.FAILED, f"the notebook's sources could not be listed: {exc}"
    try:
        listed = {nb.id for nb in nblm.notebooks()}
    except NotebookLMError:
        return unknown
    if notebook_id in listed:
        return unknown
    if listed.isdisjoint(stored):
        return State.FAILED, "the account lists no notebook the vault names"
    return State.GONE, "the account no longer lists the notebook"
