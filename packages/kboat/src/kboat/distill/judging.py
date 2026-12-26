"""What a model is asked in distilling one reading, and the checks on each answer.

One conversation in two steps. The first draws the claims out of what was read, and names
the notes they may belong to. The second is shown those notes and says where each claim
goes. The conversation is what lets the second know all the first read and why it left out
what it did, and the reading is said in it once.

The model has no tool: it can only answer, and code gives it what each step needs. What it
says ahead of a step it was not yet given the notes for is taken for nothing.

Code decides what code can: every claim drawn is accounted for once, a claim called a
repeat names the line it repeats, and every note is composed before any is written. An
answer that fails a check goes back to the model with the reasons, since what is wrong is
most often a detail of its form. One that passes has what it states checked against the
sources by a call outside the conversation (`kboat.distill.doubts`).

The format of a note is the `kboat-notes` skill's, "Concept notes", which these prompts
restate for a model that cannot open it; change that spec first, then them.
"""

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from kboat.concept.note import (
    Claim,
    FormatError,
    HeldClaim,
    NoteShapeError,
    Reading,
    Relation,
    accrete,
    check_shown,
    claims_held,
    new_note,
    opening_of,
    without_dialogue,
)
from kboat.concept.vocabulary import add_tag, read_vocabulary
from kboat.frontmatter import strip_frontmatter
from kboat.judgement import (
    STRING,
    UNTRUSTED,
    NotJudgedError,
    Talk,
    Talks,
    answer_schema,
    one_line,
)
from kboat.knowledge import frontmatter, tags_in

from .base import Base
from .doubts import Check, Statement, dialogues, put_back
from .material import Material
from .review import WRITTEN_BEFORE, noted

#: How many notes one reading may create; the rest wait for a later run.
CREATE_CAP = 5
#: How many existing notes the first step may ask to see.
RELATED_MAX = 20
#: How many times one step is asked for, the times its answer is sent back included.
ATTEMPTS = 3

_CLAIMS = """\
How to write a claim:

- One sentence or two on one line, saying one thing, understandable without the article.
- The knowledge base has one language, the one the titles in `<existing_titles>` are written in. \
Write `name`, `text` and `code` in it, translating where the article, a dialogue or \
`<note_summary>` is in another. Only `gist` and `set_aside` are for the reader's review and \
in the language of `<note_summary>`.
- `category` is one lower-case word for what kind of statement it is, such as `definition`, \
`mechanism`, `insight`, `technique`, `limitation`, `result`, `example` or `rationale`.
- Outside a code span, a page drops what looks like an HTML tag, so write `Vec<T>` in backticks. \
It reads `![` as the start of an image, so write `vec![1]` in backticks too, and add no image.
- Put a formula or named quantity in backticks where plain ASCII says it faithfully, and between \
`$` signs as LaTeX where it needs mathematical typography. A symbol merely mentioned stays bare.
- `code` is empty, or an example or formula of several lines, without a fence; the claim's text \
then says in words what it shows.
"""

_TASK = """You distil what one reader learned from one article into their knowledge base, whose \
notes each hold one concept. You do it in two steps of one conversation. In the first you draw the \
claims. The next message then gives you the notes they may belong to, and in the second you place \
the claims there and write the reader's review of the reading.

Each answer holds one step's part alone: `drawn` for the first, `placed` for the second. One that \
is refused comes back with the reasons, and you give that part again.

"""

