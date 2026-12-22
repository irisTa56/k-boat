"""Write concept notes as files under the knowledge root.

Basic Memory indexes the files as they change, and nothing here waits for it: a write is
done once the file reads back as what was meant. The `permalink` Basic Memory adds to a
note it indexes can arrive at any moment, so a difference in that field alone is neither
a change to the note nor a write that went wrong.
"""

from collections.abc import Callable
from pathlib import Path

from kboat.concept.note import check_title
from kboat.frontmatter import strip_frontmatter
from kboat.io_utils import atomic_write_text, name_occupied
from kboat.knowledge import CONCEPTS_DIR, frontmatter


class TitleTakenError(Exception):
    """A title whose filename is already held."""


class NoteChangedError(Exception):
    """A note that is no longer what its reader read."""


class NotLandedError(Exception):
    """A note that did not read back as it was written."""


def _content(text: str) -> tuple[dict[str, object] | None, str]:
    fields = frontmatter(text)
    if fields is not None:
        fields.pop("permalink", None)
    return fields, strip_frontmatter(text)


def _write(path: Path, text: str) -> None:
    atomic_write_text(path, text)
    try:
        landed = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise NotLandedError(f"{path.name} could not be read back: {exc}") from exc
    if _content(landed) != _content(text):
        raise NotLandedError(f"{path.name} does not read back as it was written")


def create(root: Path, title: str, text: str) -> Path:
    """File `text` as the concept note titled `title`, and return its path."""
    check_title(title)
    path = root / CONCEPTS_DIR / f"{title}.md"
    # The atomic writer would make a missing folder, and so a base under a mis-set root.
    path.parent.stat()
    if name_occupied(path):
        raise TitleTakenError(f"{path.name} is already there")
    _write(path, text)
    return path


def rewrite(path: Path, read: str, compose: Callable[[str], str]) -> None:
    """Replace the note at `path` with what `compose` makes of its current text.

    `read` is the text the change was decided on; a note that has changed since is left
    alone. `compose` is given the file's own text rather than `read`, which keeps a
    `permalink` added in between.
    """
    current = path.read_text(encoding="utf-8")
    if _content(current) != _content(read):
        raise NoteChangedError(f"{path.name} changed after it was read")
    text = compose(current)
    if text != current:
        _write(path, text)
