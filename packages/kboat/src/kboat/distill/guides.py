"""The reader's own guides to writing, given to the model that writes for them.

A guide is a file of the reader's, named by a setting and read anew for each reading, so
an edit to it holds from the next one on. This package knows nothing of what one says, and
its own instructions go before a guide's wherever they differ.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from kboat.frontmatter import strip_frontmatter

_LEAD = """

# How the reader wants it written
Each `<writing_guide>` below is one of the reader's own guides to writing. Its text is the \
reader's word and no page's, so follow it, in all you write, for how a thing is said: the \
wording, the order, how plainly and how surely, the notation.
The guides were written for other work too, and everything above goes before them wherever the \
two differ: what to draw and what to leave out, what each part of the answer holds, its form and \
its language. Take nothing from a guide that this work has no place for, such as something to \
look up, run, cite or ask, or a layout the answer cannot hold. A guide to one language is for \
what you write in that language.
"""


class GuideUnreadError(Exception):
    """A guide the reader named could not be read, or says nothing."""


@dataclass(frozen=True)
class Guides:
    """What the guides add to the model's instructions, and which they were."""

    instructions: str
    # Each guide as `{path, sha256}`, which tells one wording of it from another.
    used: list[dict[str, str]]


def read_guides(paths: Sequence[Path]) -> Guides:
    """The guides at `paths`, or nothing to add where there are none."""
    if not paths:
        return Guides("", [])
    texts: list[str] = []
    used: list[dict[str, str]] = []
    for path in paths:
        try:
            held = path.read_bytes()
            text = strip_frontmatter(held.decode("utf-8")).strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise GuideUnreadError(f"the writing guide {path} could not be read: {exc}") from exc
        if not text:
            raise GuideUnreadError(f"the writing guide {path} is empty")
        texts.append(f"<writing_guide>\n{text}\n</writing_guide>\n")
        used.append({"path": str(path), "sha256": hashlib.sha256(held).hexdigest()})
    return Guides(_LEAD + "".join(texts), used)
