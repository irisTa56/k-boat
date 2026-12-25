"""The code-driven keep/drop judgment for one article entry or forum candidate.

The code-driven runs call this module once per candidate, so a run's control flow
lives in Python and the model is called only for the verdict (issue #275).
The call itself goes through a ``kboat.model_call`` ``Runner``, the one boundary to the
model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kboat.json_text import display_text
from kboat.model_call import Runner, RunOutput, ServedText

# Length of the body preview the judge's prompt carries (and of a ``query-new``
# entry's stdout ``summary``): enough to drop a clearly out-of-scope entry from
# title and preview without reading the body.
SUMMARY_PREVIEW_CHARS = 500


@dataclass(frozen=True)
class JudgeTask:
    """One entry to judge, with the feed body the gather found for it, if any."""

    site_id: str
    url: str
    title: str | None
    kind: str
    selection_override: str | None
    body: str | None


@dataclass(frozen=True)
class Verdict:
    """The judge's answer, in the shape the criteria file's "Output" section names."""

    keep: bool
    wall: bool
    title: str
    summary: str
    reason: str


@dataclass(frozen=True)
class JudgeResult:
    """A judgment's outcome: the verdict, or the error that left the entry unjudged."""

    verdict: Verdict | None
    error: str | None
    session_id: str | None
    cost_usd: float | None


FULL_BODY_TOOL = "full_body"


def _task_prompt(task: JudgeTask) -> str:
    """The task for one entry: what to read, in which order, and what a wall is.

    The reading is staged to save cost: for an entry with a feed body, the whole
    body, and the page past it, are read only where its title and preview leave it
    in scope.
    """
    lines = [
        "Judge this entry against the selection criteria in your instructions.",
        f"- site: {task.site_id}",
        f"- kind: {task.kind}",
        f"- url: {task.url}",
        f"- title: {task.title if task.title is not None else '(none)'}",
    ]
    if task.selection_override is not None:
        lines += [
            "",
            (
                "This site's own selection replaces the criteria's Topics section; judge "
                "the Topics by it, word for word:"
            ),
            task.selection_override,
        ]
    lines.append("")
    if task.body is not None:
        preview = task.body[:SUMMARY_PREVIEW_CHARS]
        if len(task.body) > SUMMARY_PREVIEW_CHARS:
            preview += "…"
        lines += [
            "The first part of the feed's body for this entry:",
            "<preview>",
            preview,
            "</preview>",
            "",
            (
                "If the title and this preview already place the entry outside the Topics, "
                "drop it on that alone."
            ),
            (
                f"Otherwise call the `{FULL_BODY_TOOL}` tool, which returns the feed's whole "
                "body for this entry, and judge its depth from that."
            ),
            (
                "Where that body is a teaser too thin to judge depth from, such as one that "
                f"stops at a 'read more' link, WebFetch {task.url} for the full text."
            ),
            (
                "The preview and the feed body come from the feed rather than the page, so "
                "an entry decided from either of them has `wall = false`."
            ),
        ]
    else:
        lines += [
            "There is no feed body for this entry.",
            (
                f"WebFetch {task.url} and judge from the page; the title you return is the "
                "only title the note will have."
            ),
        ]
    lines += [
        (
            "A WebFetch result that ends with a note that it read only part of the page has "
            "not shown the page yet: fetch again at the offset the note names before "
            "deciding whether the article is there."
        ),
        (
            "Where a WebFetch returns a login wall, paywall or subscribe gate instead of "
            "the article, set `wall = true` rather than guessing keep or drop."
        ),
        ("Return the verdict in the structured output the criteria's Output section describes."),
    ]
    return "\n".join(lines)


def _system_prompt(criteria: str) -> str:
    """The judge's instructions: its role, then the criteria file whole.

    The file goes in verbatim rather than restated, since a restatement is what the
    judge would then judge by.
    """
    return (
        "You judge one candidate for a personal reading filter.\n"
        "The task you are given says what to read; judge it by the selection "
        "criteria below and return only the output the task asks for.\n\n"
        f"{criteria}"
    )