_EXTRACT = f"""# First step: draw the claims

You are given the article, the dialogues the reader had about it with a fast model, which may \
draw on knowledge outside the article, NotebookLM's account of it, and the titles of the \
notes that exist.

Draw the claims worth keeping, grouped by the concept each is about.

- A concept is specific and clearly named: an algorithm, a system, a protocol, a technique, a \
method. Where an existing note is about the same concept, give its title exactly as `name`.
- A concept no existing note is about needs enough said of it to fill a note. Where the article and \
the dialogues only touch on it, in a sentence or two, draw no concept for it: put what they say \
under the concept it was mentioned for, where it bears on that one, and name it in `set_aside`.
- Draw what the article teaches, with the mechanism, the reason, the condition or the figure \
that makes it useful, and leave out announcements, asides and what any reader knows. The claims \
of one concept together let someone who never read the article understand its point.
- Put a claim under one concept only, the one it says most about.

{_CLAIMS}
Where a claim comes from:

- `grounding` is `grounded` where the article itself supports the claim, and `dialogue` where \
only a dialogue does. The article's own text is the authority: a dialogue saying that the \
article says so is not enough.
- A `grounded` claim is grounded in every part. Give no cause, contrast, purpose or consequence \
that the article does not itself give, make nothing wider or more certain than it does, and keep \
its qualifiers, such as "most", "can" or "by default". Leave out the part it does not state.
- `dialogue` is `no` where the claim comes from the article; `as_stated` where a dialogue made \
it and it holds; `corrected` where a dialogue made it wrongly and you are sure of the \
correction. A corrected claim keeps the reader's point and changes only what was wrong.
- Check every claim of a dialogue against the article and what you know. One you can neither \
confirm nor surely correct is no claim: put it in `set_aside`.
- `gist` is empty where `dialogue` is `no`. Otherwise it says the claim in a short phrase, and \
for a corrected one what was changed, in the language of `<note_summary>`.

`related` lists the existing titles, copied exactly and at most {RELATED_MAX}, whose notes must be \
seen before anything is written: every one that may be about a concept you drew, under whatever \
name, or may already state one of the claims, and those a concept plainly connects to.

Where `<approved>` is given, the reader wants a note on each concept it names: draw the claims \
of each under exactly that `name`, however little is said of it. Draw every other claim as you \
would without it, whatever an earlier pass over this reading may have written.

`set_aside` names, each in a short phrase in the language of `<note_summary>`, what you left \
out that the reader may want to decide on: a concept too broad or vague for a note, one only \
touched on, and a dialogue's claim you could not settle. Where you draw no claim at all, say \
here why.

"""

_RECONCILE = f"""# Second step: place the claims and write the review

You are given the claims you drew, each now with an id, the existing notes they may belong to, and \
the tag vocabulary. In the notes, each claim already held is marked with an \
id such as `(n12)`.

Account for every claim id exactly once, in `notes`, `repeated` or `left`.

`repeated`: a claim one of the notes states already, in whatever words and whichever note. \
`line` is the id of the claim that states it, and `phrase` says in short what was repeated \
and in which note. A `grounded` claim is no repeat of one marked `#dialogue` in the note, \
unless this same reading placed it; write that claim.

`notes`: each note to write, with the ids of the claims it takes in `claims`.

- `append` adds to an existing note, whose title is copied exactly. Prefer it: a claim about \
a concept that has a note goes there.
- `create` makes a note, only for a specific, clearly named concept that no note given is \
about. Make none for what you named in `set_aside`, and split none off for something a claim only \
mentions: such a claim goes in the note of the concept it was drawn for, or in another it fits \
better. List the notes to create with the most valuable first, since at most {CREATE_CAP} are \
made. Where `<approved>` is given, create exactly the notes it names, each under exactly that \
title, and no other: a claim that belongs in none of them and in no note given goes in `left`.
- `title` of a new note is what the concept is called, with none of the characters \
/ \\ < > : " | ? * # ^ [ ] in it and no `--`, and no `.` or `-` at either end.
- `heading`, for an `append`, says in a few words what this reading taught about the concept, \
not the concept's name again. It is unlike any heading the note has, and holds no `/`. Empty for a `create`.
- `earlier_heading`, for an `append` to a note with claims under no `###` heading, says in the \
same way what those claims taught. Empty otherwise.
- `opening` is the prose above the claims: plain paragraphs saying what the concept is, each \
sentence on a line of its own, with no list, heading or tag. A `create` needs it. For an `append` \
leave it empty, unless this reading's grounded claims change what the concept is or where it stands; then give the whole \
new prose. What you write there carries no mark of where it came from, so take in no claim \
marked `#dialogue` and state nothing that no `#grounded` claim in the note, or one you add, \
states. Only a new note without such a claim is told by what the concept is and no more.
- `tags`, for a `create`, are from the canonical tags of the vocabulary. Only where none fits, use \
a new one and list it in `new_tags` with the family it belongs to and the reason for it. Empty for an `append`.
- `relations` link to other notes, each either given here or created by you: `kind` is \
lower-case words joined by `_`, such as `part_of`, `uses`, `contrasts_with` or `related_to`, and \
`target` is the note's exact title. Give those that hold in substance.
- `added` says in a short phrase what the note gained, or for a `create` what the concept is, \
so that a reader who has seen only its title can decide whether they want the note. `why` says \
in one sentence why the claims go there.
- Where a claim is `repeated` by a note that has claims under no `###` heading and others under \
one, list that note too, with its `earlier_heading`, even where it takes no claim.

`left`: claims about something too vague or broad for a note of its own that belong in no \
existing note. `phrase` names it.

Two languages are in use. `title`, `heading`, `earlier_heading` and `opening` go into the \
knowledge base and are in the language of the claims and notes given, whatever the rest is in. \
The reader's review is in the language of `<note_summary>`: write \
`phrase`, `added`, `summary` and `merge_candidates` in the language of `<note_summary>`, \
keeping the names of notes and established technical terms as they are, and following that \
language's own writing conventions.

`summary` is what the reader will read to fix the reading in memory, one point to an entry:

- the key points of the article, each understandable on its own: say plainly what the article \
says in words that need its context;
- what the reader was after, from the questions they asked and the points they doubted. Where \
the article itself answers one, give it no entry of its own: say that the reader asked in the \
entry that gives the article's point, with `dialogue` false;
- what the dialogues added, with `dialogue` true. It is true for every point the article does \
not itself state.
- Be selective: do not cover the article, give the few points most worth remembering, and join \
those that make one point into one entry, though never what the article states with what only a \
dialogue added.
- Do not repeat `<note_summary>`, which the reader has.
- Where `<approved>` is given, leave `summary` empty: the reader has it from the earlier pass.

`related` names the notes given here that this reading connects to in a way worth noticing, \
each with a `phrase` saying how. `merge_candidates` names pairs of the notes given here that \
seem to be about one concept. Each is short, or empty.

In all of these, do not use `;` or `%%`, and put a name such as `Vec<T>` in backticks.
"""

