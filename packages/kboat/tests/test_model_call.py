"""Behavior tests for the one model-call boundary (`kboat.model_call`).

The Agent SDK's `query` is what lies outside the system, so these replace it with one
that yields what the CLI would, and check what the runner asks for and reports.
"""

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import anyio
import claude_agent_sdk
import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage

from kboat.model_call import RunOutput, SdkRunner, ServedText

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
ANSWER = {"ok": True}


def _fake_query(monkeypatch: pytest.MonkeyPatch, messages: list[Any]) -> list[Any]:
    """Replace the SDK's `query`; the options of each call land in the returned list."""
    seen: list[Any] = []

    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        seen.append(options)
        for message in messages:
            yield message

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    return seen


def _result(**kw: Any) -> ResultMessage:
    base: dict[str, Any] = {
        "subtype": "success",
        "duration_ms": 1,
        "duration_api_ms": 1,
        "is_error": False,
        "num_turns": 2,
        "session_id": "s-sdk",
        "total_cost_usd": 0.003,
        "structured_output": ANSWER,
    }
    return ResultMessage(**{**base, **kw})


def _run(
    tmp_path: Path,
    *,
    web_fetch: bool = False,
    served: ServedText | None = None,
    timeout: float | None = None,
    **asked: Any,
) -> RunOutput:
    runner = SdkRunner(
        model="haiku", cwd=tmp_path / "calls", server="srv", timeout=timeout, **asked
    )
    return runner.run(
        system_prompt="sys", prompt="p", schema=SCHEMA, web_fetch=web_fetch, served=served
    )


def test_a_call_returns_the_structured_answer_with_its_session_and_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    options = _fake_query(monkeypatch, [_result()])

    out = _run(tmp_path)

    assert out == RunOutput(structured=ANSWER, session_id="s-sdk", cost_usd=0.003, error=None)
    assert options[0].system_prompt == "sys"
    assert options[0].model == "haiku"
    assert options[0].output_format == {"type": "json_schema", "schema": SCHEMA}


def test_a_call_is_made_at_the_effort_asked_for_or_at_the_models_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    options = _fake_query(monkeypatch, [_result()])

    _run(tmp_path)
    _run(tmp_path, effort="high")

    assert [o.effort for o in options] == [None, "high"]


def _said(*models: str) -> list[AssistantMessage]:
    return [AssistantMessage(content=[], model=m) for m in models]


def test_a_call_tells_the_model_that_answered_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The runner asks for an alias, and the CLI decides which model that is. What the CLI
    # says itself, as of an API error, it signs `<synthetic>`.
    _fake_query(monkeypatch, [*_said("claude-haiku-9", "<synthetic>"), _result()])

    assert _run(tmp_path).model == "claude-haiku-9"


async def _with_an_error_result() -> AsyncIterator[Any]:
    # The CLI exits non-zero after an error result, so the SDK yields it and then raises.
    why = "out of turns"
    yield _result(subtype="error_max_turns", is_error=True, errors=[why], structured_output=None)
    raise claude_agent_sdk.ResultError(
        f"Claude Code returned an error result: {why}",
        data={"subtype": "error_max_turns", "is_error": True, "errors": [why]},
        exit_code=1,
    )


async def _with_an_sdk_error() -> AsyncIterator[Any]:
    raise claude_agent_sdk.CLIConnectionError("the CLI process exited")
    yield  # pragma: no cover - makes this an async generator


async def _past_its_time() -> AsyncIterator[Any]:
    await anyio.sleep(30)
    yield _result()


async def _without_a_result() -> AsyncIterator[Any]:
    return
    yield  # pragma: no cover - makes this an async generator


@pytest.mark.parametrize(
    ("models", "answered"),
    [(("claude-haiku-9", "<synthetic>"), "claude-haiku-9"), (("<synthetic>",), None)],
    ids=["model-answered", "no-model-answered"],
)
@pytest.mark.parametrize(
    ("ending", "timeout", "why"),
    [
        (_with_an_error_result, None, "out of turns"),
        (_with_an_sdk_error, None, "the CLI process exited"),
        (_past_its_time, 0.01, "longer than 0.01 s"),
        (_without_a_result, None, "ended without a result"),
    ],
    ids=["error-result", "sdk-error", "timeout", "no-result"],
)
def test_a_failed_call_still_tells_the_model_that_answered_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ending: Callable[[], AsyncIterator[Any]],
    timeout: float | None,
    why: str,
    models: tuple[str, ...],
    answered: str | None,
) -> None:
    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        for message in _said(*models):
            yield message
        async for message in ending():
            yield message

    monkeypatch.setattr(claude_agent_sdk, "query", query)

    out = _run(tmp_path, timeout=timeout)

    assert out.structured is None
    assert out.error is not None and why in out.error
    assert out.model == answered


