"""Read the knowledge base's tag vocabulary note, and add a tag to it.

The note is `meta/Tag vocabulary.md` under the knowledge root. Its canonical tags are
comma-separated bullets under one `###` heading per family, its folded tags the first
column of the tables, and its observations a log of what was added, newest first.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

from kboat.concept import OBSERVATIONS_TEXT, headings
from kboat.concept.note import FormatError, NoteShapeError
from kboat.frontmatter import strip_frontmatter

CANONICAL_TEXT = "Canonical tags"
FOLDED_TEXT = "Folded tags (avoid -> use)"

_TAG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_TAG_RE = re.compile(_TAG)
_TAGS_LINE_RE = re.compile(rf"- {_TAG}(?:, {_TAG})*")
_FOLDED_RE = re.compile(rf"\| ({_TAG}) \|")


@dataclass(frozen=True)
class Vocabulary:
    families: dict[str, list[str]]
    folded: set[str]


@dataclass(frozen=True)
class _Section:
    level: int
    text: str
    start: int  # the heading's line in the whole note
    end: int  # the next heading's, or the note's last


def _sections(text: str) -> list[_Section]:
    body = strip_frontmatter(text)
    offset = text[: len(text) - len(body)].count("\n")
    found = headings(body)
    ends = [*(h.line + offset for h in found[1:]), len(text.split("\n"))]
    sections = [
        _Section(h.level, h.text, h.line + offset, end) for h, end in zip(found, ends, strict=False)
    ]
    top = [section.text for section in sections if section.level <= 2]
    for name in (CANONICAL_TEXT, FOLDED_TEXT, OBSERVATIONS_TEXT):
        if top.count(name) != 1:
            raise NoteShapeError(f"the tag vocabulary does not have one `## {name}`")
    return sections


def _under(sections: list[_Section], name: str) -> Iterator[_Section]:
    """The `##` section `name`, then what is nested in it."""
    inside = False
    for section in sections:
        if section.level <= 2:
            inside = section.text == name
        if inside:
            yield section


def _tags_line(lines: list[str], family: _Section) -> int:
    """Where a family's one line of tags is."""
    found = [n for n in range(family.start, family.end) if _TAGS_LINE_RE.fullmatch(lines[n])]
    if len(found) != 1:
        raise NoteShapeError(f"the tag family {family.text!r} does not have one line of tags")
    return found[0]


def _families(sections: list[_Section]) -> list[_Section]:
    return [section for section in _under(sections, CANONICAL_TEXT) if section.level > 2]


def read_vocabulary(text: str) -> Vocabulary:
    """The tags in the vocabulary note `text`; `NoteShapeError` where it is not one."""
    sections = _sections(text)
    lines = text.split("\n")
    return Vocabulary(
        families={
            family.text: lines[_tags_line(lines, family)].removeprefix("- ").split(", ")
            for family in _families(sections)
        },
        folded={
            match[1]
            for section in _under(sections, FOLDED_TEXT)
            for line in lines[section.start : section.end]
            if (match := _FOLDED_RE.match(line))
        },
    )


def add_tag(text: str, tag: str, family: str, reason: str, on: date) -> str:
    """The vocabulary note with `tag` in `family`, opened where there is none, and a line
    saying `reason`."""
    vocabulary = read_vocabulary(text)
    if not _TAG_RE.fullmatch(tag):
        raise FormatError(f"a tag is lower-case words joined by `-`: {tag!r}")
    if tag in vocabulary.folded or any(tag in tags for tags in vocabulary.families.values()):
        raise FormatError(f"the vocabulary already names {tag!r}")
    if not reason.strip():
        raise FormatError(f"no reason given for {tag!r}")
    if not family or family != " ".join(family.split()):
        raise FormatError(f"a family's name is one line: {family!r}")

    sections = _sections(text)
    lines = text.split("\n")
    # From the bottom up, so that no insertion moves a line still to be found.
    observations = next(_under(sections, OBSERVATIONS_TEXT)).start
    known = {section.text: section for section in _families(sections)}
    placed = f"to the {family} family" if family in known else f"as a new {family} family"
    entry = f"- [reference] Added `{tag}` ({on}) {placed} — {' '.join(reason.split())} #meta"
    lines.insert(observations + 2, entry)
    if family in known:
        lines[_tags_line(lines, known[family])] += f", {tag}"
    elif any(section.text == family for section in sections):
        raise FormatError(f"another heading of the vocabulary is already {family!r}")
    else:
        end = [*_under(sections, CANONICAL_TEXT)][-1].end
        lines[end:end] = [f"### {family}", "", f"- {tag}", ""]
    grown = "\n".join(lines)
    if read_vocabulary(grown).families.get(family, [])[-1:] != [tag]:
        raise FormatError(f"adding {tag!r} breaks the vocabulary's structure")
    return grown
