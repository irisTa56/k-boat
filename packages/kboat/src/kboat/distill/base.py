"""The knowledge base as one distillation reads it."""

from dataclasses import dataclass
from pathlib import Path

from kboat.concept.note import NoteShapeError
from kboat.concept.vocabulary import VOCABULARY_FILE, read_vocabulary
from kboat.io_utils import list_note_dir
from kboat.knowledge import CONCEPTS_DIR


class BaseUnreadError(Exception):
    """The knowledge base could not be read whole, which says nothing of what it holds."""


@dataclass(frozen=True)
class Base:
    root: Path
    # Each concept note's text by its title, which is its filename.
    notes: dict[str, str]
    vocabulary: str

    def path(self, title: str) -> Path:
        return self.root / CONCEPTS_DIR / f"{title}.md"

    def held_as(self, title: str) -> str | None:
        """The title of the note that would hold the filename of `title`, if one does."""
        return next((t for t in self.notes if t.casefold() == title.casefold()), None)


def read_base(root: Path) -> Base:
    """Every concept note and the tag vocabulary, or `BaseUnreadError`.

    One note that cannot be read fails the whole: a concept it holds would be made again.
    """
    try:
        paths = list_note_dir(root / CONCEPTS_DIR, required=True)
        notes = {path.stem: path.read_text(encoding="utf-8") for path in paths}
        vocabulary = (root / VOCABULARY_FILE).read_text(encoding="utf-8")
        read_vocabulary(vocabulary)
    except (OSError, UnicodeDecodeError, NoteShapeError) as exc:
        raise BaseUnreadError(f"the knowledge base could not be read: {exc}") from exc
    return Base(root, notes, vocabulary)
