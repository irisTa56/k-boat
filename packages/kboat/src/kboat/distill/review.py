"""One reading's section in the day's review note.

The layout and its marks are the `kboat-distill` skill's, "Review report", and the
frontmatter the `kboat-notes` skill's, "Review note". The daily run puts its own report
above the sections (`kboat.routine.report`). Whatever else the file holds is left as it is,
but for the `done` flag, which a section with something to check clears.
"""

import errno
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from kboat.concept.note import Reading, as_text
from kboat.frontmatter import (
    NOTE_READ_ERRORS,
    FrontmatterError,
    is_iso_date,
    parse_frontmatter,
    set_field,
)
from kboat.io_utils import atomic_write_text, file_present, list_note_dir, name_occupied
from kboat.schema import REVIEWS_DIR, latest_review_name

_OPEN = "（"  # noqa: RUF001
PROVENANCE_ONLY = "provenance only"
NO_CLAIM_ADDED = "no claim added"
OPENING_REVISED = "opening revised"
WRITTEN_BEFORE = "already written by an earlier pass"


@dataclass
class Section:
    reading: Reading
    created: list[str] = field(default_factory=list)
    appended: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)
    merges: list[str] = field(default_factory=list)
    # The name of the infographic's file, where the vault holds one.
    infographic: str | None = None

    @property
    def to_check(self) -> list[str]:
        return [
            f"- [ ] `{label}:` {item}"
            for label, items in (
                ("corrected from dialogue", self.corrected),
                ("uncreated candidate", self.candidates),
                ("merge candidate", self.merges),
            )
            for item in items
        ]

    @property
    def text(self) -> str:
        title = as_shown(self.reading.title)
        return "\n".join(
            [
                f"### {title}",
                "",
                _source_line(self.reading),
                "",
                # Folded, since it can give away an answer of a quiz still to be taken.
                *(
                    ["> [!info]- Infographic", f"> ![[{self.infographic}]]", ""]
                    if self.infographic
                    else []
                ),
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


class _StuckError(Exception):
    """What stands at the fixed name can neither be written to nor renamed."""


@dataclass(frozen=True)
class Day:
    """The day's review note: where it is, and what it holds, or what a new one would."""

    path: Path
    held: str
    # What `write` renames first, in order, each with its new path: an earlier day's review off
    # the fixed name, and the day's own from its date to `path`.
    renames: tuple[tuple[Path, Path], ...] = ()
    # Why the note could not have the fixed name the reader set.
    stuck: str | None = None

    def write(self, text: str) -> None:
        """Put `text` in the note, once the fixed name is its own. The caller holds the vault
        lock, and has since `opened`."""
        for old, new in self.renames:
            # The write below flushes the folder that holds every name.
            os.replace(old, new)
        atomic_write_text(self.path, text)


def opened(vault: Path, today: str) -> Day:
    """The day's review note, under the fixed name where one is set and free for it. Nothing is
    written or renamed until `Day.write`.

    Raises `OSError` or `UnicodeDecodeError` where no writer may put it.
    """
    folder = vault / REVIEWS_DIR
    # The atomic writer would make a folder the vault lacks.
    list_note_dir(folder, required=True)
    dated = folder / f"{today}.md"
    new = f"---\ndate: {today}\ndone: false\n---\n"
    day = Day(dated, new)
    if (name := latest_review_name()) is not None:
        try:
            held, renames = _at_fixed_name(folder, name, today)
        except _StuckError as exc:
            day = replace(day, stuck=str(exc))
        else:
            if held is not None:
                return Day(folder / f"{name}.md", held)
            day = Day(folder / f"{name}.md", new, renames)
    # Where it is there, the day began in it: the name was set, or was free, only later.
    if file_present(dated):
        held = dated.read_text(encoding="utf-8")
        if day.path != dated and _says(held) == today:
            return replace(day, held=held, renames=(*day.renames, (dated, day.path)))
        return replace(day, path=dated, held=held)
    if name_occupied(dated):
        raise FileExistsError(errno.EEXIST, "held by something that is not a note", str(dated))
    return day


def _at_fixed_name(
    folder: Path, name: str, today: str
) -> tuple[str | None, tuple[tuple[Path, Path], ...]]:
    """What the note at the fixed name holds, where it is of `today`, or else the renames that
    free the name, if it takes any."""
    if Path(name).name != name or name.endswith(".md") or is_iso_date(name):
        raise _StuckError(f"`KBOAT_LATEST_REVIEW_NAME` is no name for the day's review: {name}")
    path = folder / f"{name}.md"
    shown = f"{REVIEWS_DIR}/{path.name}"
    try:
        if not file_present(path):
            if name_occupied(path):
                raise _StuckError(f"{shown} is held by something that is not a note")
            return None, ()
        held = path.read_text(encoding="utf-8")
        day = parse_frontmatter(held).get("date")
        if day == today:
            return held, ()
        if not is_iso_date(day) or day > today:
            raise _StuckError(f"{shown} has no `date` of today or of a day before it")
        target = folder / f"{day}.md"
        # Obsidian makes an empty note where a link to the day is clicked before the rename.
        if name_occupied(target) and not (file_present(target) and not target.read_bytes().strip()):
            raise _StuckError(f"{shown} is of {day}, but {REVIEWS_DIR}/{target.name} is taken")
    except NOTE_READ_ERRORS as exc:
        raise _StuckError(f"{shown} could not be read or renamed: {exc}") from exc
    return None, ((path, target),)


def _says(note: str) -> object:
    """The day the note says it is of, if it says any."""
    try:
        return parse_frontmatter(note).get("date")
    except FrontmatterError:
        return None


def stuck(vault: Path, today: str) -> str | None:
    """Why the day's review cannot have the fixed name the reader set, if it cannot."""
    try:
        return opened(vault, today).stuck
    except OSError, UnicodeDecodeError:
        # Whoever writes the review meets the same, and tells it.
        return None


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


def append(vault: Path, today: str, section: Section) -> tuple[Path, bool]:
    """Add `section` to the day's review note, made where there is none.

    Returns the note, and whether it already held a section of the same reading. Raises `OSError`
    or `UnicodeDecodeError` where it was not added. The caller holds the vault lock.
    """
    day = opened(vault, today)
    held = day.held
    twice = _source_line(section.reading) in held.splitlines()
    held = undone(held) if section.to_check else held
    day.write(f"{held.rstrip()}\n\n{section.text}")
    return day.path, twice
