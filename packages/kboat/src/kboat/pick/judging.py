"""What a model is asked in a daily pick, and the checks on each answer.

Three judgments: one call infers the reader's interests and shortlists the candidates
from their `summary`/`topics`, one call per shortlisted candidate reads its body, and one
call makes the final choice from what those reads found. Each is one prompt holding
everything it judges and no tool (`kboat.judgement`).

The tiers, the tie-breakers and the cap are `kboat-notes`' "Daily pick", which these
prompts restate for a model that cannot open it; change that spec first, then them.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Any

from kboat.judgement import (
    MAX_TEXT,
    STRING,
    UNTRUSTED,
    Calls,
    NotJudgedError,
    answer_schema,
    one_line,
    squeezed,
)

SHORTLIST_MAX = 5
PICK_MAX = 2

TIERS = ("act_early", "interest", "field", "none")
RELEVANCE = ("delivers", "partial", "oversold")

_SHORTLIST = (
    f"""You choose what a reader should read next from their reading inbox.

You are given the reader's open questions, ranked (rank 1 is the strongest interest), the \
notes they modified recently, newest first, and the candidates in their inbox, each with \
the summary and topics written when it was saved.

First infer what the reader wants to read or learn about now. An open question is the \
strongest signal and its rank orders it; the notes add the topics, problems and themes \
they are engaging with. Set aside whatever in the notes shows no interest (errands, \
shopping lists, schedules, done tasks, unrelated journaling), whether it fills a note or \
sits beside an interest in one. Each entry of `interests` names the interest and the \
signal it came from: `question <rank>` or `note <name>`.

Then put every candidate in one tier, judging from its summary and topics alone:

- `act_early`: its value is perishable or front-loaded, so reading it sooner brings the \
benefit sooner, whatever the interests: a security advisory or vulnerability, a release or \
new feature of a tool or product, a best practice or tooling write-up worth adopting now. \
A candidate carrying `<act_early_read>no</act_early_read>` was read before and found not perishable, so it \
is never `act_early`.
- `interest`: it directly matches a current interest: it answers an open question, or \
matches a clear topic in the recent notes.
- `field`: not a direct match, but it would teach something in the field of the open \
questions or the notes.
- `none`: none of these.

`matched` names the question, the note, or the act-early reason; `reason` says in one \
sentence why the candidate is in its tier.

Then list the `shortlist`: up to {SHORTLIST_MAX} slugs, best first. `act_early` first, \
newest added first; then `interest`, a question match above a notes-only match and a \
smaller rank above a larger one, then the newest note first; then `field` to fill it, \
question fields first. Leave out every `none`. Where nothing is in a tier but `none`, the \
shortlist is empty. Where there are no questions and no notes, only `act_early` can be \
shortlisted.
"""
    + UNTRUSTED
)

_READ = (
    """You read the body of one article from a reading inbox, for a reader whose current \
interests are given.

- Search the text for the article's body; do not judge it from its head. The text was \
extracted from a web page, so chrome (navigation, cookie notices, related-post lists) can \
come before the body, inside it and after it.
- `body_found` is false where the text holds no body, such as a sign-in wall. Then the \
other answers are empty or false.
- `first_sentence` and `last_sentence` are the body's first and last sentences, each \
copied exactly from the text.
- `act_early` is whether the body's value is perishable or front-loaded: a security \
advisory or vulnerability, a release or new feature of a tool or product, a best practice \
or tooling write-up worth adopting now.
- `relevance` re-judges the article against the interests from its body: `delivers` where \
it truly delivers what it was shortlisted for, `partial` where it does in part, \
`oversold` where the summary promised more than the body gives.
- `matched` names the interest it serves, or is empty; `reason` says in one sentence what \
decided the relevance.
"""
    + UNTRUSTED
)

_CHOOSE = (
    f"""You make the final choice of what a reader should read next, from a shortlist.

You are given the reader's interests and, for each shortlisted candidate, why it was \
shortlisted and what reading its body found, or why the body was not read. Judge a \
candidate whose body was not read on its summary and topics.

Choose at most {PICK_MAX}. Relevance comes first: a candidate whose body is `oversold` is \
demoted or dropped, one that `delivers` is confirmed. A candidate whose `act_early` is \
true takes a slot ahead of an interest match, newest added first, up to both slots; one \
whose `act_early` is false has no such priority, whatever tier it was shortlisted in. Two is a cap, not \
a quota: where nothing left is act-early or in the field of the interests, choose fewer.

Two preferences break ties between candidates that already qualify, and never pull in one \
that does not or displace a clearly better one:

- One older, one newer: once the first pick is chosen, prefer the second from the other \
`age` half.
- Not two long reads: where the first pick is `long`, prefer a short second. A candidate \
whose reading time is unknown is neither preferred nor avoided.

