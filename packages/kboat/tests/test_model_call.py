"""Behavior tests for the one model-call boundary (`kboat.model_call`).

The Agent SDK's `query` is what lies outside the system, so these replace it with one
that yields what the CLI would, and check what the runner asks for and reports.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import claude_agent_sdk
import pytest
from claude_agent_sdk import ResultMessage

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


def _run(tmp_path: Path, *, web_fetch: bool = False, served: ServedText | None = None) -> RunOutput:
    runner = SdkRunner(model="haiku", cwd=tmp_path / "calls", server="srv")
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