def judge(task: JudgeTask, *, criteria: str, runner: Runner) -> JudgeResult:
    """Judge ``task`` against ``criteria`` with one model call."""
    prompt = _task_prompt(task)
    out = runner.run(
        system_prompt=_system_prompt(criteria),
        prompt=prompt,
        schema=VERDICT_SCHEMA,
        web_fetch=True,
        served=ServedText(FULL_BODY_TOOL, "Return the feed's whole body for this entry.", task.body)
        if task.body is not None
        else None,
    )
    return _result(out, VERDICT_SCHEMA)


# The criteria file's "Output" section. ``summary`` is required although a drop that
# is not a wall leaves it empty, since a model may leave out an optional field where a
# note is written too, giving a card with nothing to triage it by.
VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "keep": {"type": "boolean"},
        "wall": {"type": "boolean"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["keep", "wall", "title", "summary", "reason"],
    "additionalProperties": False,
}


def _parse_verdict(
    structured: dict[str, Any] | None, schema: dict[str, Any]
) -> tuple[Verdict | None, str | None]:
    """The verdict ``structured`` holds under ``schema``, or why it holds none.

    A schema without ``wall`` answers for a candidate that cannot be walled, so its
    verdict has ``wall`` false. Its text fields are decoded JSON and reach a note, so
    they are repaired here as ``json_text`` says display text is.
    """
    if structured is None:
        return None, "the call returned no structured output"
    for key, prop in schema["properties"].items():
        expected = bool if prop["type"] == "boolean" else str
        if key not in structured:
            if key in schema["required"]:
                return None, f"the verdict has no {key!r}"
        elif not isinstance(structured[key], expected):
            return None, f"the verdict's {key!r} is not a {prop['type']}"
    return (
        Verdict(
            keep=structured["keep"],
            wall=structured.get("wall", False),
            title=display_text(structured["title"]),
            summary=display_text(structured["summary"]),
            reason=display_text(structured["reason"]),
        ),
        None,
    )


@dataclass(frozen=True)
class TopicTask:
    """A forum topic's opening post to judge under Rule A, as the gather found it.

    ``op_text`` is the whole text the gather holds for the opening post, or None
    where it holds none; ``forum_subject`` is the forum's own subject, excluded as
    a reason to keep.
    """

    site_id: str
    topic_url: str
    title: str
    op_text: str | None
    forum_subject: str | None
    selection_override: str | None


# A forum candidate's answer: the criteria's Output without ``wall``, since a public
# Discourse topic is not gated.
FORUM_VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {k: v for k, v in VERDICT_SCHEMA["properties"].items() if k != "wall"},
    "required": [k for k in VERDICT_SCHEMA["required"] if k != "wall"],
    "additionalProperties": False,
}


def _override_lines(selection_override: str | None) -> list[str]:
    if selection_override is None:
        return []
    return [
        "",
        (
            "This site's own selection replaces the criteria's Topics section; judge "
            "the Topics by it, word for word:"
        ),
        selection_override,
    ]


