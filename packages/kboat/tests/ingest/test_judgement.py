"""Behavior tests for the ingest's three model calls (`kboat.ingest.judgement`).

The model lies outside the system: a fake runner answers for it, and the tests check
what each call hands over and which answers it takes.
"""

import json
from typing import Any

import pytest

from kboat.ingest.judgement import (
    Article,
    Calls,
    Description,
    choose_title,
    describe,
    judge_article,
)
from kboat.model_call import RunOutput
from kboat.nblm import Guide

PROSE = "The scheduler was rewritten in Gleam, and the   old one was\nretired in March."
TEXT = f"Log in\nCookies\n{PROSE}\nRelated posts"
GUIDE = Guide("A scheduler rewritten in Gleam.", ("Gleam", "スケジューラ"))


class FakeRunner:
    """Answers each call in turn: a dict is the structured answer, a string an error."""

    def __init__(self, *answers: dict[str, Any] | str) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def run(self, **kw: Any) -> RunOutput:
        self.calls.append(kw)
        got = self.answers.pop(0)
        n = f"s-{len(self.calls)}"
        if isinstance(got, str):
            return RunOutput(None, n, 0.01, got)
        return RunOutput(got, n, 0.01, None)


def article(quote: str = "The scheduler was rewritten in Gleam") -> dict[str, Any]:
    return {"verdict": "article", "quote": quote, "reason": "prose on the subject"}


WALL = {"verdict": "wall", "quote": "", "reason": "only a sign-in prompt"}


def test_no_call_is_given_a_tool() -> None:
    runner = FakeRunner({"title": "A"}, WALL, article(), {"summary": "要約。", "topics": ["Gleam"]})
    calls = Calls(runner)

    choose_title(calls, ("A",), "link")
    judge_article(calls, "A", TEXT, lambda: GUIDE)
    describe(calls, "A", GUIDE)

    assert len(runner.calls) == 4
    for call in runner.calls:
        assert call["web_fetch"] is False
        assert call["served"] is None


def test_every_call_is_on_record_with_its_session_and_outcome() -> None:
    calls = Calls(FakeRunner("overloaded", WALL, article()))

    choose_title(calls, ("A",), "link")
    judge_article(calls, "A", TEXT, lambda: GUIDE)

    assert [(c["purpose"], c["session_id"], c["error"]) for c in calls.records] == [
        ("title", "s-1", "overloaded"),
        ("article", "s-2", None),
        ("article_second_look", "s-3", None),
    ]


def test_an_answer_on_record_can_be_written_as_utf8_whatever_the_model_put_in_it() -> None:
    # json.loads hands back a lone surrogate for a "\\ud83d" escape, at any depth.
    answer = {"title": "A\ud83d", "topics": ["Gleam", "ok\ude00"], "nested": {"deep": ["\ud83d"]}}
    calls = Calls(FakeRunner(answer))

    calls.ask("title", system_prompt="s", prompt="p", schema={})

    log = json.dumps(calls.records, ensure_ascii=False)
    log.encode("utf-8")


# The title


def test_the_title_is_the_candidate_the_model_picked() -> None:
    runner = FakeRunner({"title": "A post"})

    chosen = choose_title(Calls(runner), ("A post | Site", "Site"), "a link")

    assert chosen == ("A post", None)
    for candidate in ("A post | Site", "Site", "a link"):
        assert candidate in runner.calls[0]["prompt"]


@pytest.mark.parametrize("answer", ["Invented", "—", "…"])
def test_a_title_no_candidate_holds_is_refused(answer: str) -> None:
    title, error = choose_title(Calls(FakeRunner({"title": answer})), ("A post",), "a link")

    assert title == "a link"
    assert error is not None and "no candidate" in error


@pytest.mark.parametrize("answer", ["overloaded", {"title": "  "}, {}])
def test_a_title_call_without_an_answer_falls_back_to_the_link(
    answer: dict[str, Any] | str,
) -> None:
    title, error = choose_title(Calls(FakeRunner(answer)), ("A post",), "a link")

    assert title == "a link"
    assert error is not None


def test_without_a_candidate_the_link_is_the_title_and_no_call_is_made() -> None:
    assert choose_title(Calls(FakeRunner()), (), "a link") == ("a link", None)


# Article or wall