_BOOK = """
This reading is a book. `<article>` holds no article but the reader's own note on the book: \
passages copied from it, most often as block quotes, among comments of the reader's own. Where \
the above speaks of the article, take the passages alone, and where it speaks of a dialogue, take \
a comment: what only a comment says is no claim of the book's. `<note_summary>` and \
`<notebooklm_account>` are empty. Write what is to be in the language of `<note_summary>` in the \
language of the comments, or of the passages where there are none.
"""

_ORIGINS = ("no", "as_stated", "corrected")


def _list(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


def _one_of(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


_DRAWN = answer_schema(
    concepts=_list(
        answer_schema(
            name=STRING,
            claims=_list(
                answer_schema(
                    category=STRING,
                    text=STRING,
                    code=STRING,
                    grounding=_one_of("grounded", "dialogue"),
                    dialogue=_one_of(*_ORIGINS),
                    gist=STRING,
                )
            ),
        )
    ),
    related=_list(STRING),
    set_aside=_list(STRING),
)
_PLACED = answer_schema(
    notes=_list(
        answer_schema(
            title=STRING,
            action=_one_of("create", "append"),
            why=STRING,
            claims=_list(STRING),
            heading=STRING,
            earlier_heading=STRING,
            opening=STRING,
            tags=_list(STRING),
            relations=_list(answer_schema(kind=STRING, target=STRING)),
            added=STRING,
        )
    ),
    repeated=_list(answer_schema(claim=STRING, line=STRING, phrase=STRING)),
    left=_list(answer_schema(claims=_list(STRING), phrase=STRING)),
    new_tags=_list(answer_schema(tag=STRING, family=STRING, reason=STRING)),
    summary=_list(answer_schema(text=STRING, dialogue={"type": "boolean"})),
    related=_list(answer_schema(title=STRING, phrase=STRING)),
    merge_candidates=_list(STRING),
)
# Neither part is required, since an answer holds only its own step's.
_SCHEMA = answer_schema(drawn=_DRAWN, placed=_PLACED) | {"required": []}


@dataclass(frozen=True)
class Drawn:
    """A claim drawn from the reading."""

    concept: str
    claim: Claim
    # `no`, or how the dialogue that made it had it: `as_stated` or `corrected`.
    dialogue: str
    gist: str


@dataclass(frozen=True)
class Extraction:
    claims: dict[str, Drawn]
    related: list[str]
    set_aside: list[str]


@dataclass(frozen=True)
class NewTag:
    tag: str
    family: str
    reason: str


@dataclass(frozen=True)
class Creation:
    title: str
    text: str
    claims: list[str]
    new_tags: list[NewTag]
    why: str
    about: str


@dataclass(frozen=True)
class Addition:
    """What one existing note gains; no claims where it only gains the provenance line."""

    title: str
    read: str
    compose: Callable[[str], str]
    claims: list[str]
    added: str
    why: str
    # Whether the prose above the claims is rewritten too.
    revised: bool
    # Whether it gains the line saying this reading fed it.
    provenance: bool


@dataclass(frozen=True)
class Deferred:
    """A note past the cap, whose claims are written nowhere."""

    title: str
    about: str


@dataclass(frozen=True)
class Plan:
    """Where every claim goes, each note composed."""

    creations: list[Creation]
    deferred: list[Deferred]
    additions: list[Addition]
    skipped: list[str]
    left: list[str]
    summary: list[tuple[str, bool]]
    related: list[str]
    merges: list[str]
    warnings: list[str] = field(default_factory=list)


class _RefusedError(Exception):
    """An answer to send back, with everything found wrong in it."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _settled[T](
    talk: Talk,
    purpose: str,
    part: str,
    prompt: str,
    read: Callable[[dict[str, Any]], T],
    given_late: Callable[[], str] = lambda: "",
) -> tuple[dict[str, Any], T]:
    """The answer's `part` and what `read` makes of it, sending back one it refuses.

    `given_late` is what `read` found the model lacks, to go with the reasons.
    Raises `NotJudgedError` where no attempt gave an answer it takes.
    """
    refused = ""
    for _ in range(ATTEMPTS):
        got = talk.ask(purpose, prompt)
        if isinstance(got, str):
            raise NotJudgedError(got)
        if beside := [other for other in got if other != part and any(got[other].values())]:
            talk.refused(
                [f"`{other}` given in the step that asks for `{part}`" for other in beside]
            )
        try:
            if part not in got:
                raise _RefusedError([f"this step's part, `{part}`, is missing"])
            return got[part], read(got[part])
        except _RefusedError as exc:
            refused = str(exc)
            talk.refused(exc.problems)
            problems = "\n".join(f"- {p}" for p in exc.problems)
            prompt = (
                f"{given_late()}<problems>\n{problems}\n</problems>\n"
                f"Your answer was refused for these problems. Give `{part}` again in full, "
                "with them corrected and the rest as it was."
            )
    raise NotJudgedError(f"no answer passed the checks: {refused}")


def _checked[T](
    talk: Talk,
    check: Check,
    purpose: str,
    part: str,
    prompt: str,
    read: Callable[[dict[str, Any]], T],
    stated: Callable[[dict[str, Any], T], list[Statement]],
    given_late: Callable[[], str] = lambda: "",
    rewritten: Callable[[T], dict[str, str]] = lambda _: {},
) -> T:
    """What `read` makes of the answer's `part`, once its writer has weighed what the check
    doubts of all that is `stated` in it.

    `rewritten` gives the existing notes whose opening is rewritten, by title.
    """
    got, result = _settled(talk, purpose, part, prompt, read, given_late)
    if doubts := check.doubted(part, stated(got, result), rewritten(result)):
        got, result = _settled(talk, purpose, part, put_back(doubts, part), read, given_late)
        check.weighed(doubts, stated(got, result))
    return result


class _Problems:
    """Collects what is wrong with an answer, so that it goes back once with all of it."""

    def __init__(self) -> None:
        self.found: list[str] = []

    def add(self, problem: str) -> None:
        self.found.append(problem)

    def phrase(self, value: str, where: str) -> str:
        """A phrase for the review, which its page must show whole and on one line."""
        text = one_line(value)
        if ";" in text or "%%" in text:
            self.add(f"{where}: `;` or `%%` in {text!r}")
        try:
            check_shown(text)
        except FormatError as exc:
            self.add(f"{where}: {exc}")
        return text

    def told(self, value: str, where: str) -> str:
        """A phrase the review cannot go without, being all it says of a claim or a note."""
        text = self.phrase(value, where)
        if not text:
            self.add(f"{where}: a phrase is missing")
        return text

    def phrases(self, values: list[str], where: str) -> list[str]:
        return [text for value in values if (text := self.phrase(value, where))]

    def settle(self) -> None:
        if self.found:
            raise _RefusedError(self.found)


def _material(material: Material) -> str:
    return (
        f"<title>{material.reading.title}</title>\n"
        f"<article>\n{material.text}\n</article>\n{dialogues(material)}"
        f"<notebooklm_account>\n{material.account}\n</notebooklm_account>\n"
        f"<note_summary>\n{material.note_summary}\n</note_summary>\n"
    )


def _asked_for(approved: Sequence[str] | None) -> str:
    if approved is None:
        return ""
    return "<approved>\n{}\n</approved>\n".format("\n".join(approved))


def _without(titles: Iterable[str], others: Iterable[str]) -> list[str]:
    """Those of `titles` not among `others`, told apart as the base tells titles apart."""
    there = {title.casefold() for title in others}
    return [title for title in titles if title.casefold() not in there]


def judge(
    talks: Talks,
    material: Material,
    base: Base,
    today: str,
    approved: Sequence[str] | None = None,
    guides: str = "",
) -> tuple[Extraction, Plan]:
    """The claims worth keeping of one reading and where each goes, every note composed and
    none written.

    `approved` are the concepts to have a note, where the reader has settled that. A note of
    each is then made and no other, whatever the cap, and what an earlier pass over this
    reading wrote or told is not told again. `guides` are what the reader's own guides to
    writing add to the instructions.
    Raises `NotJudgedError` without a usable answer.
    """
    system_prompt = _TASK + _EXTRACT + _RECONCILE + UNTRUSTED + (_BOOK if material.book else "")
    system_prompt += guides
    talk = talks.open(system_prompt=system_prompt, schema=_SCHEMA)
    check = Check(talks, material)
    extraction = _extract(talk, check, material, base, approved)
    check.corrections = [
        d.claim.text
        for d in extraction.claims.values()
        if d.dialogue == "corrected" and not d.claim.grounded
    ]
    plan = _reconcile(talk, check, material.reading, base, extraction, today, approved)
    return extraction, replace(plan, warnings=[*check.warnings, *plan.warnings])


def _claims_stated(got: dict[str, Any], _: Extraction) -> list[Statement]:
    return [
        Statement(
            "claim",
            concept["name"],
            "article" if claim["grounding"] == "grounded" else "dialogue",
            "\n".join(filter(None, (claim["text"], claim["code"]))),
            put_right=claim["grounding"] == "dialogue" and claim["dialogue"] == "corrected",
        )
        for concept in got["concepts"]
        for claim in concept["claims"]
    ]


def _extract(
    talk: Talk, check: Check, material: Material, base: Base, approved: Sequence[str] | None
) -> Extraction:
    titles = "\n".join(sorted(base.notes))
    prompt = f"<existing_titles>\n{titles}\n</existing_titles>\n{_asked_for(approved)}"
    prompt += f"{_material(material)}Now the first step: give `drawn` alone."

    def read(got: dict[str, Any]) -> Extraction:
        problems = _Problems()
        claims: dict[str, Drawn] = {}
        for concept in got["concepts"]:
            for entry in concept["claims"]:
                try:
                    claim = Claim(
                        entry["category"].strip(),
                        entry["text"],
                        entry["grounding"] == "grounded",
                        entry["code"],
                    )
                except FormatError as exc:
                    problems.add(f"a claim of {concept['name']!r}: {exc}")
                    continue
                gist = problems.phrase(entry["gist"], "gist")
                if entry["dialogue"] != "no" and not gist:
                    problems.add(f"no gist of a claim from a dialogue: {claim.text!r}")
                if entry["dialogue"] == "no" and not claim.grounded:
                    problems.add(f"neither the article's nor a dialogue's: {claim.text!r}")
                claims[f"c{len(claims) + 1}"] = Drawn(
                    one_line(concept["name"]), claim, entry["dialogue"], gist
                )
        if undrawn := _without(approved or (), (d.concept for d in claims.values())):
            problems.add(f"no claim of a concept in `<approved>`: {undrawn}")
        if unknown := [t for t in got["related"] if t not in base.notes]:
            problems.add(f"`related` names no existing title: {unknown}")
        if len(got["related"]) > RELATED_MAX:
            problems.add(f"`related` names more than {RELATED_MAX} titles")
        set_aside = problems.phrases(got["set_aside"], "set_aside")
        if not claims and not set_aside:
            # Taken as it is, it would discard the notebook with nothing kept and no word of it.
            problems.add("no claim drawn, and `set_aside` does not say why")
        problems.settle()
        return Extraction(claims, list(dict.fromkeys(got["related"])), set_aside)

    return _checked(talk, check, "extract", "drawn", prompt, read, _claims_stated)


class _Shown:
    """The existing notes the second step is given, each held claim under an id."""

    def __init__(self, base: Base, reading: Reading, titles: list[str]) -> None:
        self._base = base
        self._reading = reading
        self.held: dict[str, tuple[str, HeldClaim]] = {}
        self.texts: dict[str, str] = {}
        self._unsaid: list[str] = []
        for title in titles:
            self.add(title)

    def add(self, title: str) -> None:
        if title in self.texts:
            return
        text = self._base.notes[title]
        try:
            found = claims_held(text, self._reading)
        except NoteShapeError as exc:
            raise NotJudgedError(f"the note {title!r} is in no shape to read: {exc}") from exc
        lines = text.split("\n")
        for claim in found:
            mark = f"n{len(self.held) + 1}"
            self.held[mark] = (title, claim)
            lines[claim.line] = f"- ({mark}) {lines[claim.line].removeprefix('- ')}"
        self.texts[title] = strip_frontmatter("\n".join(lines))
        self._unsaid.append(title)

    def unsaid(self) -> str:
        """The notes added since this was last asked."""
        said = "".join(
            f'<note title="{title}">\n{self.texts[title].strip()}\n</note>\n'
            for title in self._unsaid
        )
        self._unsaid.clear()
        return said


def _to_show(base: Base, reading: Reading, extraction: Extraction) -> list[str]:
    """The notes asked for, those named as a drawn concept is, and those this reading fed
    before, which say what an earlier run cut short already wrote."""
    named = [base.held_as(d.concept) for d in extraction.claims.values()]
    fed = [title for title, text in base.notes.items() if reading.locator in text]
    return list(dict.fromkeys([*fed, *(t for t in named if t), *extraction.related]))


def _prose_stated(got: dict[str, Any], plan: Plan, claims: dict[str, Drawn]) -> list[Statement]:
    """The openings that `plan` writes, each resting on what the `claims` its note takes rest
    on, and the summary."""
    written = {c.title for c in plan.creations} | {a.title for a in plan.additions if a.revised}

    def rests_on(note: dict[str, Any]) -> str:
        return "article" if any(claims[c].claim.grounded for c in note["claims"]) else "dialogue"

    openings = [
        Statement("opening", note["title"], rests_on(note), opening)
        for note in got["notes"]
        if note["title"] in written and (opening := note["opening"].strip())
    ]
    return openings + [
        Statement("summary", "", "dialogue" if point["dialogue"] else "article", point["text"])
        for point in got["summary"]
    ]


def _reconcile(
    talk: Talk,
    check: Check,
    reading: Reading,
    base: Base,
    extraction: Extraction,
    today: str,
    approved: Sequence[str] | None,
) -> Plan:
    shown = _Shown(base, reading, _to_show(base, reading, extraction))
    claims = "\n".join(
        json.dumps(
            {
                "id": key,
                "concept": d.concept,
                "claim": d.claim.line.removeprefix("- "),
                "code": d.claim.code,
            },
            ensure_ascii=False,
        )
        for key, d in extraction.claims.items()
    )

    prompt = (
        f"<claims>\n{claims}\n</claims>\n<notes>\n{shown.unsaid()}</notes>\n"
        f"<tag_vocabulary>\n{strip_frontmatter(base.vocabulary)}\n</tag_vocabulary>\n"
        "Now the second step: give `placed` alone."
    )

    def read(got: dict[str, Any]) -> Plan:
        answer = _Reconciled(got, reading, base, extraction, shown, today, approved)
        plan = answer.plan()
        if answer.dropped:
            talk.refused(answer.dropped)
        return plan

    def stated(got: dict[str, Any], plan: Plan) -> list[Statement]:
        return _prose_stated(got, plan, extraction.claims)

    def rewritten(plan: Plan) -> dict[str, str]:
        # An opening may take in no `#dialogue` claim, so those are not there to support it.
        return {a.title: without_dialogue(a.read) for a in plan.additions if a.revised}

    return _checked(
        talk,
        check,
        "reconcile",
        "placed",
        prompt,
        read,
        stated,
        given_late=shown.unsaid,
        rewritten=rewritten,
    )


class _Reconciled:
    """One answer of the second step, checked and turned into a plan."""

    def __init__(
        self,
        got: dict[str, Any],
        reading: Reading,
        base: Base,
        extraction: Extraction,
        shown: _Shown,
        today: str,
        approved: Sequence[str] | None,
    ) -> None:
        self.got = got
        self.approved = approved
        self.reading = reading
        self.base = base
        self.claims = extraction.claims
        self.shown = shown
        self.today = date.fromisoformat(today)
        self.problems = _Problems()
        self.warnings: list[str] = []
        # What was left out of an answer otherwise taken, for breaking its instructions.
        self.dropped: list[str] = []

    def plan(self) -> Plan:
        notes = self.got["notes"]
        self._account_for_claims()
        repeats = self._repeats()
        new_tags = self._new_tags()
        # As the base tells titles apart, since one file would hold both.
        titles = [note["title"].casefold() for note in notes]
        if twice := sorted({n["title"] for n in notes if titles.count(n["title"].casefold()) > 1}):
            self.problems.add(f"a note listed twice: {twice}")
        made = [note for note in notes if note["action"] == "create"]
        past_cap = made[CREATE_CAP:] if self.approved is None else []
        if self.approved is not None:
            named = [note["title"] for note in made]
            if unmade := _without(self.approved, named):
                self.problems.add(f"not created, though in `<approved>`: {unmade}")
            if unasked := _without(named, self.approved):
                self.problems.add(f"created, though not in `<approved>`: {unasked}")
        deferred = [note["title"] for note in past_cap]
        kept = {note["title"] for note in made} - set(deferred)
        creations = [self._creation(note, kept, deferred, new_tags) for note in made]
        additions = [
            self._addition(note, repeats.pop(note["title"], None), kept, deferred)
            for note in notes
            if note["action"] == "append"
        ]
        # What is left repeats claims in a note the answer writes nothing to.
        additions += [self._provenance(title, groups) for title, groups in repeats.items()]
        phrase, phrases = self.problems.phrase, self.problems.phrases
        summary = [(phrase(s["text"], "summary"), s["dialogue"]) for s in self.got["summary"]]
        if self.approved is None and not any(text for text, _ in summary):
            self.problems.add("`summary` says nothing")
        if self.approved is not None and any(text for text, _ in summary):
            # The review of a replay leaves it out (`Section.continues`).
            self.dropped.append("`summary` given, though the reader has it from the earlier pass")
        plan = Plan(
            creations=[c for c in creations if c is not None and c.title in kept],
            deferred=[
                Deferred(n["title"], self.problems.told(n["added"], "added")) for n in past_cap
            ],
            # A replay repeats what it placed before, which leaves the note as it is.
            additions=[a for a in additions if a is not None and a.compose(a.read) != a.read],
            skipped=self._skipped(),
            left=[self.problems.told(entry["phrase"], "left") for entry in self.got["left"]],
            summary=[(text, said) for text, said in summary if text],
            related=self._related(),
            merges=phrases(self.got["merge_candidates"], "merge_candidates"),
            warnings=self.warnings,
        )
        self.problems.settle()
        # Only now is each note appended to known to be there.
        self.dropped += self._unwritten_tags()
        return plan

    def _account_for_claims(self) -> None:
        placed = [
            *(c for note in self.got["notes"] for c in note["claims"]),
            *(r["claim"] for r in self.got["repeated"]),
            *(c for entry in self.got["left"] for c in entry["claims"]),
        ]
        if unknown := sorted(set(placed) - set(self.claims)):
            self.problems.add(f"no such claim: {unknown}")
        if missing := [c for c in self.claims if c not in placed]:
            self.problems.add(f"claims not accounted for: {missing}")
        if twice := [c for c in self.claims if placed.count(c) > 1]:
            self.problems.add(f"claims accounted for more than once: {twice}")

    def _repeats(self) -> dict[str, set[str]]:
        """The groups of each note that hold a claim this reading repeated."""
        repeats: dict[str, set[str]] = {}
        for entry in self.got["repeated"]:
            held = self.shown.held.get(entry["line"].strip("()"))
            if held is None:
                self.problems.add(f"no claim in the notes has the id {entry['line']!r}")
                continue
            title, claim = held
            drawn = self.claims.get(entry["claim"])
            if drawn and drawn.claim.grounded and claim.dialogue and not claim.own:
                self.problems.add(
                    f"{entry['claim']} is grounded and {entry['line']} only a dialogue's, "
                    "so it is no repeat: write it"
                )
            repeats.setdefault(title, set()).add(claim.group)
        return repeats

    def _skipped(self) -> list[str]:
        told: list[str] = []
        for entry in self.got["repeated"]:
            phrase = self.problems.told(entry["phrase"], "repeated")
            _, claim = self.shown.held.get(entry["line"].strip("()"), (None, None))
            if claim is None or not claim.own:
                told.append(phrase)
            elif self.approved is None:
                # Taking back such a skip would write a second copy of this reading's claim.
                told.append(f"{phrase} — {WRITTEN_BEFORE}")
        return told

    def _new_tags(self) -> dict[str, NewTag]:
        found: dict[str, NewTag] = {}
        text = self.base.vocabulary
        for entry in self.got["new_tags"]:
            new = NewTag(entry["tag"], entry["family"], entry["reason"])
            try:
                text = add_tag(text, new.tag, new.family, new.reason, self.today)
            except FormatError as exc:
                self.problems.add(f"new_tags: {exc}")
            found[new.tag] = new
        return found

    def _unwritten_tags(self) -> list[str]:
        """What the answer says of tags that no note to create carries, which nothing writes."""
        told: list[str] = []
        carried: set[str] = set()
        for note in self.got["notes"]:
            if note["action"] == "create":
                carried.update(note["tags"])
                continue
            held = tags_in((frontmatter(self.base.notes[note["title"]]) or {}).get("tags"))
            # A tag the note has already loses nothing by being left out.
            if lost := [t for t in note["tags"] if t not in held]:
                told.append(f"{note['title']!r}: `tags` given, though the note exists: {lost}")
        if unused := [n["tag"] for n in self.got["new_tags"] if n["tag"] not in carried]:
            told.append(f"`new_tags` that no note created carries: {unused}")
        return told

    def _claims(self, note: dict[str, Any]) -> list[Claim]:
        return [self.claims[c].claim for c in note["claims"] if c in self.claims]

    def _relations(
        self, note: dict[str, Any], made: set[str], deferred: list[str]
    ) -> list[Relation]:
        found: list[Relation] = []
        for entry in note["relations"]:
            target = entry["target"]
            if target in deferred:
                self.warnings.append(
                    f"{note['title']!r} was not linked to {target!r}, which was not made"
                )
                continue
            if target == note["title"] or not (target in self.base.notes or target in made):
                self.problems.add(f"{note['title']!r}: no other note to link to: {target!r}")
                continue
            try:
                found.append(Relation(entry["kind"], target))
            except FormatError as exc:
                self.problems.add(f"{note['title']!r}: {exc}")
        return found

    def _creation(
        self,
        note: dict[str, Any],
        made: set[str],
        deferred: list[str],
        new_tags: dict[str, NewTag],
    ) -> Creation | None:
        title, tags = note["title"], note["tags"]
        if (held := self.base.held_as(title)) is not None:
            self.shown.add(held)
            self.problems.add(f"a note {held!r} exists: append to it, now that it is given")
            return None
        canonical = {
            tag for tags in read_vocabulary(self.base.vocabulary).families.values() for tag in tags
        }
        if not tags:
            self.problems.add(f"{title!r}: a new note needs a tag")
        if unknown := [t for t in tags if t not in canonical and t not in new_tags]:
            self.problems.add(f"{title!r}: tags neither canonical nor in new_tags: {unknown}")
        try:
            text = new_note(
                title,
                opening=note["opening"],
                tags=tags,
                reading=self.reading,
                claims=self._claims(note),
                relations=self._relations(note, made, deferred),
            )
        except FormatError as exc:
            self.problems.add(f"{title!r}: {exc}")
            return None
        used = [new for tag, new in new_tags.items() if tag in tags]
        # The review names it so where the write fails; one put off is checked as it is listed.
        about = "" if title in deferred else self.problems.phrase(note["added"], "added")
        return Creation(title, text, note["claims"], used, one_line(note["why"]), about)

    def _addition(
        self,
        note: dict[str, Any],
        groups: set[str] | None,
        made: set[str],
        deferred: list[str],
    ) -> Addition | None:
        title = note["title"]
        if title not in self.shown.texts:
            self.problems.add(f"not one of the notes given: {title!r}")
            return None
        claims = self._claims(note)
        if not claims and groups is None:
            self.problems.add(f"{title!r}: nothing to add")
            return None
        earlier = note["earlier_heading"]
        relations = self._relations(note, made, deferred)

        def composing(opening: str) -> Callable[[str], str]:
            return lambda text: accrete(
                text,
                self.reading,
                claims=claims,
                heading=note["heading"],
                earlier_heading=earlier,
                repeats=None if groups is None else {g or earlier for g in groups},
                relations=relations,
                opening=opening,
            )

        read = self.base.notes[title]
        opening = note["opening"].strip()
        if opening and not any(c.grounded for c in claims):
            self.warnings.append(
                f"the opening of {title!r} was not revised: the article grounds no claim added"
            )
            # The note's own opening given back loses nothing by being left out.
            if opening != opening_of(read):
                self.dropped.append(
                    f"{title!r}: `opening` given, though the article grounds no claim added"
                )
            opening = ""
        compose = composing(opening)
        try:
            try:
                compose(read)
            except NoteShapeError as exc:
                # The one thing in the note's own shape that bars an append to a note
                # `claims_held` could read is an opening that is not prose alone.
                compose = composing("")
                compose(read)
                self.warnings.append(f"the opening of {title!r} was not revised: {exc}")
            grown = compose(read)
            revised = grown != composing("")(read)
            provenance = grown.count(self.reading.line) > read.count(self.reading.line)
        except FormatError as exc:
            self.problems.add(f"{title!r}: {exc}")
            return None
        added = self.problems.told(note["added"], "added") if claims else ""
        why = one_line(note["why"])
        return Addition(title, read, compose, note["claims"], added, why, revised, provenance)

    def _provenance(self, title: str, groups: set[str]) -> Addition | None:
        """The line that says this reading repeated what the note holds."""
        note = {"title": title, "claims": [], "heading": "", "earlier_heading": "", "opening": ""}
        why = "it states already what the reading brought"
        got = self._addition(note | {"relations": [], "added": "", "why": why}, groups, set(), [])
        if got is None:
            self.problems.add(f"list {title!r} in `notes` with its `earlier_heading`")
        return got

    def _related(self) -> list[str]:
        found: list[str] = []
        for entry in self.got["related"]:
            if entry["title"] not in self.shown.texts:
                self.problems.add(f"`related`: not one of the notes given: {entry['title']!r}")
            found.append(noted(entry["title"], self.problems.told(entry["phrase"], "related")))
        return found
