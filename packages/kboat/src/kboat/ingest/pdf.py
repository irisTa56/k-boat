"""What a PDF file says of itself: whether it is one, its title, and its first page.

The file is one a page served, so `read_head` reads it in a process of its own, which a
file made to keep a reader busy costs a fixed time and not the run.
"""

import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from kboat.io_utils import file_present, name_occupied
from kboat.json_text import display_text

MAGIC = b"%PDF-"
# Below this a response that opens like a PDF is an error or a cut-off transfer.
MIN_BYTES = 1_000
_TIMEOUT = 20
# Titles stand at the top; the rest of a page is its abstract and body.
_MAX_FIRST_PAGE = 4_000


@dataclass(frozen=True)
class PdfHead:
    """The title a PDF's metadata gives, and the text of its first page."""

    title: str
    first_page: str


def is_pdf_file(path: Path) -> bool:
    """Whether the file at `path` is a PDF by its bytes. Raises `OSError` where unread."""
    with path.open("rb") as file:
        return file.read(len(MAGIC)) == MAGIC and path.stat().st_size >= MIN_BYTES


class UnusablePdfError(Exception):
    """Something other than a usable PDF holds the name."""


def pdf_stands(path: Path) -> bool:
    """Whether a PDF holds the name `path`, False where nothing does.

    Raises `UnusablePdfError` where anything else does, and `OSError` where the folder
    or the file could not be read.
    """
    if not name_occupied(path):
        return False
    if not file_present(path):
        raise UnusablePdfError("is held by something that is not a file")
    if not is_pdf_file(path):
        raise UnusablePdfError("is not a usable PDF")
    return True


def read_head(path: Path) -> PdfHead | str:
    """What the PDF at `path` says of itself, or why it could not be read."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", "kboat.ingest.pdf", str(path)],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"the PDF was not read: {exc}"
    if done.returncode != 0:
        last = done.stderr.strip().splitlines()[-1:] or ["no message"]
        return f"the PDF was not read: {display_text(last[0])}"
    return PdfHead(**json.loads(done.stdout))


def _read(path: str) -> PdfHead:
    # Imported here, since only this process needs it.
    from pypdf import PdfReader

    reader = PdfReader(path)
    title = (reader.metadata.title if reader.metadata else None) or ""
    page = reader.pages[0].extract_text() if reader.pages else ""
    return PdfHead(
        " ".join(display_text(title).split()), display_text(page)[:_MAX_FIRST_PAGE].strip()
    )


if __name__ == "__main__":
    json.dump(asdict(_read(sys.argv[1])), sys.stdout)
