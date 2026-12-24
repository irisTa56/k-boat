"""Behavior tests for what a model is asked about a source (`kboat.judgement`).

The model lies outside the system: a fake runner answers for it, and the tests check
what each call hands over and which answers it takes.
"""

import json
from typing import Any

import pytest

from kboat.judgement import Article, Calls, NotJudgedError, judge_article, judge_extraction
from kboat.nblm import Guide

from .fake_runner import FakeRunner

PROSE = "The scheduler was rewritten in Gleam, and the   old one was\nretired in March."
TEXT = f"Log in\nCookies\n{PROSE}\nRelated posts"
GUIDE = Guide("A scheduler rewritten in Gleam.", ("Gleam", "スケジューラ"))


def article(quote: str = "The scheduler was rewritten in Gleam") -> dict[str, Any]:
    return {"verdict": "article", "quote": quote, "reason": "prose on the subject"}


WALL = {"verdict": "wall", "quote": "", "reason": "only a sign-in prompt"}


def test_no_call_is_given_a_tool() -> None:
    runner = FakeRunner(WALL, article(), {"verdict": "readable", "reason": "prose"})
    calls = Calls(runner)

    judge_article(calls, "A", TEXT, lambda: GUIDE)
    judge_extraction(calls, "A", TEXT)

    assert len(runner.calls) == 3
    for call in runner.calls:
        assert call["web_fetch"] is False
        assert call["served"] is None


def test_every_call_is_on_record_with_its_session_model_and_outcome() -> None:
    calls = Calls(FakeRunner("overloaded", WALL, article()))

    judge_article(calls, "A", TEXT, lambda: GUIDE)
    judge_article(calls, "A", TEXT, lambda: GUIDE)

    assert [(c["purpose"], c["session_id"], c["error"]) for c in calls.records] == [
        ("article", "s-1", "overloaded"),
        ("article", "s-2", None),
        ("article_second_look", "s-3", None),
    ]
    assert {c["model"] for c in calls.records} == {"model-1"}


def test_an_answer_on_record_can_be_written_as_utf8_whatever_the_model_put_in_it() -> None:
    # json.loads hands back a lone surrogate for a "\\ud83d" escape, at any depth.
    answer = {"title": "A\ud83d", "topics": ["Gleam", "ok\ude00"], "nested": {"deep": ["\ud83d"]}}
    calls = Calls(FakeRunner(answer))

    calls.ask("title", system_prompt="s", prompt="p", schema={})

    log = json.dumps(calls.records, ensure_ascii=False)
    log.encode("utf-8")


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


# Without the quote, which may be a page's own words: the `answer` beside it holds that.
UNSHOWN = "the quote shows no passage of the text"


@pytest.mark.parametrize(
    ("answers", "refused"),
    [
        ((article("not there"), article()), [[UNSHOWN], None]),
        ((article("not there"), article("not there")), [[UNSHOWN], [UNSHOWN]]),
        ((article("not there"), "overloaded"), [[UNSHOWN], None]),
        # A wall is the model's own judgment, whichever look it comes from.
        ((WALL, article("not there")), [None, [UNSHOWN]]),
        ((WALL, article()), [None, None]),
        ((WALL, WALL), [None, None]),
    ],
)
def test_only_an_answer_whose_quote_the_text_lacks_is_on_record_as_refused(
    answers: tuple[dict[str, Any] | str, ...], refused: list[list[str] | None]
) -> None:
    calls = Calls(FakeRunner(*answers))

    judge_article(calls, "A post", TEXT, lambda: GUIDE)

    assert [c.get("refused") for c in calls.records] == refused


def test_an_empty_text_is_a_wall_without_asking() -> None:
    verdict = judge_article(Calls(FakeRunner()), "A post", " \n", lambda: GUIDE)

    assert verdict == Article(False, None, "NotebookLM extracted no text")


@pytest.mark.parametrize(
    "answers", [("overloaded",), (WALL, "overloaded"), ({"verdict": "maybe"},), ({},)]
)
def test_a_judgment_that_failed_is_no_verdict(answers: tuple[dict[str, Any] | str, ...]) -> None:
    verdict = judge_article(Calls(FakeRunner(*answers)), "A post", TEXT, lambda: GUIDE)

    assert isinstance(verdict, str)


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        ({"verdict": "maybe"}, ["not a verdict: 'maybe'"]),
        ({}, ["not a verdict: None"]),
        ("overloaded", None),
    ],
)
def test_an_answer_with_no_verdict_is_refused_and_a_failed_call_is_not(
    answer: dict[str, Any] | str, refused: list[str] | None
) -> None:
    calls = Calls(FakeRunner(answer, answer))

    judge_article(calls, "A post", TEXT, lambda: GUIDE)
    with pytest.raises(NotJudgedError):
        judge_extraction(calls, "A post", TEXT)

    assert [c.get("refused") for c in calls.records] == [refused, refused]


# The extraction of a PDF


def test_an_extraction_is_judged_from_all_through_the_text() -> None:
    runner = FakeRunner({"reason": "prose", "verdict": "readable"})
    text = "START" + "a" * 50_000 + "MIDDLE" + "b" * 50_000 + "END"

    assert judge_extraction(Calls(runner), "A", text) is None
    prompt = runner.calls[0]["prompt"]
    assert "START" in prompt and "MIDDLE" in prompt and "END" in prompt
    assert len(prompt) < 20_000


def test_a_garbled_extraction_says_what_showed_it() -> None:
    runner = FakeRunner({"reason": "mojibake throughout", "verdict": "garbled"})

    calls = Calls(runner)

    assert judge_extraction(calls, "A", "Ã©Ã¨") == "mojibake throughout"
    assert "refused" not in calls.records[0]


def test_an_empty_extraction_needs_no_call() -> None:
    runner = FakeRunner()

    assert judge_extraction(Calls(runner), "A", " \n") == "NotebookLM extracted no text"
    assert runner.calls == []


def test_an_extraction_that_was_not_judged_is_no_verdict() -> None:
    with pytest.raises(NotJudgedError, match="overloaded"):
        judge_extraction(Calls(FakeRunner("overloaded")), "A", "text")
