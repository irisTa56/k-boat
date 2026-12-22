"""Read a concept note's Markdown: its headings, its paragraphs, what in it acts when it is
opened, and the shape of its `## Observations` section.

The first three (`headings`, `paragraphs`, `acting`) are what `kboat.concept.note` and
`kboat.concept.vocabulary` compose a note with. The rest of this is about the last,
`classify`, which answers for a writer that edits through Basic Memory.

A concept note accretes across readings, and kboat-distill divides its claims into
`###` groups, one per reading, once a second reading adds claims to it. A new group owes
the note one extra edit where the claims already there carry no heading, and `classify`
answers the question that turns on -- does the section carry any `###` group at all? The
format it reads is specified by the `kboat-notes` skill, "Reading groups".

It is not a report on whether *every* claim in the section is under a heading. A
section whose earliest claims sit bare above its first `###` -- which a half-landed
append leaves behind -- answers `GROUPED`, and the writer reads that state off the
text rather than out of this record.

`classify` answers that and nothing else. It is not a gate on whether the note can be
written to: `bm_edit` resolves its own anchors and returns an error for one it cannot
resolve, which the writer reads and records, so a second
opinion here would only refuse appends that would have landed.

The scan reads the note as `bm_edit` does when it resolves an anchor (basic-memory's
`markdown/sections.py`): the body below the frontmatter, parsed by the same
markdown-it CommonMark preset, with a section running from its heading to the next
heading of the same level or higher. The question is not what the text looks like
line by line but what `bm_edit`'s anchors resolve to when the writer inserts, and a
parser answers that where a hand-kept line classifier drifts from it -- a setext
heading, a heading inside a list item or an HTML block, a fence its list item
closes.
"""

import re
from collections import Counter
from typing import NamedTuple

from markdown_it import MarkdownIt

from kboat.frontmatter import strip_frontmatter

#: The heading that opens the section, as level and text.
OBSERVATIONS_LEVEL = 2
OBSERVATIONS_TEXT = "Observations"

#: Level of the heading that opens a reading group. `####` and deeper are a
#: group's own internal structure, not another group.
GROUP_HEADING_LEVEL = 3

FLAT = "flat"
GROUPED = "grouped"

# basic-memory's own parser: the CommonMark preset with no plugins, since heading
# boundaries need none.
_MARKDOWN = MarkdownIt()
# With the one block Obsidian and Foam know that CommonMark reads as a paragraph.
_WITH_TABLES = MarkdownIt().enable("table")
# With an escaped character kept apart from the text around it, where it opens nothing.
_WITH_ESCAPES = MarkdownIt().disable("text_join")
# An embed with its target, or a comment with what it hides.
_OBSIDIAN_RE = re.compile(r"!\[\[[^\]]*|%%.*?(?:%%|$)")


class Heading(NamedTuple):
    """One heading of a note's body."""

    level: int
    text: str
    line: int  # 0-based line of the body it starts on


def headings(body: str) -> list[Heading]:
    """Every heading in `body`, in document order."""
    tokens = _MARKDOWN.parse(body)
    return [
        Heading(
            level=int(token.tag[1:]),
            text=tokens[index + 1].content.strip(),
            line=token.map[0] if token.map else 0,
        )
        for index, token in enumerate(tokens)
        if token.type == "heading_open"
    ]


def paragraphs(body: str) -> list[str] | None:
    """Each paragraph of `body`, or None where it holds anything else, a link reference
    definition included."""
    definitions: dict[str, object] = {}
    tokens = _WITH_TABLES.parse(body, definitions)
    if definitions.get("references") or any(
        t.type not in ("paragraph_open", "inline", "paragraph_close") for t in tokens
    ):
        return None
    return [token.content for token in tokens if token.type == "inline"]


def acting(text: str) -> Counter[str]:
    """What in the note `text` does more than show text when it is opened, outside code:
    an image, inline HTML, an Obsidian embed (`![[`) or an Obsidian comment (`%%`).

    A mark with a character of it escaped is text. A block of HTML is left out: nothing
    this package adds to a note can open one.
    """
    found: Counter[str] = Counter()
    for block in _WITH_ESCAPES.parse(strip_frontmatter(text)):
        shown = ""
        for token in block.children or []:
            if token.type == "image":
                found[f"![{token.content}]({token.attrGet('src')})"] += 1
            elif token.type == "html_inline":
                found[token.content] += 1
            shown += " " if token.type in ("code_inline", "text_special") else token.content
        found.update(_OBSIDIAN_RE.findall(shown))
    return found


def classify(text: str) -> str | None:
    """`GROUPED` where the note's Observations section already carries `###` groups, else `FLAT`.

    `None` where `text` carries no `## Observations` heading at all. That is not a
    third shape but a refusal to answer: an omitted redirect and an empty file both
    arrive looking like this, and `FLAT` would
    be an answer about a note the tool never saw. It is the one wrong answer that
    writes -- on a note that is really grouped, the writer's flat branch mints a
    heading over the real first group, the anchor is there so the edit succeeds, and
    nothing in the run or any later run reports it.

    A note that has the section and nothing in it is still `FLAT`: there is simply
    nothing for a new group to wrap.
    """
    found = headings(strip_frontmatter(text))
    start = next(
        (
            index
            for index, heading in enumerate(found)
            if (heading.level, heading.text) == (OBSERVATIONS_LEVEL, OBSERVATIONS_TEXT)
        ),
        None,
    )
    if start is None:
        return None
    for heading in found[start + 1 :]:
        if heading.level <= OBSERVATIONS_LEVEL:
            break
        if heading.level == GROUP_HEADING_LEVEL:
            return GROUPED
    return FLAT