def test_an_article_is_shown_by_a_passage_the_text_holds() -> None:
    runner = FakeRunner(article("rewritten in Gleam, and the old one was retired in March."))

    verdict = judge_article(Calls(runner), "A post", TEXT, lambda: pytest.fail("no second look"))

    assert verdict == Article(
        True, "rewritten in Gleam, and the old one was retired in March.", "prose on the subject"
    )
    assert TEXT in runner.calls[0]["prompt"]


def test_a_wall_stands_only_after_a_second_look_with_the_guide() -> None:
    runner = FakeRunner(WALL, WALL)

    verdict = judge_article(Calls(runner), "A post", TEXT, lambda: GUIDE)

    assert verdict == Article(False, None, "only a sign-in prompt")
    assert GUIDE.summary not in runner.calls[0]["prompt"]
    assert GUIDE.summary in runner.calls[1]["prompt"]
    assert TEXT in runner.calls[1]["prompt"]


def test_a_second_look_that_finds_the_body_overturns_the_wall() -> None:
    verdict = judge_article(Calls(FakeRunner(WALL, article())), "A post", TEXT, lambda: GUIDE)

    assert isinstance(verdict, Article) and verdict.is_article


@pytest.mark.parametrize("quote", ["A passage the text does not hold at all.", "", "Log in"])
def test_a_wall_is_not_overturned_by_a_second_look_that_shows_no_passage(quote: str) -> None:
    runner = FakeRunner(WALL, article(quote))

    verdict = judge_article(Calls(runner), "A post", TEXT, lambda: GUIDE)

    assert isinstance(verdict, Article) and not verdict.is_article


@pytest.mark.parametrize("quote", ["A passage the text does not hold at all.", "", "Log in"])
def test_an_article_shown_by_no_passage_gets_a_second_look(quote: str) -> None:
    runner = FakeRunner(article(quote), WALL)

    verdict = judge_article(Calls(runner), "A post", TEXT, lambda: GUIDE)

    assert isinstance(verdict, Article) and not verdict.is_article


def test_an_article_twice_is_kept_though_no_passage_shows_it() -> None:
    # Dropping a readable source costs more than keeping a doubtful one.
    runner = FakeRunner(article("not there"), article("not there either"))

    verdict = judge_article(Calls(runner), "A post", TEXT, lambda: GUIDE)

    assert verdict == Article(True, None, "prose on the subject")


def test_an_empty_text_is_a_wall_without_asking() -> None:
    verdict = judge_article(Calls(FakeRunner()), "A post", " \n", lambda: GUIDE)

    assert verdict == Article(False, None, "NotebookLM extracted no text")


@pytest.mark.parametrize(
    "answers", [("overloaded",), (WALL, "overloaded"), ({"verdict": "maybe"},), ({},)]
)
def test_a_judgment_that_failed_is_no_verdict(answers: tuple[dict[str, Any] | str, ...]) -> None:
    verdict = judge_article(Calls(FakeRunner(*answers)), "A post", TEXT, lambda: GUIDE)

    assert isinstance(verdict, str)


# The summary and the topics


def test_a_description_is_the_guide_in_the_languages_the_vault_keeps() -> None:
    answer = {
        "summary": " Gleam で書き直した\nスケジューラの話。",
        "topics": ["Gleam", " scheduler "],
    }
    runner = FakeRunner(answer)

    described = describe(Calls(runner), "A post", GUIDE)

    assert described == Description("Gleam で書き直した スケジューラの話。", ("Gleam", "scheduler"))
    assert GUIDE.summary in runner.calls[0]["prompt"]
    assert "スケジューラ" in runner.calls[0]["prompt"]


@pytest.mark.parametrize(
    "answer",
    [
        "overloaded",
        {},
        {"summary": "", "topics": ["Gleam"]},
        {"summary": "要約。", "topics": []},
        {"summary": "An English summary.", "topics": ["Gleam"]},
        {"summary": "要約。", "topics": ["スケジューラ"]},
    ],
)
def test_a_description_that_is_not_one_is_an_error(answer: dict[str, Any] | str) -> None:
    assert isinstance(describe(Calls(FakeRunner(answer)), "A post", GUIDE), str)


def test_a_guide_with_nothing_in_it_is_not_described() -> None:
    assert isinstance(describe(Calls(FakeRunner()), "A post", Guide("", ())), str)