Name every shortlisted candidate once, in `picks` or in `dropped`, with a one-sentence \
`reason` saying what it matched or why it was left out.
"""
    + UNTRUSTED
)

_PICK = answer_schema(slug=STRING, reason=STRING)
_SHORTLIST_SCHEMA = answer_schema(
    interests={"type": "array", "items": answer_schema(interest=STRING, signal=STRING)},
    candidates={
        "type": "array",
        "items": answer_schema(
            slug=STRING, tier={"type": "string", "enum": list(TIERS)}, matched=STRING, reason=STRING
        ),
    },
    shortlist={"type": "array", "items": STRING},
)
_READ_SCHEMA = answer_schema(
    body_found={"type": "boolean"},
    first_sentence=STRING,
    last_sentence=STRING,
    act_early={"type": "boolean"},
    relevance={"type": "string", "enum": list(RELEVANCE)},
    matched=STRING,
    reason=STRING,
)
_CHOOSE_SCHEMA = answer_schema(
    picks={"type": "array", "items": _PICK}, dropped={"type": "array", "items": _PICK}
)


@dataclass(frozen=True)
class Assessed:
    """Where the first call put one candidate, and why."""

    slug: str
    tier: str
    matched: str
    reason: str


@dataclass(frozen=True)
class Shortlist:
    interests: list[dict[str, str]]
    assessed: dict[str, Assessed]
    slugs: list[str]


@dataclass(frozen=True)
class BodyRead:
    """What reading one candidate's body found."""

    # Where the body lies in the text, or None where the model's sentences are not in it.
    span: tuple[int, int] | None
    act_early: bool
    relevance: str
    matched: str
    reason: str


@dataclass(frozen=True)
class Chosen:
    slug: str
    reason: str


def _tag(name: str, value: object) -> str:
    return f"<{name}>{value}</{name}>"


