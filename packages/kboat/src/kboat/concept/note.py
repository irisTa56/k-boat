"""Compose a concept note's text: a new note, or what one more reading adds to one.

The format is specified by the `kboat-notes` skill, "Concept notes" and "Reading groups".
What a claim says, how a group is headed and which claims repeat are its caller's to
decide; where each line goes is decided here. Nothing here reads or writes a file.

A note whose text is not in that format raises `NoteShapeError` rather than being
appended to on a guess, and anything to write that would break it raises `FormatError`.
"""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import pairwise

import yaml

from kboat.concept import (
    GROUP_HEADING_LEVEL,
    OBSERVATIONS_LEVEL,
    OBSERVATIONS_TEXT,
    headings,
    paragraphs,
    unshown_in,
)
from kboat.frontmatter import strip_frontmatter
from kboat.knowledge import WIKILINK_SYNTAX

RELATIONS_TEXT = "Relations"
SOURCE = "- [source] "
#: A facet tag, as a regular expression.
TAG = r"[a-z0-9]+(?:-[a-z0-9]+)*"

#: Characters Basic Memory's `sanitize_for_filename` replaces in a title's filename.
_NOT_IN_A_FILENAME = '/\\<>:"|?*'
#: Short of the 255 bytes a filename may take, for `.md` and the atomic writer's suffix.
_TITLE_BYTES = 200

_CATEGORY_RE = re.compile(r"[a-z][a-z0-9_-]+")
_RELATION_RE = re.compile(r"[a-z][a-z0-9_]*")
_FENCE_RE = re.compile(r"\s*(?:```|~~~)")
#: What opens a link, an image, an HTML tag or a tag in a page's title, the backtick of a code
#: span, where an escape would show, and the backslash that would undo an escape.
_TITLE_MARKUP_RE = re.compile(r"[\\\[<`]|(?<!\S)#")
_LOCATOR_RE = re.compile(r"https?://[^\s<>]+|ASIN:[A-Z0-9]+")
_GROUNDING_RE = re.compile(r"#(?:grounded|dialogue)\b")
#: Basic Memory reads what starts so as an observation, in a paragraph as in a list item.
_OBSERVATION_RE = re.compile(r"\[[^\[\]]*\]\s")
#: It reads any text holding a word that starts with `#` as one too.
_HASH_WORD_RE = re.compile(r"(?<!\S)#")
_TAG_RE = re.compile(TAG)


class NoteShapeError(ValueError):
    """A note whose text is in no shape an append can be placed into."""


class FormatError(ValueError):
    """Something to write that the concept-note format does not admit."""


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _read_as_observation(text: str) -> bool:
    """Whether Basic Memory would index `text`, a paragraph's or a heading's, as a claim."""
    return bool(_OBSERVATION_RE.match(text) or _HASH_WORD_RE.search(text))


def as_text(title: str) -> str:
    """A page's title on one line, with what Markdown would read in it escaped."""
    return _TITLE_MARKUP_RE.sub(r"\\\g<0>", _one_line(title))


def check_shown(text: str) -> None:
    """Raise `FormatError` where a page would not show `text` as written, as `Vec<T>` outside
    a code span shows as `Vec`.

    An image is refused whatever its address, since Obsidian requests it as the note opens and
    the model that wrote the address had read untrusted text beside the reader's own.
    """
    if hidden := unshown_in(text):
        raise FormatError(
            "read as HTML, a link or an image and not shown as written, "
            f"so write it as code: {hidden}"
        )


def check_title(title: str) -> None:
    """Raise `FormatError` where a wikilink written as `title` could not reach its note.

    The rule is the `kboat-notes` skill's, "Concept notes".
    """
    if title != _one_line(title) or not title.isprintable():
        raise FormatError(f"a title is one line of single-spaced text: {title!r}")
    if any(char in title for char in _NOT_IN_A_FILENAME + WIKILINK_SYNTAX) or "--" in title:
        raise FormatError(f"a character a title does not carry: {title!r}")
    if not title or title[0] in ".-" or title[-1] in ".-":
        raise FormatError(f"a title is not empty, and no `.` or `-` is at its ends: {title!r}")
    if len(title.encode()) > _TITLE_BYTES:
        raise FormatError(f"a title too long for a filename: {title!r}")


