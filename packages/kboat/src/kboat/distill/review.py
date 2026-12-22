"""One reading's section in the day's review note.

The layout and its marks are the `kboat-distill` skill's, "Review report", and the
frontmatter the `kboat-notes` skill's, "Review note". The file is only ever appended to:
a section, and the `read` flag its reader may have ticked, are left as they are.
"""

import errno
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kboat.concept.note import Reading, as_text
from kboat.io_utils import atomic_write_text, file_present, name_occupied
from kboat.schema import REVIEWS_DIR

CAP_REACHED = "(create cap reached)"
PROVENANCE_ONLY = "provenance only"
NO_CLAIM_ADDED = "no claim added"
OPENING_REVISED = "opening revised"
WRITTEN_BEFORE = "already written by an earlier pass"


@dataclass
class Section:
    reading: Reading
    # Each point, and whether it came from the dialogue rather than the source.
    summary: list[tuple[str, bool]]
    # The notes the cap put off, which the reader may ask for at once.
    deferred: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    appended: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        created = _items(self.created) + (f" {CAP_REACHED}" if self.deferred else "")
        # Obsidian hides what stands between two `%%`.
        title = as_text(self.reading.title).replace("%%", r"%\%")
        deferred = ["#### Deferred notes", "", *(f"- {note}" for note in self.deferred), ""]
        return "\n".join(
            [
                f"### {title}",
                "",
                _source_line(self.reading),
                "",
                *(deferred if self.deferred else []),
                "#### Summary",
                "",
                *(f"- {text}{' #dialogue' if said else ''}" for text, said in self.summary),
                "",
                "#### Basic Memory Report",
                "",
                f"- `created:` {created}",
                f"- `appended-to:` {_items(self.appended)}",
                f"- `related in KB:` {_items(self.related)}",
                f"- `kept from dialogue:` {_items(self.kept)}",
                f"- `corrected from dialogue:` {_items(self.corrected)}",
                f"- `skipped (dup of):` {_items(self.skipped)}",
                f"- `uncreated candidates:` {_items(self.candidates)}",
                f"- `merge candidates:` {_items(self.merges)}",
                "",
            ]
        )


def noted(title: str, phrase: str) -> str:
    """A note's name with what is said of it, in the brackets the review's lines take."""
    return f"{title}（{phrase}）"  # noqa: RUF001


def _items(items: Sequence[str]) -> str:
    return "; ".join(items) or "none"


def _source_line(reading: Reading) -> str:
    return f"Source: {reading.locator}"


def append(vault: Path, today: str, section: Section) -> bool:
    """Add `section` to the day's review note, made where there is none.

    Returns whether the note already held a section of the same reading. Raises `OSError`
    or `UnicodeDecodeError` where it was not added. The caller holds the vault lock.
    """
    path = vault / REVIEWS_DIR / f"{today}.md"
    path.parent.stat()  # The atomic writer would make a folder the vault lacks.
    if file_present(path):
        held = path.read_text(encoding="utf-8")
    elif name_occupied(path):
        raise FileExistsError(errno.EEXIST, "held by something that is not a note", str(path))
    else:
        held = f"---\ntype: review\ndate: {today}\nread: false\n---\n"
    twice = _source_line(section.reading) in held.splitlines()
    atomic_write_text(path, f"{held.rstrip()}\n\n{section.text}")
    return twice
