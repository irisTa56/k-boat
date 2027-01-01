"""A merge candidate in a review: a pair of concept notes that may be about one concept, with
a box for each of the reader's two answers.

`kboat-curate` carries out the merges the reader chose, and a line below the boxes says when.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from kboat.io_utils import atomic_write_text, file_present, list_note_dir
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
    """Each candidate to merge that is not merged yet, by `review` and `candidate`, and the
    `{path, error}` of each review that could not be read, or of their folder.
    """
    told: dict[str, list[dict[str, Any]]] = {"chosen": [], "unread": []}
    try:
        reviews = sorted(list_note_dir(vault / REVIEWS_DIR, required=True))
    except OSError as exc:
        told["unread"].append({"path": REVIEWS_DIR, "error": str(exc)})
        return told
    for path in reviews:
        try:
            note = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            told["unread"].append({"path": f"{REVIEWS_DIR}/{path.name}", "error": str(exc)})
        else:
            told["chosen"] += [
                {"review": path.name, "candidate": found["text"]} for found in _to_merge(note)
            ]
    return told


def mark_merged(vault: Path, review: str, candidate: str, today: str) -> None:
    """Say below `candidate` in `review`, a note's name as `chosen` gives it, that it was
    merged on `today`. Raises `BadInputError` where the review holds no such candidate to merge.
    """
    path = vault / REVIEWS_DIR / review
    if Path(review).name != review:
        raise BadInputError(f"not the name of a review: {review}")
    with vault_lock(vault):
        note = path.read_text(encoding="utf-8") if file_present(path) else ""
        found = next((f for f in _to_merge(note) if f["text"] == candidate), None)
        if found is None:
            raise BadInputError(f"{review} holds no such candidate to merge: {candidate}")
        at = found.end()
        atomic_write_text(path, f"{note[:at]}\n  - merged {today}{note[at:]}")


def _settled(found: re.Match[str]) -> bool:
    return (found["merge"] == " ") != (found["keep"] == " ")


def _to_merge(note: str) -> Iterator[re.Match[str]]:
    for found in _CANDIDATE.finditer(note):
        if _settled(found) and found["merge"] != " " and found["merged"] is None:
            yield found
