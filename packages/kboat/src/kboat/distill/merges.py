"""A merge candidate in a review: a pair of concept notes that may be about one concept, with
a box for each of the reader's two answers.

`kboat-curate` carries out the merges the reader chose, and a line below the boxes says when.
"""

import hashlib
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from kboat.io_utils import atomic_write_text, list_note_dir
from kboat.lock import vault_lock
from kboat.schema import REVIEWS_DIR
from kboat.write import BadInputError

_MERGE = "merge"
_KEEP = "keep separate"
_CANDIDATE = re.compile(
    r"^- `merge candidate:` (?P<text>.+)\n"
    rf"[ \t]+- \[(?P<merge>.)\] {_MERGE}[ \t]*\n"
    rf"[ \t]+- \[(?P<keep>.)\] {_KEEP}[ \t]*$"
    r"(?P<merged>\n[ \t]+- merged \d{4}-\d{2}-\d{2}[ \t]*$)?",
    re.MULTILINE,
)


def offered(candidate: str) -> list[str]:
    """The lines that ask the reader about `candidate`."""
    return [f"- `merge candidate:` {candidate}", f"  - [ ] {_MERGE}", f"  - [ ] {_KEEP}"]


def waits(note: str) -> bool:
    """Whether a candidate in `note` has no answer, or both."""
    return any(not _settled(found) for found in _CANDIDATE.finditer(note))


def without(note: str) -> str:
    """`note` with no merge candidate in it."""
    return _CANDIDATE.sub("", note)


def chosen(vault: Path) -> dict[str, list[dict[str, Any]]]:
    """Each candidate to merge that is not merged yet, by `id`, `review` and `candidate`, and
    the `{path, error}` of each review that could not be read, or of their folder.
    """
    told: dict[str, list[dict[str, Any]]] = {"chosen": [], "unread": []}
    for path, note in _reviews(vault, told["unread"]):
        told["chosen"] += [
            {"id": _id(found), "review": path.name, "candidate": found["text"]}
            for found in _to_merge(note)
        ]
    return told


def mark_merged(vault: Path, which: str, today: str) -> list[dict[str, Any]]:
    """Say below each candidate with the id `which`, as `chosen` gives it, that it was merged
    on `today`. Returns the `{path, error}` of what could not be read, which may hold one too.

    Raises `BadInputError` where every review was read and none has one to merge.
    """
    unread: list[dict[str, Any]] = []
    with vault_lock(vault):
        marked = False
        for path, note in _reviews(vault, unread):
            ends = [found.end() for found in _to_merge(note) if _id(found) == which]
            for at in reversed(ends):
                note = f"{note[:at]}\n  - merged {today}{note[at:]}"
            if ends:
                atomic_write_text(path, note)
                marked = True
    if not marked and not unread:
        raise BadInputError(f"no review holds a candidate to merge with the id {which}")
    return unread


def _reviews(vault: Path, unread: list[dict[str, Any]]) -> Iterator[tuple[Path, str]]:
    """Each review and what it holds; what could not be read goes into `unread`."""
    try:
        paths = sorted(list_note_dir(vault / REVIEWS_DIR, required=True))
    except OSError as exc:
        unread.append({"path": REVIEWS_DIR, "error": str(exc)})
        return
    for path in paths:
        try:
            note = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            unread.append({"path": f"{REVIEWS_DIR}/{path.name}", "error": str(exc)})
        else:
            yield path, note


def _id(found: re.Match[str]) -> str:
    """A name for a candidate that is safe in a command, which its text, a model's, is not."""
    return hashlib.sha256(found["text"].encode("utf-8")).hexdigest()[:12]


def _settled(found: re.Match[str]) -> bool:
    return (found["merge"] == " ") != (found["keep"] == " ")


def _to_merge(note: str) -> Iterator[re.Match[str]]:
    for found in _CANDIDATE.finditer(note):
        if _settled(found) and found["merge"] != " " and found["merged"] is None:
            yield found