def check_tag(tag: str) -> None:
    """Raise `FormatError` where `tag` is not lower-case words joined by `-`."""
    if not _TAG_RE.fullmatch(tag):
        raise FormatError(f"a tag is lower-case words joined by `-`: {tag!r}")


@dataclass(frozen=True)
class Claim:
    """One observation, tagged by whether the reading's source supports it.

    `code` is what the claim's line cannot hold, a formula or an example of several lines.
    """

    category: str
    text: str
    grounded: bool
    code: str = ""

    def __post_init__(self) -> None:
        # One character between brackets is a checkbox, and `source` a provenance line.
        if not _CATEGORY_RE.fullmatch(self.category) or self.category == "source":
            raise FormatError(f"not an observation category: {self.category!r}")
        if not self.text.strip():
            raise FormatError("a claim says nothing")
        if any(_FENCE_RE.match(line) for line in self.text.splitlines()):
            raise FormatError(f"a code block inside a claim's line: {self.text!r}")
        if _GROUNDING_RE.search(self.text):
            raise FormatError(f"a claim carries a grounding tag of its own: {self.text!r}")
        check_shown(self.text)

    @property
    def line(self) -> str:
        grounding = "grounded" if self.grounded else "dialogue"
        return f"- [{self.category}] {_one_line(self.text)} #{grounding}"

    @property
    def lines(self) -> list[str]:
        """The claim's line, with its code fenced and indented under it."""
        code = _trimmed(self.code.splitlines())
        if not code:
            return [self.line]
        longest = max((len(run) for run in re.findall("`+", self.code)), default=0)
        fence = "`" * max(3, longest + 1)
        block = (f"{fence}text", *code, fence)
        return [self.line, *(f"  {line}" if line else "" for line in block)]


@dataclass(frozen=True)
class Reading:
    """What was read: its title, and the URL or `ASIN:<asin>` that names it."""

    title: str
    locator: str

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise FormatError("a reading has no title")
        if not _LOCATOR_RE.fullmatch(self.locator):
            raise FormatError(f"neither a URL nor an ASIN: {self.locator!r}")

    @property
    def line(self) -> str:
        """The provenance line that closes this reading's claims."""
        locator = self.locator if self.locator.startswith("ASIN:") else f"<{self.locator}>"
        return f"{SOURCE}{as_text(self.title)} — {locator}"


@dataclass(frozen=True)
class Relation:
    """A link to another concept note, by its title."""

    kind: str
    target: str

    def __post_init__(self) -> None:
        if not _RELATION_RE.fullmatch(self.kind):
            raise FormatError(f"not a relation type: {self.kind!r}")
        check_title(self.target)

    @property
    def line(self) -> str:
        return f"- {self.kind} [[{self.target}]]"


@dataclass
class _Note:
    """A note cut into parts, each a list of lines; joined, they are the note.

    `bare`, each group and `relations` open with their own heading's line.
    """

    front: list[str]
    opening: list[str]
    bare: list[str]
    groups: list[list[str]]
    relations: list[str]

    @property
    def text(self) -> str:
        parts = [self.front, self.opening, self.bare, *self.groups, self.relations]
        return "\n".join(line for part in parts for line in part)


def _parse(text: str) -> _Note:
    body = strip_frontmatter(text)
    front = text[: len(text) - len(body)].split("\n")[:-1]
    if not front:
        raise NoteShapeError("the note has no frontmatter")
    lines = body.split("\n")
    found = headings(body)
    if [(h.level, h.text) for h in found if h.level <= OBSERVATIONS_LEVEL] != [
        (OBSERVATIONS_LEVEL, OBSERVATIONS_TEXT),
        (OBSERVATIONS_LEVEL, RELATIONS_TEXT),
    ]:
        raise NoteShapeError("the note's sections are not `## Observations`, then `## Relations`")
    if any(not lines[h.line].startswith("#") for h in found):
        raise NoteShapeError("a heading is not a `#` line of its own")
    if len({h.text for h in found}) < len(found):
        raise NoteShapeError("two headings share one text")
    observations, relations = (h.line for h in found if h.level == OBSERVATIONS_LEVEL)
    if not all(observations <= h.line <= relations for h in found):
        raise NoteShapeError("a heading sits outside Observations")
    groups = [h.line for h in found if h.level == GROUP_HEADING_LEVEL]
    cuts = [*groups, relations]
    note = _Note(
        front=front,
        opening=lines[:observations],
        bare=lines[observations : cuts[0]],
        groups=[lines[start:end] for start, end in pairwise(cuts)],
        relations=lines[relations:],
    )
    blocks = note.groups if note.groups and not _held(note.bare) else [note.bare, *note.groups]
    if any(not (held := _held(block)) or not held[-1].startswith(SOURCE) for block in blocks):
        raise NoteShapeError("a run of claims is not closed by its provenance line")
    return note


