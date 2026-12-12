"""Read the recently modified note bodies, newest-first, for the daily pick.

The human keeps their notes in one folder (`kboat.schema.NOTES_DIR`) — date-named
daily notes and topic notes side by side. The daily pick reads what they have been
writing lately and lets the ranker (`kboat-recall`) infer their current interests
from that content; there is no prescribed name, heading or format, and the ranker
is the one that sets aside errands and other notes that say nothing about an
interest. A note is recent when its modification time falls inside a look-back
window (default two weeks) ending `today`, so adding to an old note brings it back
into scope and a note named for a recent date but untouched since does not stay
in. Bounding the window keeps the pick anchored to what the human is engaged with
now rather than stale notes. Only the folder's own `*.md` files are read, not its
subfolders.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from kboat.frontmatter import PLAIN_READ_ERRORS, strip_frontmatter
from kboat.io_utils import list_note_dir, unread_dir

DEFAULT_LOOKBACK_DAYS = 14


@dataclass(frozen=True)
class RecentNote:
    name: str  # the file name without `.md`, which for a topic note is its title
    modified: str  # YYYY-MM-DD, the local calendar day of the last modification
    body: str  # markdown body, frontmatter stripped, surrounding whitespace trimmed


def extract_recent_notes(
    notes_dir: Path,
    today: date,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    *,
    exclude: frozenset[Path] = frozenset(),
) -> tuple[list[RecentNote], list[dict[str, str]]]:
    """Recent note bodies newest-first, and what in scope could not be read.

    A note is in scope when the local calendar day `d` of its modification time
    satisfies `earliest <= d <= today`, where `earliest = today - lookback_days`
    (inclusive of both ends; the upper bound keeps a replayed `--today` from
    reading later edits). A note whose body (after stripping frontmatter) is empty
    or only whitespace is skipped, so it carries no signal into the pick. A path in
    `exclude` is not read at all: it is for a file kept in the same folder that
    another input owns, such as the open-questions backlog.

    Each `path` in the second list is qualified with the folder's own name, since
    one entry can stand for the folder itself.
    """
    unreadable: list[dict[str, str]] = []
    # Not required: the notes are the pick's ambient signal, which it ranks without,
    # so an absent folder yields nothing and says nothing. A refused one is
    # reported rather than read as a fortnight the reader wrote nothing in —
    # nothing else would tell the two apart, since `kboat-doctor` does not check it.
    try:
        found = list_note_dir(notes_dir)
    except OSError as exc:
        return [], [{"path": notes_dir.name, "error": unread_dir(exc)}]
    earliest = today - timedelta(days=lookback_days)
    dated: list[tuple[float, RecentNote]] = []
    for path in found:
        if path in exclude:
            continue
        # Reported rather than skipped: nothing else would tell a note that could not
        # be read, or whose time could not be, from one outside the window.
        rel = f"{notes_dir.name}/{path.name}"
        try:
            mtime = path.stat().st_mtime
        except OSError as exc:
            unreadable.append({"path": rel, "error": str(exc)})
            continue
        # The reader's local calendar day, as `--today` defaults to.
        modified = datetime.fromtimestamp(mtime).date()
        if not earliest <= modified <= today:
            continue
        try:
            body = strip_frontmatter(path.read_text(encoding="utf-8")).strip()
        except PLAIN_READ_ERRORS as exc:
            unreadable.append({"path": rel, "error": str(exc)})
            continue
        if body:
            note = RecentNote(name=path.stem, modified=modified.isoformat(), body=body)
            dated.append((mtime, note))
    dated.sort(key=lambda pair: pair[0], reverse=True)
    return [note for _, note in dated], unreadable
