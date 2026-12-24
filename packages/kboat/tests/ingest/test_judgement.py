"""Behavior tests for the model calls an ingest alone makes (`kboat.ingest.judgement`).

The model lies outside the system: a fake runner answers for it, and the tests check
what each call hands over and which answers it takes.
"""

from typing import Any

import pytest

from kboat.ingest.judgement import Description, choose_pdf_title, choose_title, describe
from kboat.ingest.pdf import PdfHead
from kboat.judgement import Calls
from kboat.nblm import Guide

from ..fake_runner import FakeRunner

GUIDE = Guide("A scheduler rewritten in Gleam.", ("Gleam", "スケジューラ"))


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


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        ({"title": "Invented"}, ["no candidate holds the title the model gave: Invented"]),
        ({"title": "  "}, ["the answer holds no title"]),
        ({"title": "A post"}, None),
        ("overloaded", None),
    ],
)
def test_a_title_not_taken_is_on_record_as_refused(
    answer: dict[str, Any] | str, refused: list[str] | None
) -> None:
    calls = Calls(FakeRunner(answer, answer))

    choose_title(calls, ("A post",), "a link")
    choose_pdf_title(calls, PdfHead("", "A post\nA. Author"), "a link")

    assert [c.get("refused") for c in calls.records] == [refused, refused]


def test_without_a_candidate_the_link_is_the_title_and_no_call_is_made() -> None:
    assert choose_title(Calls(FakeRunner()), (), "a link") == ("a link", None)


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
        {"summary": "要約です。", "topics": []},
        {"summary": "An English summary.", "topics": ["Gleam"]},
        # Chinese: ideographs as Japanese has, but no kana.
        {"summary": "用 Gleam 重写的调度器。", "topics": ["Gleam"]},
        {"summary": "要約です。", "topics": ["スケジューラ"]},
        {"summary": "要約です。", "topics": ["調度"]},
    ],
)
def test_a_description_that_is_not_one_is_an_error(answer: dict[str, Any] | str) -> None:
    assert isinstance(describe(Calls(FakeRunner(answer)), "A post", GUIDE), str)


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        (
            {"summary": "An English summary.", "topics": ["Gleam"]},
            ["the summary is not in Japanese: 'An English summary.'"],
        ),
        (
            {"summary": "要約です。", "topics": ["スケジューラ"]},
            ["the topics are not in English: ['スケジューラ']"],
        ),
        ({"summary": "要約です。", "topics": ["Gleam"]}, None),
        # The middle dot sits in the katakana block, but Chinese uses it too.
        (
            {"summary": "史蒂夫・乔布斯的访谈。", "topics": ["Gleam"]},
            ["the summary is not in Japanese: '史蒂夫・乔布斯的访谈。'"],
        ),
        ({"summary": "スティーブ・ジョブズの談話。", "topics": ["Gleam"]}, None),
        ("overloaded", None),
    ],
)
def test_a_description_not_taken_is_on_record_as_refused(
    answer: dict[str, Any] | str, refused: list[str] | None
) -> None:
    calls = Calls(FakeRunner(answer))

    describe(calls, "A post", GUIDE)

    assert [c.get("refused") for c in calls.records] == [refused]


def test_a_guide_with_nothing_in_it_is_not_described() -> None:
    assert isinstance(describe(Calls(FakeRunner()), "A post", Guide("", ())), str)


# A PDF

FIRST_PAGE = "Proceedings 2026\nFearless Pipe-\nlines: A Survey\nA. Author\nAbstract. We survey."


def test_a_pdf_whose_first_page_shows_its_own_title_needs_no_call() -> None:
    runner = FakeRunner()

    got = choose_pdf_title(
        Calls(runner), PdfHead("Fearless Pipelines: A Survey", FIRST_PAGE), "link"
    )

    assert got == ("Fearless Pipelines: A Survey", None)
    assert runner.calls == []


@pytest.mark.parametrize("given", ["", "paper_final_v3.dvi", "A. Author"])
def test_a_pdf_that_names_itself_badly_has_its_title_read_off_the_page(given: str) -> None:
    runner = FakeRunner({"title": "Fearless Pipelines: A Survey"})

    got = choose_pdf_title(Calls(runner), PdfHead(given, FIRST_PAGE), "link")

    assert got == ("Fearless Pipelines: A Survey", None)
    assert FIRST_PAGE in runner.calls[0]["prompt"]


@pytest.mark.parametrize("answer", ["overloaded", {"title": "Another paper"}, {"title": ""}])
def test_a_pdf_title_no_source_holds_falls_back_to_the_link(answer: dict[str, Any] | str) -> None:
    title, error = choose_pdf_title(Calls(FakeRunner(answer)), PdfHead("", FIRST_PAGE), "link")

    assert title == "link"
    assert error


def test_a_pdf_with_no_words_is_named_by_its_link() -> None:
    runner = FakeRunner()

    title, error = choose_pdf_title(Calls(runner), PdfHead("", ""), "link")

    assert (title, runner.calls) == ("link", [])
    assert error