def _held(block: list[str]) -> list[str]:
    """The lines of `block` below its heading that say something."""
    return [line for line in block[1:] if line.strip()]


def _names(line: str, reading: Reading) -> bool:
    """Whether `line` is a provenance line of `reading`."""
    return line.startswith(SOURCE) and line.rstrip().endswith(
        (f" <{reading.locator}>", f" {reading.locator}")
    )


def _holds_claims_of(block: list[str], reading: Reading) -> bool:
    """Whether a provenance line of `reading` directly follows a claim in `block`.

    One that follows another provenance line records that the reading repeated claims,
    which gives it no group of its own.
    """
    return any(
        _names(line, reading) and not before.startswith(SOURCE)
        for before, line in pairwise(_held(block))
    )


@dataclass(frozen=True)
class HeldClaim:
    """One observation a note already holds."""

    line: int  # 0-based, in the whole note
    group: str  # its group's heading, or nothing where it stands under none
    dialogue: bool
    own: bool  # whether the reading asked about is the one that placed it


def claims_held(text: str, reading: Reading) -> list[HeldClaim]:
    """The claims of the note `text`, told apart by whether `reading` placed them."""
    note = _parse(text)
    at = len(note.front) + len(note.opening)
    found: list[HeldClaim] = []
    for block in [note.bare, *note.groups]:
        group = "" if block is note.bare else _heading_text(block)
        run: list[tuple[int, bool]] = []
        for n, line in enumerate(block, at):
            if line.startswith(SOURCE):
                own = _names(line, reading)
                found += [HeldClaim(n, group, dialogue, own) for n, dialogue in run]
                run = []
            elif line.startswith("- "):
                run.append((n, "#dialogue" in line))
        at += len(block)
    return found


def opening_of(text: str) -> str:
    """The prose above `## Observations` in the note `text`."""
    return "\n".join(_parse(text).opening).strip()


def without_dialogue(text: str) -> str:
    """The note `text` without its `#dialogue` claims and the code under them."""
    kept: list[str] = []
    dropping = False
    for line in text.split("\n"):
        if line.startswith("- "):
            dropping = "#dialogue" in line
        elif line.strip() and not line[0].isspace():
            dropping = False
        if not dropping:
            kept.append(line)
    return "\n".join(kept)


def _lines(claims: Sequence[Claim]) -> list[str]:
    return [line for claim in claims for line in claim.lines]


def _trimmed(lines: list[str]) -> list[str]:
    """`lines` without the blank ones at either end."""
    said = [n for n, line in enumerate(lines) if line.strip()]
    return lines[said[0] : said[-1] + 1] if said else []


def _extend(block: list[str], lines: Sequence[str]) -> None:
    """Add `lines` at the end of `block`, above the blank line that closes it."""
    while not block[-1].strip():
        block.pop()
    if len(block) == 1:
        block.append("")
    block.extend([*lines, ""])


def _opening(text: str) -> list[str]:
    """The prose above Observations. A claim in it would be credited to the note's oldest
    reading, whose provenance line is the first below."""
    lines = text.strip().splitlines()
    prose = paragraphs("\n".join(lines))
    if not prose:
        raise FormatError("the opening prose is not paragraphs alone")
    if any(_read_as_observation(p) or _GROUNDING_RE.search(p) for p in prose):
        raise FormatError(
            "the opening prose holds a claim, a grounding tag or a word that starts with `#`"
        )
    for paragraph in prose:
        check_shown(paragraph)
    return ["", *lines, ""]


def _add_relations(section: list[str], relations: Sequence[Relation]) -> None:
    """Add the lines of `relations` that `section` does not hold."""
    lines = dict.fromkeys(relation.line for relation in relations)
    if new := [line for line in lines if not any(held.startswith(line) for held in section)]:
        _extend(section, new)


