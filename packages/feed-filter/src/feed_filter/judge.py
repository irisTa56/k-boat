"""The code-driven keep/drop judgment for one article entry.

The run skill's orchestrator hands each entry to a judging subagent; this module is
the same judgment called from code, so a run's control flow can live in Python and
the model is called only for the verdict (issue #275).
The call itself goes through a ``Runner``, the one boundary to the model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from feed_filter.config import SUMMARY_PREVIEW_CHARS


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
class RunOutput:
    """What one model call returned: the structured answer, or why there is none."""

    structured: dict[str, Any] | None
    session_id: str | None
    cost_usd: float | None
    error: str | None


@dataclass(frozen=True)
class JudgeResult:
    """A judgment's outcome: the verdict, or the error that left the entry unjudged."""

    verdict: Verdict | None
    error: str | None
    session_id: str | None
    cost_usd: float | None


class Runner(Protocol):
    """Calls the model once, serving ``full_body`` to it on request when one is given."""

    def run(self, *, system_prompt: str, prompt: str, full_body: str | None) -> RunOutput: ...


FULL_BODY_TOOL = "full_body"


def _task_prompt(task: JudgeTask) -> str:
    """The task for one entry: what to read, in which order, and what a wall is.

    It states what the run skill's step 2 has its orchestrator tell each judging
    subagent, so a judgment reached here follows the same staged reading.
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
    out = runner.run(system_prompt=_system_prompt(criteria), prompt=prompt, full_body=task.body)
    verdict, error = None, out.error
    if error is None:
        verdict, error = _parse_verdict(out.structured)
    return JudgeResult(
        verdict=verdict, error=error, session_id=out.session_id, cost_usd=out.cost_usd
    )


# The criteria file's "Output" section: ``summary`` may be left out on a drop.
VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "keep": {"type": "boolean"},
        "wall": {"type": "boolean"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["keep", "wall", "title", "reason"],
    "additionalProperties": False,
}


def _parse_verdict(structured: dict[str, Any] | None) -> tuple[Verdict | None, str | None]:
    """The verdict ``structured`` holds, or why it holds none."""
    if structured is None:
        return None, "the call returned no structured output"
    for key, prop in VERDICT_SCHEMA["properties"].items():
        expected = bool if prop["type"] == "boolean" else str
        if key not in structured:
            if key in VERDICT_SCHEMA["required"]:
                return None, f"the verdict has no {key!r}"
        elif not isinstance(structured[key], expected):
            return None, f"the verdict's {key!r} is not a {prop['type']}"
    return (
        Verdict(
            keep=structured["keep"],
            wall=structured["wall"],
            title=structured["title"],
            summary=structured.get("summary", ""),
            reason=structured["reason"],
        ),
        None,
    )


_TOOL_SERVER = "feed_filter"


class SdkRunner:
    """A ``Runner`` that calls the model through the Claude Agent SDK.

    The SDK's API is async while the rest of feed-filter is synchronous, so each call
    runs its own event loop here and nothing else in the package touches one. The
    judge gets WebFetch and, when the gather found a feed body, an in-process tool
    serving it; no setting source, MCP server or write tool reaches it.
    """

    def __init__(self, *, model: str = "haiku", max_turns: int = 8) -> None:
        self.model = model
        self.max_turns = max_turns

    def run(self, *, system_prompt: str, prompt: str, full_body: str | None) -> RunOutput:
        import anyio
        from claude_agent_sdk import ClaudeSDKError

        try:
            return anyio.run(self._run, system_prompt, prompt, full_body)
        except ClaudeSDKError as exc:
            # One failed call leaves its entry unjudged rather than ending the run.
            return RunOutput(None, None, None, f"{type(exc).__name__}: {exc}")

    async def _run(self, system_prompt: str, prompt: str, full_body: str | None) -> RunOutput:
        from claude_agent_sdk import (
            ClaudeAgentOptions,
            ResultMessage,
            create_sdk_mcp_server,
            query,
            tool,
        )

        mcp_servers: dict[str, Any] = {}
        allowed = ["WebFetch"]
        if full_body is not None:

            @tool(FULL_BODY_TOOL, "Return the feed's whole body for this entry.", {})
            async def serve_body(_args: dict[str, Any]) -> dict[str, Any]:
                return {"content": [{"type": "text", "text": full_body}]}

            mcp_servers[_TOOL_SERVER] = create_sdk_mcp_server(_TOOL_SERVER, tools=[serve_body])
            allowed.append(f"mcp__{_TOOL_SERVER}__{FULL_BODY_TOOL}")
        options = ClaudeAgentOptions(
            system_prompt=system_prompt,
            model=self.model,
            max_turns=self.max_turns,
            tools=["WebFetch"],
            allowed_tools=allowed,
            mcp_servers=mcp_servers,
            strict_mcp_config=True,
            setting_sources=[],
            output_format={"type": "json_schema", "schema": VERDICT_SCHEMA},
        )
        result: ResultMessage | None = None
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, ResultMessage):
                result = message
        if result is None:
            return RunOutput(None, None, None, "the call ended without a result")
        error = None
        if result.is_error or result.subtype != "success":
            error = f"{result.subtype}: {result.errors or result.result}"
        return RunOutput(
            structured=result.structured_output,
            session_id=result.session_id,
            cost_usd=result.total_cost_usd,
            error=error,
        )