def _topic_prompt(task: TopicTask) -> str:
    """The Rule-A task: cross-domain interest in the opening post."""
    lines = [
        (
            "Judge whether this forum topic would interest a reader from outside the forum's "
            "own community, against the selection criteria in your instructions."
        ),
        f"- site: {task.site_id}",
        f"- topic url: {task.topic_url}",
        f"- title: {task.title}",
    ]
    lines += _override_lines(task.selection_override)
    lines.append("")
    if task.forum_subject is not None:
        lines += [
            f"The forum's own subject is: {task.forum_subject}",
            (
                "That subject is excluded as a reason to keep: a topic interesting only "
                "because it is on that subject is a drop."
            ),
            (
                "Being written in or for the forum's language does not make a topic "
                "cross-domain: ecosystem tooling (a parser, an HTTP library, a web-framework "
                "add-on, a test helper, a native binding) is on the forum's subject even "
                "with benchmarks, and a library is cross-domain only when its domain is."
            ),
            (
                "The one exception is a serious security vulnerability or advisory, which "
                "is kept even when it is on the forum's own subject."
            ),
        ]
    else:
        lines.append(
            "The forum has no subject of its own to exclude: judge the topic on interest alone."
        )
    lines += [
        (
            "Keep a substantial opening post, or a question or discussion the reader could "
            "contribute to, when its subject connects to a reader interest in the criteria; "
            "judge the subject's domain, not the post's polish."
        ),
        (
            "Drop regardless of polish a talk or meetup announcement that is just a link "
            "and a blurb, a job, hiring or freelance post, and an off-topic or trivial "
            "question."
        ),
        "",
    ]
    if task.op_text is not None:
        lines += [
            "The opening post's text, whole:",
            "<opening_post>",
            task.op_text,
            "</opening_post>",
            "",
            (
                "Decide from the title and this text; only where they are too thin to "
                f"decide, WebFetch {task.topic_url} for the full opening post."
            ),
        ]
    else:
        lines.append(
            f"There is no text for the opening post: WebFetch {task.topic_url} and judge "
            "from the page."
        )
    lines += [
        "Never fetch the forum's feeds.",
        (
            "Return the verdict in the structured output the criteria's Output section "
            "describes, without `wall`: a forum topic is public, so it has no wall to report."
        ),
    ]
    return "\n".join(lines)


def judge_topic(task: TopicTask, *, criteria: str, runner: Runner) -> JudgeResult:
    """Judge a forum topic's opening post under Rule A with one model call."""
    out = runner.run(
        system_prompt=_system_prompt(criteria),
        prompt=_topic_prompt(task),
        schema=FORUM_VERDICT_SCHEMA,
        web_fetch=True,
        served=None,
    )
    return _result(out, FORUM_VERDICT_SCHEMA)


@dataclass(frozen=True)
class PostTask:
    """One popular post of a forum topic to judge under Rule B."""

    site_id: str
    topic_url: str
    title: str
    post_number: int
    like_count: int
    text: str
    selection_override: str | None


def _post_prompt(task: PostTask) -> str:
    """The Rule-B task: whether one popular post holds worth-reading information."""
    lines = [
        (
            "Judge whether this forum post holds information worth reading, against the "
            "selection criteria in your instructions."
        ),
        f"- site: {task.site_id}",
        f"- topic url: {task.topic_url}",
        f"- topic title: {task.title}",
        f"- post number: {task.post_number}",
        f"- likes: {task.like_count}",
    ]
    lines += _override_lines(task.selection_override)
    lines += [
        "",
        "The post's text, whole:",
        "<post>",
        task.text,
        "</post>",
        "",
        (
            "Judge the post's own content: it is often a reply, so whether the topic's "
            "opening post is substantial does not matter."
        ),
        ("The forum's own subject is not excluded here: a post on it may still be worth reading."),
        (
            "Popularity got the post here and is not the verdict: keep a substantive post "
            "(an insightful answer, a benchmark, a design rationale), and drop a merely "
            "popular promotional or social one (a release blurb, congratulations, a +1)."
        ),
        (
            "Return the verdict in the structured output the criteria's Output section "
            "describes, without `wall`: a forum post is public, so it has no wall to report."
        ),
    ]
    return "\n".join(lines)


def judge_post(task: PostTask, *, criteria: str, runner: Runner) -> JudgeResult:
    """Judge one popular forum post under Rule B with one model call, fetching nothing."""
    out = runner.run(
        system_prompt=_system_prompt(criteria),
        prompt=_post_prompt(task),
        schema=FORUM_VERDICT_SCHEMA,
        web_fetch=False,
        served=None,
    )
    return _result(out, FORUM_VERDICT_SCHEMA)


def _result(out: RunOutput, schema: dict[str, Any]) -> JudgeResult:
    verdict, error = None, out.error
    if error is None:
        verdict, error = _parse_verdict(out.structured, schema)
    return JudgeResult(
        verdict=verdict, error=error, session_id=out.session_id, cost_usd=out.cost_usd
    )