def test_a_call_gets_no_tool_setting_or_server_it_was_not_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = _fake_query(monkeypatch, [_result()])

    _run(tmp_path)

    (options,) = seen
    assert options.tools == []
    assert options.allowed_tools == []
    assert options.mcp_servers == {}
    assert options.strict_mcp_config is True
    assert options.setting_sources == []


def test_a_call_may_be_given_webfetch_and_one_served_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen = _fake_query(monkeypatch, [_result()])

    _run(tmp_path, web_fetch=True, served=ServedText("page", "Return the page.", "whole page"))

    (options,) = seen
    assert options.tools == ["WebFetch"]
    assert options.allowed_tools == ["WebFetch", "mcp__srv__page"]
    assert list(options.mcp_servers) == ["srv"]


def test_a_served_text_is_what_its_tool_answers_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_query(monkeypatch, [_result()])
    offered: list[claude_agent_sdk.SdkMcpTool[Any]] = []

    def server(_name: str, *, tools: list[claude_agent_sdk.SdkMcpTool[Any]]) -> dict[str, str]:
        offered.extend(tools)
        return {}

    monkeypatch.setattr(claude_agent_sdk, "create_sdk_mcp_server", server)

    _run(tmp_path, served=ServedText("page", "Return the page.", "whole page"))

    (tool,) = offered
    assert (tool.name, tool.description) == ("page", "Return the page.")
    assert anyio.run(tool.handler, {}) == {"content": [{"type": "text", "text": "whole page"}]}


def test_the_session_runs_in_the_callers_directory_made_on_every_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # /tmp empties on reboot, so the runner makes the directory on every call.
    seen = _fake_query(monkeypatch, [_result()])

    _run(tmp_path)

    assert seen[0].cwd == tmp_path / "calls"
    assert (tmp_path / "calls").is_dir()


def test_a_failed_call_is_an_error_with_its_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_query(
        monkeypatch, [_result(subtype="error_max_turns", is_error=True, structured_output=None)]
    )

    out = _run(tmp_path)

    assert out.structured is None
    assert out.session_id == "s-sdk"
    assert out.error is not None and out.error.startswith("error_max_turns")


def test_an_error_result_the_sdk_raises_after_keeps_its_session_and_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        async for message in _with_an_error_result():
            yield message

    monkeypatch.setattr(claude_agent_sdk, "query", query)

    out = _run(tmp_path)

    assert (out.session_id, out.cost_usd) == ("s-sdk", 0.003)
    assert out.error is not None and "out of turns" in out.error


def test_a_call_that_ends_without_a_result_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_query(monkeypatch, [])

    assert _run(tmp_path).error == "the call ended without a result"


def test_a_call_that_raises_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # One failed call must cost its own unit rather than end the caller's run.
    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        raise claude_agent_sdk.CLIConnectionError("the CLI process exited")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(claude_agent_sdk, "query", query)

    out = _run(tmp_path)

    assert out.structured is None
    assert out.error is not None and "the CLI process exited" in out.error


def test_a_call_that_outlives_its_time_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        await anyio.sleep(30)
        yield _result()

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    runner = SdkRunner(model="haiku", cwd=tmp_path, server="srv", timeout=0.01)

    out = runner.run(system_prompt="sys", prompt="p", schema=SCHEMA, web_fetch=False, served=None)

    assert out == RunOutput(None, None, None, "the call took longer than 0.01 s")


def _talk(monkeypatch: pytest.MonkeyPatch, *results: ResultMessage) -> list[tuple[str, Any]]:
    """Have each call of the SDK's `query` yield the next of `results`; what each was sent."""
    sent: list[tuple[str, Any]] = []
    left = list(results)

    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        sent.append((prompt, options))
        yield left.pop(0)

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    return sent


def test_a_conversation_goes_on_in_the_session_its_first_turn_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent = _talk(monkeypatch, _result(), _result())
    runner = SdkRunner(model="opus", cwd=tmp_path, server="srv")

    talk = runner.converse(system_prompt="sys", schema=SCHEMA)
    talk.say("the article")
    talk.say("the notes")

    (first, opened), (second, resumed) = sent
    assert (first, second) == ("the article", "the notes")
    assert (opened.resume, resumed.resume) == (None, "s-sdk")
    # Anything else that differed would have the model read the whole conversation uncached.
    opened.resume = resumed.resume = None
    assert opened == resumed
    assert opened.tools == opened.allowed_tools == []


def test_each_turn_of_a_conversation_is_told_with_its_own_cost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The CLI counts a resumed session's cost from its start.
    _talk(monkeypatch, *(_result(total_cost_usd=c) for c in (0.5, 0.75, 1.75)))
    runner = SdkRunner(model="opus", cwd=tmp_path, server="srv")

    talk = runner.converse(system_prompt="sys", schema=SCHEMA)

    assert [talk.say("p").cost_usd for _ in range(3)] == [0.5, 0.25, 1.0]