def _heading_text(block: list[str]) -> str:
    return headings(block[0])[0].text


def _group(heading: str, lines: Sequence[str]) -> list[str]:
    """A reading group. Basic Memory reads `/` in a heading's name as a path, `[<n>]` at its
    end as an occurrence index, and an opening `[<category>]` or a `#` word as an observation."""
    if not heading or heading != _one_line(heading):
        raise FormatError(f"a group needs a heading of one line: {heading!r}")
    line = f"### {heading}"
    if re.match(r"#+ ", heading) or [found.text for found in headings(line)] != [heading]:
        raise FormatError(f"a heading with a `#` mark of its own at an end: {heading!r}")
    if "/" in heading or re.search(r"\[\d+\]$", heading):
        raise FormatError(f"a heading an anchor could not name: {heading!r}")
    if _read_as_observation(heading):
        raise FormatError(
            "a heading that opens with `[...]` or holds a word that starts with `#`, "
            f"which Basic Memory reads as an observation: {heading!r}"
        )
    check_shown(heading)
    return [line, "", *lines, ""]


def _composed(note: _Note) -> str:
    """The note's text, refused where what was added leaves it in no shape the next append
    could read, as with a heading that repeats another."""
    try:
        _parse(note.text)
    except NoteShapeError as exc:
        raise FormatError(f"what was added breaks the note's structure: {exc}") from exc
    return note.text


def accrete(
    text: str,
    reading: Reading,
    *,
    claims: Sequence[Claim] = (),
    heading: str = "",
    earlier_heading: str = "",
    repeats: Collection[str] | None = None,
    relations: Sequence[Relation] = (),
    opening: str = "",
) -> str:
    """`text` with what `reading` adds to it.

    `heading` names the group a reading new to the note opens, and `earlier_heading` the
    claims that stand under none; each is used only where the note calls for it.
    `repeats` is for a reading new to the note that adds no claim but reached some already
    there: the groups holding those, `earlier_heading` among them, or an empty collection
    where the note has none. `opening` replaces the prose above `## Observations`.
    """
    note = _parse(text)
    blocks = [note.bare, *note.groups]
    own = [block for block in blocks if _holds_claims_of(block, reading)]
    named = any(_names(line, reading) for block in blocks for line in block)
    if claims:
        added = [*_lines(claims), reading.line]
        if own:
            _extend(own[-1], added)
        else:
            note.groups.append(_group(heading, added))
    # Before `repeats` is read, since the claims headed here may be those repeated.
    if note.groups and (unheaded := _trimmed(note.bare[1:])):
        note.groups.insert(0, _group(earlier_heading, unheaded))
        note.bare = [note.bare[0], ""]
    if repeats is not None and not claims and not named:
        repeated = [block for block in note.groups if _heading_text(block) in repeats]
        if note.groups and not repeated:
            raise FormatError(f"no group of the note is among those repeated: {sorted(repeats)}")
        _extend((repeated or [note.bare])[-1], [reading.line])
    _add_relations(note.relations, relations)
    if opening.strip():
        if paragraphs("\n".join(note.opening)) is None:
            raise NoteShapeError("the opening to replace holds more than paragraphs")
        note.opening = _opening(opening)
    return _composed(note)


def new_note(
    title: str,
    *,
    opening: str,
    tags: Sequence[str],
    reading: Reading,
    claims: Sequence[Claim],
    relations: Sequence[Relation] = (),
) -> str:
    """The text of a concept note `reading` is the first to feed.

    It carries no `permalink`, which Basic Memory adds when it indexes the file. Whether
    the vocabulary holds each of `tags` is the caller's to ask.
    """
    check_title(title)
    if not claims:
        raise FormatError(f"a new note needs a claim: {title!r}")
    for tag in tags:
        check_tag(tag)
    fields = yaml.safe_dump(
        {"title": title, "type": "note", "tags": list(dict.fromkeys(tags))},
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    note = _Note(
        front=["---", *fields.splitlines(), "---"],
        opening=_opening(opening),
        bare=[f"## {OBSERVATIONS_TEXT}", ""],
        groups=[],
        relations=[f"## {RELATIONS_TEXT}", ""],
    )
    _extend(note.bare, [*_lines(claims), reading.line])
    _add_relations(note.relations, relations)
    return _composed(note)
