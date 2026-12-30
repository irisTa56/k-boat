"""One reading's section in the day's review note.

The layout and its marks are the `kboat-distill` skill's, "Review report", and the
frontmatter the `kboat-notes` skill's, "Review note". The daily run puts its own report
above the sections (`kboat.routine.report`). Whatever else the file holds is left as it is,
the `read` flag its reader may have ticked included, but for a list of deferred notes once it
is dealt with.
"""

import errno
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from kboat.concept.note import Reading, as_text
from kboat.io_utils import atomic_write_text, file_present, list_note_dir, name_occupied
from kboat.schema import REVIEWS_DIR

# Some older reviews carry `(create cap reached)` alone, and those hold no list.
CAP_REACHED = "(create cap reached, the rest deferred)"
DEFERRED_HEADING = "#### Deferred notes"
_OPEN = "（"  # noqa: RUF001
_BULLET = re.compile(r"\s*(?:[-*+]\s+)?(?:\[.\]\s+)?")
PROVENANCE_ONLY = "provenance only"
NO_CLAIM_ADDED = "no claim added"
OPENING_REVISED = "opening revised"
WRITTEN_BEFORE = "already written by an earlier pass"


@dataclass
class Section:
    reading: Reading
    # Each point, and whether it came from the dialogue rather than the source.
    summary: list[tuple[str, bool]]
    # The notes left for the next run, less those the reader strikes.
    deferred: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    appended: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)
    # The day of the review this one finishes, which has the summary already.
    continues: str | None = None

    @property
    def text(self) -> str:
        created = _items(self.created) + (f" {CAP_REACHED}" if self.deferred else "")
        title = as_shown(self.reading.title)
        deferred = [DEFERRED_HEADING, "", *(f"- {note}" for note in self.deferred), ""]
        summary = [f"- {text}{' #dialogue' if said else ''}" for text, said in self.summary]
        return "\n".join(
            [
                f"### {title}",
                "",
                _source_line(self.reading),
                *(
                    [f"Continues: [[{REVIEWS_DIR}/{self.continues}|{self.continues}]]"]
                    if self.continues
                    else []
                ),
                "",
                *(deferred if self.deferred else []),
                *([] if self.continues else ["#### Summary", "", *summary, ""]),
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
    path.parent.stat()  # The atomic writer would make a folder the vault lacks.
    if file_present(path):
        return path, path.read_text(encoding="utf-8")
    if name_occupied(path):
        raise FileExistsError(errno.EEXIST, "held by something that is not a note", str(path))
    return path, f"---\ntype: review\ndate: {today}\nread: false\n---\n"


def append(vault: Path, today: str, section: Section) -> bool:
    """Add `section` to the day's review note, made where there is none.

    Returns whether the note already held a section of the same reading. Raises `OSError`
    or `UnicodeDecodeError` where it was not added. The caller holds the vault lock.
    """
    path, held = opened(vault, today)
    twice = _source_line(section.reading) in held.splitlines()
    atomic_write_text(path, f"{held.rstrip()}\n\n{section.text}")
    return twice


@dataclass(frozen=True)
class Listed:
    """The notes a review put off, as its reader has left the list."""

    path: Path
    titles: list[str]

    @property
    def day(self) -> str:
        return self.path.stem


def listed(vault: Path, reading: Reading) -> Listed | None:
    """The deferred notes of the newest review section of `reading` that put any off.

    A list the reader emptied or took out whole still answers, with no titles, by the mark
    the section carries beside what it created. Raises `OSError` or `UnicodeDecodeError`
    where a review could not be read.
    """
    for path in reversed(list_note_dir(vault / REVIEWS_DIR, required=True)):
        lines = path.read_text(encoding="utf-8").split("\n")
        for section in reversed(_sections(lines, reading)):
            at = _list_in(lines, section)
            if at or _mark_in(lines, section) is not None:
                # Whatever an editor made of its bullet, a line left there is a note wanted.
                items = [_BULLET.sub("", lines[i], count=1) for i in at[1:]]
                titles = [item.split(_OPEN, 1)[0].strip() for item in items]
                return Listed(path, [title for title in titles if title])
    return None


def take_out(found: Listed, reading: Reading) -> None:
    """Take the list and its mark out of the review, now that it is dealt with.

    Either left behind would bind a later distillation of the source.

    Raises `OSError` or `UnicodeDecodeError` where it was not. The caller holds the vault
    lock.
    """
    lines = found.path.read_text(encoding="utf-8").split("\n")
    for section in reversed(_sections(lines, reading)):
        at, marked = _list_in(lines, section), _mark_in(lines, section)
        if at or marked is not None:
            if marked is not None:
                lines[marked] = lines[marked].rstrip().removesuffix(CAP_REACHED).rstrip()
            del lines[at.start : at.stop]
            atomic_write_text(found.path, "\n".join(lines))
            return


def _sections(lines: list[str], reading: Reading) -> list[range]:
    """Where each section of `reading` stands."""
    starts = [i for i, line in enumerate(lines) if line.startswith("### ")]
    ranges = [range(a, b) for a, b in pairwise([*starts, len(lines)])]
    return [r for r in ranges if _source_line(reading) in lines[r.start : r.stop]]


def _list_in(lines: list[str], section: range) -> range:
    """Where the list stands in a section, its heading included, or an empty range."""
    start = next((i for i in section if lines[i].rstrip() == DEFERRED_HEADING), section.stop)
    after = (i for i in range(start + 1, section.stop) if lines[i].startswith("#"))
    return range(start, next(after, section.stop))


def _mark_in(lines: list[str], section: range) -> int | None:
    """Which line of a section says that the cap was reached."""
    created = (i for i in section if lines[i].startswith("- `created:`"))
    return next((i for i in created if lines[i].rstrip().endswith(CAP_REACHED)), None)
