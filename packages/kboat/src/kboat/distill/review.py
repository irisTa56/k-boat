"""One reading's section in the day's review note.

The layout and its marks are the `kboat-distill` skill's, "Review report", and the
frontmatter the `kboat-notes` skill's, "Review note". The daily run puts its own report
above the sections (`kboat.routine.report`). Whatever else the file holds is left as it is,
but for the `done` flag, which a section with something to check clears.
"""

import errno
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kboat.concept.note import Reading, as_text
from kboat.frontmatter import FrontmatterError, set_field
from kboat.io_utils import atomic_write_text, file_present, list_note_dir, name_occupied
from kboat.schema import REVIEWS_DIR

_OPEN = "（"  # noqa: RUF001
PROVENANCE_ONLY = "provenance only"
NO_CLAIM_ADDED = "no claim added"
OPENING_REVISED = "opening revised"
WRITTEN_BEFORE = "already written by an earlier pass"


@dataclass
class Section:
    reading: Reading
    # Each point, and whether it came from the dialogue rather than the source; none where the
    # reader has a quiz.
    summary: list[tuple[str, bool]]
    created: list[str] = field(default_factory=list)
    appended: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)

    @property
    def to_check(self) -> list[str]:
        return [
            f"- [ ] `{label}:` {item}"
            for label, items in (
                ("summary", ["read the points above"] if self.summary else []),
                ("corrected from dialogue", self.corrected),
                ("uncreated candidate", self.candidates),
                ("merge candidate", self.merges),
            )
            for item in items
        ]

    @property
    def text(self) -> str:
        title = as_shown(self.reading.title)
        summary = [f"- {text}{' #dialogue' if said else ''}" for text, said in self.summary]
        return "\n".join(
            [
                f"### {title}",
                "",
                _source_line(self.reading),
                "",
                *(["#### Summary", "", *summary, ""] if self.summary else []),
                "#### Basic Memory Report",
                "",
                f"- `created:` {_items(self.created)}",
                f"- `appended-to:` {_items(self.appended)}",
                f"- `related in KB:` {_items(self.related)}",
                f"- `kept from dialogue:` {_items(self.kept)}",
                f"- `skipped (dup of):` {_items(self.skipped)}",
                "",
                *(["#### To check", "", *self.to_check, ""] if self.to_check else []),
            ]
        )


def noted(title: str, phrase: str) -> str:
    """A note's name with what is said of it, in the brackets the review's lines take."""
    return f"{title}{_OPEN}{phrase}）" if phrase else title  # noqa: RUF001


def _items(items: Sequence[str]) -> str:
    return "; ".join(items) or "none"


def _source_line(reading: Reading) -> str:
    return f"Source: {reading.locator}"


def as_shown(text: str) -> str:
    """`as_text`, with nothing of a note it stands in hidden by it: Obsidian hides what
    stands between two `%%`, and shows as math what follows a `$$`, over any lines."""
    return re.sub(r"(?<=%)%|\$", r"\\\g<0>", as_text(text))


def opened(vault: Path, today: str) -> tuple[Path, str]:
    """Where the day's review note is, and what it holds, or what a new one would.

    Raises `OSError` or `UnicodeDecodeError` where no writer may put it.
    """
    path = vault / REVIEWS_DIR / f"{today}.md"
    # The atomic writer would make a folder the vault lacks.
    list_note_dir(path.parent, required=True)
    if file_present(path):
        return path, path.read_text(encoding="utf-8")
    if name_occupied(path):
        raise FileExistsError(errno.EEXIST, "held by something that is not a note", str(path))
    return path, f"---\ntype: review\ndate: {today}\ndone: false\n---\n"


def undone(note: str) -> str:
    """The review `note`, back on its reader's list, or as it is where it has no one `done`."""
    try:
        return set_field(note, "done", "false")
    except FrontmatterError:
        return note


def ticked(vault: Path, line: re.Pattern[str]) -> tuple[frozenset[str], list[dict[str, str]]]:
    """The first group of each line of the reviews that `line` matches from its start, and the
    `{path, error}` of what could not be read for them.

    A review that cannot be read costs its own lines alone.
    """
    try:
        reviews = list_note_dir(vault / REVIEWS_DIR, required=True)
    except OSError as exc:
        return frozenset(), [{"path": REVIEWS_DIR, "error": str(exc)}]
    found: set[str] = set()
    unread: list[dict[str, str]] = []
    for path in reviews:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            unread.append({"path": f"{REVIEWS_DIR}/{path.name}", "error": str(exc)})
        else:
            found.update(match[1] for text in lines if (match := line.match(text)))
    return frozenset(found), unread


def append(vault: Path, today: str, section: Section) -> bool:
    """Add `section` to the day's review note, made where there is none.

    Returns whether the note already held a section of the same reading. Raises `OSError`
    or `UnicodeDecodeError` where it was not added. The caller holds the vault lock.
    """
    path, held = opened(vault, today)
    twice = _source_line(section.reading) in held.splitlines()
    held = undone(held) if section.to_check else held
    atomic_write_text(path, f"{held.rstrip()}\n\n{section.text}")
    return twice
