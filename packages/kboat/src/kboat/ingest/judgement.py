"""The judgments an ingest alone asks a model for: a source's title, and its description.

Whether a notebook holds the article is `kboat.judgement`'s, as is how each call is made.
What code can check about an answer it checks here: a title is one the page gave, and a
description is in the languages the vault keeps.
"""

import re
from dataclasses import dataclass
from typing import Any

from kboat.ingest.pdf import PdfHead
from kboat.judgement import STRING, UNTRUSTED, Calls, answer_schema, one_line, squeezed
from kboat.nblm import Guide

# A shorter metadata title, such as an author's name, can stand on a first page as well.
_MIN_TITLE = 12

_TITLE = (
    """You pick the title under which a web page is filed in a reading list.

You are given the titles the page gives itself and the text of the link it was saved by.
Answer with the article's own title, in its own language and wording:

- Copy it from one of the candidates. You may leave out a site, section or author name \
joined to it, and change nothing else.
- Where several candidates name the article, take the fullest.
- Where the page's titles name a sign-in page, an error or a bot check rather than an \
article, copy the link text.
"""
    + UNTRUSTED
)

_PDF_TITLE = (
    """You pick the title under which a PDF is filed in a reading list.

You are given the title its metadata gives, which is often missing or a file's name, the \
text of its first page, and the text of the link it was saved by. Answer with the \
document's own title, whole and in its own language and wording, with any subtitle. The \
page's text may break the title over lines or run its words together: write it as a reader \
would. Change nothing else. Where neither the metadata nor the page names the document, \
copy the link text.
"""
    + UNTRUSTED
)

_DESCRIBE = (
    """You put NotebookLM's account of an article into the languages a vault keeps.

- `summary`: one or two sentences in Japanese, in plain 常体 style, at most 150 characters.
  - State what the article says or shows. Do not open with この記事は or close with \
を解説している: the reader knows it is an article.
  - Translate the account where it is in another language, and keep its lead where it runs long.
  - Write the names of products, companies, people and technologies, and acronyms, as they \
are spelled in English, even where the account spells them in katakana.
  - No Markdown.
- `topics`: the account's keywords, every one in English. Translate each one that is in \
another language. Add none.

Work from the account alone: this fixes its language and length, and adds nothing to it.
"""
    + UNTRUSTED
)


_TITLE_SCHEMA = answer_schema(title=STRING)
_DESCRIBE_SCHEMA = answer_schema(summary=STRING, topics={"type": "array", "items": STRING})


@dataclass(frozen=True)
class Description:
    """A source note's `summary` and `topics`."""

    summary: str
    topics: tuple[str, ...]


def choose_title(
    calls: Calls, candidates: tuple[str, ...], link_text: str
) -> tuple[str, str | None]:
    """The article's title, and why it is only the link's text where the choice failed."""
    if not candidates:
        return link_text, None
    offered = [*candidates, link_text]
    listed = "\n".join(f"<page_title>{c}</page_title>" for c in candidates)
    got = calls.ask(
        "title",
        system_prompt=_TITLE,
        prompt=f"{listed}\n<link_text>{link_text}</link_text>",
        schema=_TITLE_SCHEMA,
    )
    return _held_title(calls, got, offered, link_text)


def choose_pdf_title(calls: Calls, head: PdfHead, link_text: str) -> tuple[str, str | None]:
    """A PDF's title, and why it is only the link's text where the choice failed.

    A metadata title its first page shows is the document's own, and needs no call.
    """
    letters = squeezed(head.title)
    if len(letters) >= _MIN_TITLE and letters in squeezed(head.first_page):
        return head.title, None
    if not letters and not head.first_page:
        return link_text, "the PDF gives no title and no text"
    got = calls.ask(
        "pdf_title",
        system_prompt=_PDF_TITLE,
        prompt=f"<metadata_title>{head.title}</metadata_title>\n"
        f"<first_page>\n{head.first_page}\n</first_page>\n<link_text>{link_text}</link_text>",
        schema=_TITLE_SCHEMA,
    )
    return _held_title(calls, got, [head.title, head.first_page, link_text], link_text)


def _held_title(
    calls: Calls, got: dict[str, Any] | str, offered: list[str], link_text: str
) -> tuple[str, str | None]:
    """The title a call gave, where one of the texts it was `offered` holds it."""
    if isinstance(got, str):
        return link_text, got
    title = one_line(got.get("title"))
    if not title:
        return link_text, calls.refused(["the answer holds no title"])
    letters = squeezed(title)
    if not letters or not any(letters in squeezed(c) for c in offered):
        return link_text, calls.refused([f"no candidate holds the title the model gave: {title}"])
    return title, None


# The kana letters, which tell Japanese from Chinese: that has ideographs too, and can hold
# the `・` of the katakana block.
_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
_KANA_OR_IDEOGRAPH = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def describe(calls: Calls, title: str, guide: Guide) -> Description | str:
    """The note's `summary` and `topics` from NotebookLM's guide, or why there are none."""
    if not guide.summary.strip() or not guide.keywords:
        return "NotebookLM's guide is empty"
    keywords = "\n".join(f"- {k}" for k in guide.keywords)
    got = calls.ask(
        "describe",
        system_prompt=_DESCRIBE,
        prompt=f"<title>{title}</title>\n<account>\n{guide.summary}\n</account>\n"
        f"<keywords>\n{keywords}\n</keywords>",
        schema=_DESCRIBE_SCHEMA,
    )
    if isinstance(got, str):
        return got
    summary = one_line(got.get("summary"))
    raw = got.get("topics")
    topics = tuple(t for item in raw if (t := one_line(item))) if isinstance(raw, list) else ()
    if not _KANA.search(summary):
        return calls.refused([f"the summary is not in Japanese: {summary!r}"])
    if not topics or any(_KANA_OR_IDEOGRAPH.search(t) for t in topics):
        return calls.refused([f"the topics are not in English: {list(topics)!r}"])
    return Description(summary, topics)
