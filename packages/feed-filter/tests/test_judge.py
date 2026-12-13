"""Behavior tests for the code-driven judge call (``judge``).

The model call is the one thing outside the system, so a fake runner stands in for
the Agent SDK and records what each judgment hands it.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import claude_agent_sdk
import pytest
from claude_agent_sdk import ResultMessage

from feed_filter.judge import VERDICT_SCHEMA, JudgeTask, RunOutput, SdkRunner, judge

CRITERIA = "# Selection criteria\n\n## Topics\n\n- Rust\n"

VERDICT = {
    "keep": True,
    "wall": False,
    "title": "Async Rust runtimes",
    "summary": "非同期ランタイムの設計を解説した記事。",
    "reason": "in scope and deep",
}


@dataclass
class FakeRunner:
    output: RunOutput
    calls: list[dict[str, Any]] = field(default_factory=list)

    def run(self, *, system_prompt: str, prompt: str, full_body: str | None) -> RunOutput:
        self.calls.append(
            {"system_prompt": system_prompt, "prompt": prompt, "full_body": full_body}
        )
        return self.output


def _ok(structured: dict[str, Any] | None = None) -> RunOutput:
    return RunOutput(
        structured=VERDICT if structured is None else structured,
        session_id="s-1",
        cost_usd=0.002,
        error=None,
    )


def _feed_task(body: str | None) -> JudgeTask:
    return JudgeTask(
        site_id="blog",
        url="https://blog.example/post",
        title="Async Rust runtimes",
        kind="feed",
        selection_override=None,
        body=body,
    )


def test_feed_entry_is_judged_from_its_preview_with_the_full_body_on_request() -> None:
    body = "A" * 600 + "TAIL-OF-THE-ARTICLE"
    runner = FakeRunner(_ok())

    result = judge(_feed_task(body), criteria=CRITERIA, runner=runner)

    (call,) = runner.calls
    assert "A" * 500 in call["prompt"]
    assert "TAIL-OF-THE-ARTICLE" not in call["prompt"]
    assert call["full_body"] == body
    assert result.verdict is not None and result.verdict.keep is True
    assert result.session_id == "s-1"
    assert result.cost_usd == 0.002
    assert result.error is None


def test_a_site_selection_override_is_handed_over_word_for_word_as_the_topics() -> None:
    runner = FakeRunner(_ok())
    task = JudgeTask(
        site_id="blog",
        url="https://blog.example/post",
        title="t",
        kind="feed",
        selection_override="Only posts about the Gleam language.",
        body="b",
    )

    judge(task, criteria=CRITERIA, runner=runner)

    (call,) = runner.calls
    assert "Only posts about the Gleam language." in call["prompt"]
    assert "replaces the criteria's Topics section" in call["prompt"]


def test_an_entry_without_a_feed_body_is_read_from_its_page() -> None:
    runner = FakeRunner(_ok())
    task = JudgeTask(
        site_id="idx",
        url="https://idx.example/a",
        title=None,
        kind="scrape",
        selection_override=None,
        body=None,
    )

    judge(task, criteria=CRITERIA, runner=runner)

    (call,) = runner.calls
    assert call["full_body"] is None
    assert "WebFetch https://idx.example/a" in call["prompt"]
    assert "None" not in call["prompt"]


def test_a_failed_call_leaves_the_entry_unjudged_with_its_cause() -> None:
    runner = FakeRunner(
        RunOutput(structured=None, session_id="s-2", cost_usd=0.001, error="max turns reached")
    )

    result = judge(_feed_task("b"), criteria=CRITERIA, runner=runner)

    assert result.verdict is None
    assert result.error == "max turns reached"
    assert result.session_id == "s-2"


def test_an_answer_missing_a_field_is_an_error_rather_than_a_verdict() -> None:
    runner = FakeRunner(_ok({"keep": True, "reason": "r"}))

    result = judge(_feed_task("b"), criteria=CRITERIA, runner=runner)

    assert result.verdict is None
    assert result.error is not None and "wall" in result.error


def test_the_criteria_reach_the_judge_whole_as_its_instructions() -> None:
    runner = FakeRunner(_ok())

    judge(_feed_task("b"), criteria=CRITERIA, runner=runner)

    (call,) = runner.calls
    assert CRITERIA in call["system_prompt"]


def test_a_success_without_structured_output_is_an_error() -> None:
    runner = FakeRunner(RunOutput(structured=None, session_id="s", cost_usd=0.0, error=None))

    result = judge(_feed_task("b"), criteria=CRITERIA, runner=runner)

    assert result.verdict is None
    assert result.error == "the call returned no structured output"


def test_a_field_of_the_wrong_type_is_an_error_rather_than_a_verdict() -> None:
    runner = FakeRunner(_ok({**VERDICT, "keep": "yes"}))

    result = judge(_feed_task("b"), criteria=CRITERIA, runner=runner)

    assert result.verdict is None
    assert result.error == "the verdict's 'keep' is not a boolean"


# The SDK runner is the boundary itself: these replace the SDK's ``query`` with one
# that yields what the CLI would, and check what the runner asks for and reports.


def _fake_query(monkeypatch: pytest.MonkeyPatch, messages: list[Any], seen: list[Any]) -> None:
    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        seen.append(options)
        if options.mcp_servers:
            (server,) = options.mcp_servers.values()
            seen.append(server)
        for message in messages:
            yield message

    monkeypatch.setattr(claude_agent_sdk, "query", query)


def _result(**kw: Any) -> ResultMessage:
    base: dict[str, Any] = {
        "subtype": "success",
        "duration_ms": 1,
        "duration_api_ms": 1,
        "is_error": False,
        "num_turns": 2,
        "session_id": "s-sdk",
        "total_cost_usd": 0.003,
        "structured_output": VERDICT,
    }
    return ResultMessage(**{**base, **kw})


def test_the_sdk_runner_offers_the_body_tool_and_reports_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []
    _fake_query(monkeypatch, [_result()], seen)

    out = SdkRunner().run(system_prompt="sys", prompt="p", full_body="whole body")

    options = seen[0]
    assert options.system_prompt == "sys"
    assert options.tools == ["WebFetch"]
    assert options.setting_sources == []
    assert "mcp__feed_filter__full_body" in options.allowed_tools
    assert options.output_format["schema"] == VERDICT_SCHEMA
    assert out == RunOutput(structured=VERDICT, session_id="s-sdk", cost_usd=0.003, error=None)


def test_the_sdk_runner_offers_no_body_tool_without_a_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []
    _fake_query(monkeypatch, [_result()], seen)

    SdkRunner().run(system_prompt="sys", prompt="p", full_body=None)

    assert seen[0].mcp_servers == {}
    assert seen[0].allowed_tools == ["WebFetch"]


def test_the_sdk_runner_reports_a_failed_call_as_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_query(
        monkeypatch,
        [_result(subtype="error_max_turns", is_error=True, structured_output=None)],
        [],
    )

    out = SdkRunner().run(system_prompt="sys", prompt="p", full_body=None)

    assert out.structured is None
    assert out.error is not None and out.error.startswith("error_max_turns")


def test_the_sdk_runner_reports_a_call_that_ends_without_a_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_query(monkeypatch, [], [])

    out = SdkRunner().run(system_prompt="sys", prompt="p", full_body=None)

    assert out.error == "the call ended without a result"


def test_the_sdk_runner_reports_a_call_that_raises_as_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One failed call must leave its entry unjudged rather than end the whole run.
    async def query(*, prompt: str, options: Any) -> AsyncIterator[Any]:
        raise claude_agent_sdk.CLIConnectionError("the CLI process exited")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(claude_agent_sdk, "query", query)

    out = SdkRunner().run(system_prompt="sys", prompt="p", full_body=None)

    assert out.structured is None
    assert out.error is not None and "the CLI process exited" in out.error