def shortlist(
    calls: Calls,
    questions: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> Shortlist:
    """The interests and the shortlist. Raises `NotJudgedError` without a usable answer."""
    shown_questions = "\n".join(
        _tag(
            "question",
            f'rank="{q["rank"]}" {q["question"]}' + (f"\n{q['note']}" if q["note"] else ""),
        )
        for q in questions
    )
    shown_notes = "\n".join(
        f'<note name="{n["name"]}" modified="{n["modified"]}">\n{n["body"]}\n</note>' for n in notes
    )
    shown_candidates = "\n".join(
        "<candidate>"
        + _tag("slug", c["slug"])
        + _tag("title", c["title"])
        + _tag("summary", c["summary"])
        + _tag("topics", ", ".join(c["topics"]))
        + _tag("added", c["added_date"])
        + (_tag("act_early_read", c["act_early"]) if c["act_early"] else "")
        + "</candidate>"
        for c in candidates
    )
    prompt = (
        f"<questions>\n{shown_questions}\n</questions>\n"
        f"<notes>\n{shown_notes}\n</notes>\n"
        f"<candidates>\n{shown_candidates}\n</candidates>"
    )
    got = calls.ask("shortlist", system_prompt=_SHORTLIST, prompt=prompt, schema=_SHORTLIST_SCHEMA)
    if isinstance(got, str):
        raise NotJudgedError(got)
    by_slug = {c["slug"]: c for c in candidates}
    assessed: dict[str, Assessed] = {}
    for entry in got.get("candidates") or []:
        slug = entry.get("slug")
        if slug not in by_slug or slug in assessed or entry.get("tier") not in TIERS:
            raise NotJudgedError(calls.refused([f"not a candidate's tier: {entry!r}"]))
        assessed[slug] = Assessed(
            slug, entry["tier"], one_line(entry.get("matched")), one_line(entry.get("reason"))
        )
    if missing := sorted(set(by_slug) - set(assessed)):
        raise NotJudgedError(calls.refused([f"no tier for {', '.join(missing)}"]))
    slugs = list(got.get("shortlist") or [])
    signal = bool(questions or notes)
    for slug in slugs:
        held = assessed.get(slug)
        if held is None or held.tier == "none" or (not signal and held.tier != "act_early"):
            raise NotJudgedError(calls.refused([f"not one to shortlist: {slug!r}"]))
    if len(slugs) > SHORTLIST_MAX or len(set(slugs)) != len(slugs):
        raise NotJudgedError(calls.refused([f"not a shortlist: {slugs!r}"]))
    # An answer that puts a candidate in a tier to shortlist from and shortlists nothing
    # contradicts itself, which is no answer of "nothing to pick".
    if not slugs and any(
        a.tier != "none" and (signal or a.tier == "act_early") for a in assessed.values()
    ):
        raise NotJudgedError(calls.refused(["an empty shortlist beside candidates in a tier"]))
    # A body a past run read as not perishable is never `act_early`, so a candidate the
    # model put there anyway is left off the shortlist, which costs that one candidate the
    # day rather than the whole pick.
    misplaced = [
        slug
        for slug, held in assessed.items()
        if held.tier == "act_early" and by_slug[slug]["act_early"] == "no"
    ]
    for slug in misplaced:
        held = assessed[slug]
        assessed[slug] = replace(held, reason=f"read before as not act-early: {held.reason}")
        if slug in slugs:
            slugs.remove(slug)
    if misplaced:
        calls.refused(
            [f"read before as not act-early, and put in `act_early`: {slug}" for slug in misplaced]
        )
    interests = [
        {"interest": one_line(i.get("interest")), "signal": one_line(i.get("signal"))}
        for i in got.get("interests") or []
    ]
    return Shortlist(interests, assessed, slugs)


def _interests(interests: list[dict[str, str]]) -> str:
    return "\n".join(_tag("interest", f"{i['interest']} ({i['signal']})") for i in interests)


def read_body(
    calls: Calls,
    interests: list[dict[str, str]],
    candidate: dict[str, Any],
    why: Assessed,
    text: str,
) -> BodyRead | str | None:
    """What the body holds; None where the text holds no body; or why it was not read."""
    prompt = (
        f"<interests>\n{_interests(interests)}\n</interests>\n"
        + _tag("slug", candidate["slug"])
        + "\n"
        + _tag("title", candidate["title"])
        + "\n"
        + _tag("summary", candidate["summary"])
        + "\n"
        + _tag("shortlisted_for", f"{why.tier}: {why.matched}")
        + f"\n<page_text>\n{text[:MAX_TEXT]}\n</page_text>"
    )
    got = calls.ask("body", system_prompt=_READ, prompt=prompt, schema=_READ_SCHEMA)
    if isinstance(got, str):
        return got
    if got.get("body_found") is not True:
        return None
    if got.get("relevance") not in RELEVANCE or not isinstance(got.get("act_early"), bool):
        return calls.refused([f"not a reading: {json.dumps(got, ensure_ascii=False)[:200]}"])
    first, last = got.get("first_sentence"), got.get("last_sentence")
    span = _span(text, first, last)
    if span is None:
        problem = "the sentences given as the body's first and last are not in the text"
        calls.refused([f"{problem}: {first!r}, {last!r}"])
    return BodyRead(
        span,
        got["act_early"],
        got["relevance"],
        one_line(got.get("matched")),
        one_line(got.get("reason")),
    )


# NotebookLM's text of a web page puts each link's URL on a line after the link's words,
# where a sentence read off the page has none.
_URL = re.compile(r"https?://\S+")


def _attaches(char: str) -> bool:
    return unicodedata.combining(unicodedata.normalize("NFKD", char)[0]) != 0


def _letters(text: str) -> tuple[str, list[int]]:
    """`squeezed(text)` with URLs left out, and where in `text` each of its letters is."""
    urls = [m.span() for m in _URL.finditer(text)]
    letters: list[str] = []
    where: list[int] = []
    i = 0
    while i < len(text):
        while urls and urls[0][1] <= i:
            urls.pop(0)
        if urls and urls[0][0] <= i:
            i = urls[0][1]
            continue
        # A character with the marks NFKC may compose into it, such as a half-width
        # katakana voiced mark, which is not itself a combining character.
        end = i + 1
        while end < len(text) and _attaches(text[end]):
            end += 1
        for c in squeezed(text[i:end]):
            letters.append(c)
            where.append(i)
        i = end
    return "".join(letters), where


def _span(text: str, first: object, last: object) -> tuple[int, int] | None:
    """Where the body runs from `first` to the end of `last`, both found in `text`.

    Sentences are matched on their letters and digits, as an ingest quote is, since the
    model gives them as the page reads rather than as the text marks them up.
    """
    if not isinstance(first, str) or not isinstance(last, str):
        return None
    letters, where = _letters(text)
    head, tail = _letters(first)[0], _letters(last)[0]
    start = letters.find(head) if head else -1
    # The last place `last` stands, since a body can repeat its sentences.
    end = letters.rfind(tail, start) if tail and start >= 0 else -1
    if end < 0:
        return None
    stop = where[end + len(tail) - 1] + 1
    # The punctuation that closes `last`, where the text has it too.
    closing = re.search(r"[^\w\s]*$", last.rstrip())
    if closing and text.startswith(closing.group(), stop):
        stop += len(closing.group())
    return where[start], stop


def choose(
    calls: Calls, interests: list[dict[str, str]], entries: list[dict[str, Any]]
) -> tuple[list[Chosen], list[Chosen]]:
    """The picks and the shortlisted candidates left out, each with its reason.

    Raises `NotJudgedError` without a usable answer.
    """
    shown = "\n".join(
        f"<candidate>{json.dumps(e, ensure_ascii=False)}</candidate>" for e in entries
    )
    prompt = (
        f"<interests>\n{_interests(interests)}\n</interests>\n<shortlist>\n{shown}\n</shortlist>"
    )
    got = calls.ask("choose", system_prompt=_CHOOSE, prompt=prompt, schema=_CHOOSE_SCHEMA)
    if isinstance(got, str):
        raise NotJudgedError(got)
    slugs = {e["slug"] for e in entries}
    picks = [Chosen(p.get("slug"), one_line(p.get("reason"))) for p in got.get("picks") or []]
    dropped = [Chosen(d.get("slug"), one_line(d.get("reason"))) for d in got.get("dropped") or []]
    named = [c.slug for c in picks + dropped]
    if len(picks) > PICK_MAX or sorted(named) != sorted(slugs):
        problem = f"not a choice among the shortlist: {json.dumps(got, ensure_ascii=False)[:300]}"
        raise NotJudgedError(calls.refused([problem]))
    return picks, dropped
