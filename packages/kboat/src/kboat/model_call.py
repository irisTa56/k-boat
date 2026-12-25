"""A model call for a structured answer, the boundary between code that drives a run and a model.

A code-driven run keeps its control flow in Python and calls a model only for a
judgment: once through a `Runner`, or turn by turn through a `Talker`. A call gets no
write tool, no shell, no setting source and no configured MCP server, so a model talked
into something by the text it reads can change no file or account. Without `web_fetch`
its whole effect is the answer it returns; with it, the model may also request any URL,
and so send out whatever the call was given.

The Agent SDK's API is async while the callers are synchronous, so each call runs its own
event loop inside `SdkRunner` and nothing else touches one. Calls from several threads at
once are therefore independent.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from kboat.json_text import display_text

if TYPE_CHECKING:
    # Loading the SDK takes time, which a command that calls no model does not pay.
    from claude_agent_sdk import EffortLevel

# What a message the CLI wrote itself, such as one telling of an API error, names as its model.
_CLI_ITSELF = "<synthetic>"

# How many turns one call may take, its uses of a tool included.
_MAX_TURNS = 8


@dataclass(frozen=True)
class RunOutput:
    """What one model call returned: the structured answer, or why there is none."""

    structured: dict[str, Any] | None
    session_id: str | None
    cost_usd: float | None
    error: str | None
    # The model that answered, by its full name, where the caller names only an alias.
    model: str | None = None


@dataclass(frozen=True)
class ServedText:
    """A text the model may ask for, through an in-process tool named `tool`.

    For a text the call often does not need: it costs tokens only when asked for.
    """

    tool: str
    description: str
    text: str


class Runner(Protocol):
    """Calls the model once for an answer in `schema`'s shape.

    `web_fetch` says whether the model may fetch a page, and `served` is a text it may
    read on request.
    """

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        schema: dict[str, Any],
        web_fetch: bool,
        served: ServedText | None,
    ) -> RunOutput: ...


class Conversation(Protocol):
    """One conversation with the model, which holds all that was said in it before.

    A turn that returns an error ends it: nothing may be said after one.
    """

    def say(self, prompt: str) -> RunOutput: ...


class Talker(Protocol):
    """Opens a conversation in which every answer has `schema`'s shape.

    One shape serves the whole conversation, since a turn that asked for another would
    have the model read again, uncached, all that was said before it.
    """

    def converse(self, *, system_prompt: str, schema: dict[str, Any]) -> Conversation: ...


class SdkRunner:
    """A `Runner` and `Talker` that calls the model through the Claude Agent SDK.

    `cwd` is to be one fixed temporary directory outside any repository. Claude Code
    keys auto memory by the git repository the working directory belongs to, so from
    inside this one the call's context would carry the project's memory index; a session
    whose directory is temporary is one a transcript reviewer can tell apart from
    interactive work and skip; and transcripts are filed under a directory named after
    the working directory, so a fresh one per call would leave a directory per call.

    `server` names the in-process MCP server a served text comes from, and so is part
    of the tool name the model sees. `timeout` is how many seconds a call may take, with
    no limit where it is None; each turn of a conversation is a call. `effort` is how much
    the model is to put into an answer, or the model's own default where it is None.
    """

    def __init__(
        self,
        *,
        model: str,
        cwd: Path,
        server: str,
        max_turns: int = _MAX_TURNS,
        timeout: float | None = None,
        effort: EffortLevel | None = None,
    ) -> None:
        self.model = model
        self.cwd = cwd
        self.server = server
        self.max_turns = max_turns
        self.timeout = timeout
        self.effort = effort

    def run(
        self,
        *,
        system_prompt: str,
        prompt: str,
        schema: dict[str, Any],
        web_fetch: bool,
        served: ServedText | None,
    ) -> RunOutput:
        return self._call(system_prompt, prompt, schema, web_fetch, served, None)

    def converse(self, *, system_prompt: str, schema: dict[str, Any]) -> Conversation:
        return _SdkConversation(
            lambda prompt, session: self._call(system_prompt, prompt, schema, False, None, session)
        )

    def _call(
        self,
        system_prompt: str,
        prompt: str,
        schema: dict[str, Any],
        web_fetch: bool,
        served: ServedText | None,
        resume: str | None,
    ) -> RunOutput:
        # Imported here, and in `_run`, so a command that calls no model does not pay
        # for loading the SDK.
        import anyio

        return anyio.run(self._run, system_prompt, prompt, schema, web_fetch, served, resume)

    async def _run(
        self,
        system_prompt: str,
        prompt: str,
        schema: dict[str, Any],
        web_fetch: bool,
        served: ServedText | None,
        resume: str | None,
    ) -> RunOutput:
        import anyio
        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            ClaudeSDKError,
            ResultMessage,
            create_sdk_mcp_server,
            query,
            tool,
        )

        mcp_servers: dict[str, Any] = {}
        web = ["WebFetch"] if web_fetch else []
        allowed = list(web)
        if served is not None:
            text = served.text

            @tool(served.tool, served.description, {})
            async def serve(_args: dict[str, Any]) -> dict[str, Any]:
                return {"content": [{"type": "text", "text": text}]}

            mcp_servers[self.server] = create_sdk_mcp_server(self.server, tools=[serve])
            allowed.append(f"mcp__{self.server}__{served.tool}")
        # /tmp empties on reboot, so make sure the directory is there every call.
        self.cwd.mkdir(parents=True, exist_ok=True)
        options = ClaudeAgentOptions(
            cwd=self.cwd,
            system_prompt=system_prompt,
            model=self.model,
            effort=self.effort,
            max_turns=self.max_turns,
            tools=web,
            allowed_tools=allowed,
            mcp_servers=mcp_servers,
            strict_mcp_config=True,
            setting_sources=[],
            resume=resume,
            output_format={"type": "json_schema", "schema": schema},
        )
        result: ResultMessage | None = None
        model: str | None = None
        error: str | None = None
        with anyio.move_on_after(self.timeout) as scope:
            try:
                async for message in query(prompt=prompt, options=options):
                    if isinstance(message, ResultMessage):
                        result = message
                    elif isinstance(message, AssistantMessage) and message.model != _CLI_ITSELF:
                        model = message.model
            except ClaudeSDKError as exc:
                # One failed call costs its own unit rather than ending the caller's run.
                # The SDK raises after an error result too, whose session and cost still count.
                error = f"{type(exc).__name__}: {exc}"
        if result is None:
            if error is None and scope.cancelled_caught:
                error = f"the call took longer than {self.timeout} s"
            error = error or "the call ended without a result"
            return RunOutput(None, None, None, display_text(error), model)
        if error is None and (result.is_error or result.subtype != "success"):
            error = f"{result.subtype}: {result.errors or result.result}"
        return RunOutput(
            structured=result.structured_output if error is None else None,
            session_id=result.session_id,
            cost_usd=result.total_cost_usd,
            # Decoded JSON too, and a caller may write a failed call's error to a note.
            error=None if error is None else display_text(error),
            model=model,
        )


class _SdkConversation:
    """Resumes one session of the CLI on each turn, by `call(prompt, session)`."""

    def __init__(self, call: Callable[[str, str | None], RunOutput]) -> None:
        self._call = call
        self._session: str | None = None
        self._cost = 0.0

    def say(self, prompt: str) -> RunOutput:
        out = self._call(prompt, self._session)
        self._session = out.session_id
        if out.cost_usd is None:
            return out
        # The CLI gives the cost of a resumed session from its start.
        own, self._cost = out.cost_usd - self._cost, out.cost_usd
        return replace(out, cost_usd=own)
