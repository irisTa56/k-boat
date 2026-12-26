"""Has what was written from a reading checked against its sources by a call that did not write it.

The writer has its own words before it when it reads them again, and passes over what it put
into them. The check is given the sources, the statements, and what the writer knowingly put right
of a dialogue: not the conversation they came out of, nor the reasons, nor how the reader
wants things written.

Its doubts go back to the writer, which corrects what it finds right in them and keeps the
rest, so a doubt that is wrong costs no claim. What comes back is not checked again. A
check that could not be made holds nothing back: what was written stands, with a warning.

What a claim or an opening may rest on is the `kboat-distill` skill's accretion policy's to
say; the instructions here restate it, as those in `kboat.distill.judging` do.
"""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from kboat.judgement import STRING, UNTRUSTED, Talks, answer_schema

from .material import Material

_CHECK = (
    """You check what was written from an article against the article itself, for a knowledge \
base whose reader will trust it. You did not write it.

Each statement in `<statements>` was written from these sources. `from` says what it rests on: \
`article`, `dialogue`, or, for an `opening`, the article together with the existing note of that \
title where one is given.
A statement is unsupported where any part of it is not stated by what it rests on and does not \
plainly follow from it: a wrong figure, name or date; a cause, purpose, contrast or consequence \
that is not given; something made wider, narrower or more certain than it is; two things confused. \
Rewording, translating, summing up and leaving things out are no fault, and neither is a plain \
word of what a well-known thing is.
That the reader asked, checked or doubted something is known from the dialogues whatever `from` \
says: hold that much to them, and the rest of the statement to what it rests on.

Go through every statement and give, in `doubts`, each one that is unsupported: its `id`, the \
`words` of it at fault, and `why`, quoting what the source says instead or saying that it says \
nothing of it. An empty list is a good answer.
"""
    + UNTRUSTED
)

# What each step's part holds that is checked, as a warning names it.
_CHECKED = {"drawn": "the claims were", "placed": "the openings and the summary were"}
_SCHEMA = answer_schema(
    doubts={"type": "array", "items": answer_schema(id=STRING, words=STRING, why=STRING)}
)


_BOOK = """
This reading is a book. `<article>` holds no article but the reader's own note on the book: \
passages copied from it, most often as block quotes, among comments of the reader's own. What is \
from `article` rests on the passages alone, and what is from `dialogue` on a comment.
"""

_CORRECTED = """
Where a dialogue was wrong the writer put it right, on purpose and from what is known beside the \
sources. What `<corrections>` says stands in place of what the dialogue says there: hold a \
statement from `dialogue` to it. The article says none of it, so it supports no statement from \
`article`.
"""


@dataclass(frozen=True)
class Statement:
    """One thing written, as the check is shown it."""

    # `claim`, `opening` or `summary`.
    kind: str
    # The concept or the note it is of.
    about: str
    # `article`, or `dialogue` where that alone says it.
    rests_on: str
    text: str
    # Whether it puts a dialogue right with no word of it in the article. It departs from all
    # it could be held against, and on purpose, so it is not checked.
    put_right: bool = False


def dialogues(material: Material) -> str:
    """What the reader and a model said of the reading, as a prompt holds it."""
    saved = "".join(f"<dialogue>\n{d}\n</dialogue>\n" for d in material.dialogues)
    chat = "".join(f"<dialogue>\nReader: {q}\nModel: {a}\n</dialogue>\n" for q, a in material.chat)
    return saved + chat


def _lines(entries: Iterable[dict[str, Any]]) -> str:
    return "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries)


class Check:
    """The checks made of one reading, each on record among the calls of `talks`."""

    def __init__(self, talks: Talks, material: Material) -> None:
        self._talks = talks
        self._told = _CHECK + (_BOOK if material.book else "")
        self._sources = f"<article>\n{material.text}\n</article>\n{dialogues(material)}"
        # The claims that put a dialogue right, once they are settled.
        self.corrections: list[str] = []
        # What went unchecked, and why.
        self.warnings: list[str] = []

    def doubted(
        self, part: str, statements: list[Statement], notes: dict[str, str]
    ) -> list[dict[str, Any]]:
        """Each doubt of what the answer's `part` states; none where no check was made.

        `notes` are the existing notes, by title, whose opening is among the statements. A
        doubt is also on record with its call, where `weighed` adds what came of it.
        """
        checked = [s for s in statements if not s.put_right]
        if not checked:
            return []
        held = "".join(
            f'<existing_note title="{title}">\n{text}\n</existing_note>\n'
            for title, text in notes.items()
        )
        if self.corrections:
            told = "\n".join(self.corrections)
            held += f"{_CORRECTED}<corrections>\n{told}\n</corrections>\n"
        shown = {f"s{n}": s for n, s in enumerate(checked)}
        told = _lines(
            {"id": key, "kind": s.kind, "about": s.about, "from": s.rests_on, "text": s.text}
            for key, s in shown.items()
        )
        got = self._talks.ask(
            f"check_{part}",
            system_prompt=self._told,
            prompt=f"{self._sources}{held}<statements>\n{told}\n</statements>",
            schema=_SCHEMA,
        )
        if isinstance(got, str):
            self.warnings.append(f"{_CHECKED[part]} not checked against the sources: {got}")
            return []
        doubts: list[dict[str, Any]] = []
        astray: list[str] = []
        for doubt in got["doubts"]:
            if (of := shown.get(doubt["id"])) is None:
                self.warnings.append(f"a doubt names no statement: {doubt['id']}: {doubt['why']}")
                # Without `why`, which quotes the source.
                astray.append(f"a doubt names no statement: {doubt['id']!r}")
                continue
            doubts.append(
                {
                    "statement": of.text,
                    "from": of.rests_on,
                    "words": doubt["words"],
                    "why": doubt["why"],
                    "kept": None,
                }
            )
        self._talks.records[-1]["doubts"] = doubts
        if astray:
            self._talks.refused(astray)
        return doubts

    @staticmethod
    def weighed(doubts: list[dict[str, Any]], now: list[Statement]) -> None:
        """Put on record which statements stand, as they were, in what is stated `now`."""
        standing = {(s.text, s.rests_on) for s in now}
        for doubt in doubts:
            doubt["kept"] = (doubt["statement"], doubt["from"]) in standing


def put_back(doubts: list[dict[str, Any]], part: str) -> str:
    """What is said to the writer of `doubts` about its answer's `part`."""
    told = _lines({"yours": d["statement"], "words": d["words"], "why": d["why"]} for d in doubts)
    return (
        f"<doubts>\n{told}\n</doubts>\n"
        "Another reader, who saw the article, the dialogues and these words of yours, and nothing "
        "else of this work, doubts that the sources support them. Weigh each doubt against the "
        "sources. Where it is right, correct or leave out the part it names; where it is wrong, "
        f"keep your words. Change nothing else, and give `{part}` again in full."
    )
