"""A merge candidate in a review: a pair of concept notes that may be about one concept, with
a box for each of the reader's two answers.

`kboat-curate` carries out the merges the reader chose, and a line below the boxes says when.
"""

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kboat.io_utils import atomic_write_text, list_note_dir, unread_dir
from kboat.schema import REVIEWS_DIR
from kboat.write import BadInputError

_MERGE = "merge"
_KEEP = "keep separate"
_ITEM = re.compile(r"^- `merge candidate:` (.+)$", re.MULTILINE)
# What stands above it is the candidate's, whatever lines its reader added.
_NEXT = re.compile(r"^(?:- `merge candidate:` |#{1,6} )", re.MULTILINE)
_MERGED = re.compile(r"^[ \t]*- merged \d{4}-\d{2}-\d{2}", re.MULTILINE)


@dataclass(frozen=True)
class _Candidate:
    text: str
    # Whether each answer is ticked.
    merge: bool
    keep: bool
    merged: bool
    # Where the lines of its boxes stand in the note, one of them at least.
    boxes: tuple[tuple[int, int], ...]

    @property
    def settled(self) -> bool:
        return self.merge != self.keep

    @property
    def to_merge(self) -> bool:
        return self.merge and not self.keep and not self.merged

    @property
    def id(self) -> str:
        """A name that is safe in a command, which the text, a model's, is not."""
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:12]


def offered(candidate: str) -> list[str]:
    """The lines that ask the reader about `candidate`."""
    return [f"- `merge candidate:` {candidate}", f"  - [ ] {_MERGE}", f"  - [ ] {_KEEP}"]


def waits(note: str) -> bool:
    """Whether a candidate in `note` has no answer, or both."""
    return any(not candidate.settled for candidate in _candidates(note))


def without_boxes(note: str) -> str:
    """`note` with neither box of any merge candidate in it."""
    for candidate in reversed(_candidates(note)):
        for start, end in reversed(candidate.boxes):
            note = note[:start] + note[end:]
    return note


def chosen(vault: Path) -> dict[str, list[dict[str, Any]]]:
    """Each candidate to merge that is not merged yet, by `id`, `review` and `candidate`, and
    the `{path, error}` of each review that could not be read, or of their folder.
    """
    told: dict[str, list[dict[str, Any]]] = {"chosen": [], "unread": []}
    for path, note in _reviews(vault, told["unread"]):
        told["chosen"] += [
            {"id": candidate.id, "review": path.name, "candidate": candidate.text}
            for candidate in _candidates(note)
            if candidate.to_merge
        ]
    return told


def mark_merged(vault: Path, which: str, today: str) -> list[dict[str, Any]]:
    """Say below each candidate with the id `which`, as `chosen` gives it, that it was merged
    on `today`. Returns the `{path, error}` of what could not be read, which may hold one too.

    Raises `BadInputError` where every review was read and none has one to merge. The caller
    holds the vault lock.
    """
    unread: list[dict[str, Any]] = []
    marked = False
    for path, note in _reviews(vault, unread):
        ends = [c.boxes[-1][1] for c in _candidates(note) if c.to_merge and c.id == which]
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
        unread.append({"path": REVIEWS_DIR, "error": unread_dir(exc)})
        return
    for path in paths:
        try:
            note = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            unread.append({"path": f"{REVIEWS_DIR}/{path.name}", "error": str(exc)})
        else:
            yield path, note


def _candidates(note: str) -> list[_Candidate]:
    """The merge candidates in `note`, but for one whose boxes are both gone."""
    found: list[_Candidate] = []
    for item in _ITEM.finditer(note):
        after = _NEXT.search(note, item.end())
        end = after.start() if after else len(note)
        merge, keep = (_box(label, note, item.end(), end) for label in (_MERGE, _KEEP))
        if merge or keep:
            found.append(
                _Candidate(
                    text=item[1],
                    merge=merge is not None and merge[1] != " ",
                    keep=keep is not None and keep[1] != " ",
                    merged=_MERGED.search(note, item.end(), end) is not None,
                    boxes=tuple(sorted(box.span() for box in (merge, keep) if box)),
                )
            )
    return found


def _box(label: str, note: str, start: int, end: int) -> re.Match[str] | None:
    """The line of the box `label` in that part of `note`, whatever was added after it."""
    line = re.compile(rf"^[ \t]*- \[(.)\] {label}(?![A-Za-z]).*$", re.MULTILINE)
    return line.search(note, start, end)
