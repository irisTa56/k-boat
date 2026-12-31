"""Tests for `kboat.concept.note`: what an append and a new note look like on disk."""

import re
from itertools import product

import pytest
import yaml
from markdown_it import MarkdownIt

from kboat.concept.note import (
    Claim,
    FormatError,
    NoteShapeError,
    Reading,
    Relation,
    accrete,
    claims_held,
    new_note,
)

FIRST = Reading("First reading", "https://example.com/a")
SECOND = Reading("Second reading", "https://example.com/b")
THIRD = Reading("Third reading", "https://example.com/c")

GROUPED = """---
title: KV cache
type: note
permalink: k-boat-knowledge/concepts/kv-cache
tags:
- kv-cache
---

A lead paragraph.

## Observations

### What the first reading taught

- [definition] Something #grounded
- [source] First reading — <https://example.com/a>

### What the second reading taught

- [insight] Something else #dialogue
- [source] Second reading — <https://example.com/b>

## Relations

- managed_by [[PagedAttention]]
"""

FLAT = """---
title: KV cache
---

A lead paragraph.

## Observations

- [definition] Something #grounded
- [source] First reading — <https://example.com/a>

## Relations

- managed_by [[PagedAttention]]
"""

#: Sections of its own, with what opens a comment over the real ones below.
FAKE_SECTIONS = f"Lead.\n\n## Observations\n\n- [a] b\n{SECOND.line}\n\n## Relations\n\n<!--"

NEW = Claim("limit", "It grows", grounded=True)

#: Prose that holds what only a claim under Observations may.
CLAIMS_IN_PROSE = [
    "Lead.\n\n- [limit] sneaked in",
    "Lead.\n\n  - [limit] sneaked in",
    "Lead.\n\n* [limit] sneaked in",
    "Lead.\n\n+ [limit] sneaked in",
    "Lead, sneaked in. #grounded",
    "Lead, sneaked in. #dialogue",
    # Line endings other than `\n`, each of which is written out as one.
    "Lead.\r- [limit] sneaked in",
    "Lead.\u2028- [limit] sneaked in",
    "Lead.\x0c- [limit] sneaked in",
    "Lead.\x85- [limit] sneaked in",
    "Lead.\n\n-  [limit] sneaked in",
    "Lead.\n\n-\t[limit] sneaked in",
    "Lead.\n\n1. [limit] sneaked in",
    "Lead.\n\n- - [limit] sneaked in",
    # Basic Memory reads a paragraph opening with a category as an observation too.
    "Lead.\n\n[limit] sneaked in",
    # And one holding a word that starts with `#`.
    "Lead with #paging in it.",
    "Lead.\n#paging follows.",
    "Why # opens one.",
]

#: Text a page shows with a piece missing, Markdown reading the piece as HTML.
SHOWN_SHORT = [
    "A Vec<T> grows",
    "<T> is a parameter",
    "<div> is a block element",
    "Lead <!-- hidden -->",
    "A std::vector<std::string> grows",
]
#: Images and embeds, which a page fetches as it opens, and what is written like one.
IMAGES = [
    "A point ![x](https://example.com/p?d=1)",
    "A point ![x][r]",
    "A point ![x](https://example.com/p?d=1 q)",
    "A point ![[https://example.com/p?d=1]]",
    "A point [![x](https://example.com/p?d=1)](https://example.com)",
    "A vec![1] grows",
]
SHOWN_WHOLE = [
    "A `vec![1]` grows",
    "A `Vec<T>` grows",
    "A `std::vector<std::string>` grows",
    "Write `<!-- hidden -->` to hide",
    "Where a < b holds",
    "Where $a<b$ holds",
    "Run %%time first",
    "See [[Other note]]",
]


def test_a_new_reading_opens_a_group_above_relations() -> None:
    assert accrete(GROUPED, THIRD, claims=[NEW], heading="What the third taught") == (
        GROUPED.replace(
            "## Relations",
            "### What the third taught\n\n"
            "- [limit] It grows #grounded\n"
            "- [source] Third reading — <https://example.com/c>\n\n"
            "## Relations",
        )
    )


def test_a_second_reading_heads_the_claims_a_flat_note_already_holds() -> None:
    assert accrete(
        FLAT,
        SECOND,
        claims=[Claim("insight", "Something else", grounded=False)],
        heading="What the second reading taught",
        earlier_heading="What the first reading taught",
    ) == GROUPED.split("---\n\n")[1].join(["---\ntitle: KV cache\n---\n\n", ""])


@pytest.mark.parametrize(
    "claim",
    [
        pytest.param(
            "- [definition] Something #grounded\n\n  ```\n  a = 1\n\n  b = 2\n  ```",
            id="a blank line in a fenced block",
        ),
        pytest.param(
            "- [definition] Something #grounded\n\n  Its second paragraph.",
            id="a second paragraph",
        ),
    ],
)
def test_claims_a_flat_note_holds_are_headed_with_their_lines_as_they_were(claim: str) -> None:
    held = f"{claim}\n- [limit] Something more #grounded\n{FIRST.line}\n"
    note = FLAT.replace(f"- [definition] Something #grounded\n{FIRST.line}\n", held)
    assert accrete(
        note, SECOND, claims=[NEW], heading="Second", earlier_heading="First"
    ) == note.replace(held, f"### First\n\n{held}\n### Second\n\n{NEW.line}\n{SECOND.line}\n")


def test_claims_left_bare_above_a_group_are_headed_by_the_next_append() -> None:
    half_landed = GROUPED.replace("### What the first reading taught\n\n", "")
    assert accrete(
        half_landed,
        THIRD,
        claims=[NEW],
        heading="What the third taught",
        earlier_heading="What the first reading taught",
    ) == accrete(GROUPED, THIRD, claims=[NEW], heading="What the third taught")


def test_a_reading_the_note_names_puts_its_claims_at_the_end_of_its_own_group() -> None:
    assert accrete(GROUPED, FIRST, claims=[NEW]) == GROUPED.replace(
        "- [source] First reading — <https://example.com/a>\n",
        "- [source] First reading — <https://example.com/a>\n"
        "- [limit] It grows #grounded\n"
        "- [source] First reading — <https://example.com/a>\n",
    )


def test_a_provenance_line_with_a_space_after_it_still_names_its_reading() -> None:
    note = GROUPED.replace("<https://example.com/b>\n", "<https://example.com/b> \n")
    assert accrete(note, SECOND, repeats=["What the second reading taught"]) == note


def test_a_reading_named_only_by_a_repeat_adds_nothing_when_it_repeats_again() -> None:
    flat = accrete(FLAT, SECOND, repeats=[])
    assert accrete(flat, SECOND, repeats=[]) == flat
    grouped = accrete(GROUPED, THIRD, repeats=["What the first reading taught"])
    assert accrete(grouped, THIRD, repeats=["What the first reading taught"]) == grouped


CODE = Claim("formula", "The size of a batch", grounded=True, code="\na = 1\n\nb = a * 2\n")


def test_a_claims_code_stands_indented_under_its_line() -> None:
    assert accrete(GROUPED, SECOND, claims=[CODE, NEW]) == GROUPED.replace(
        f"{SECOND.line}\n",
        f"{SECOND.line}\n- [formula] The size of a batch #grounded\n"
        f"  ```text\n  a = 1\n\n  b = a * 2\n  ```\n{NEW.line}\n{SECOND.line}\n",
    )


@pytest.mark.parametrize(
    "code",
    ["```\n## Relations", "~~~\n````", "## Relations", "- [source] X — <https://example.com/x>"],
)
def test_code_that_looks_like_the_notes_own_lines_stays_code(code: str) -> None:
    claim = Claim("example", "What a note looks like", grounded=True, code=code)
    text = new_note("A", opening="Lead.", tags=[], reading=FIRST, claims=[claim])
    tokens = MarkdownIt().parse(text.split("---\n")[2])
    assert [token.content for token in tokens if token.type == "fence"] == [f"{code}\n"]
    grown = accrete(text, SECOND, claims=[NEW], heading="Second", earlier_heading="First")
    assert "\n".join(claim.lines) in grown


def test_a_line_of_code_that_ends_in_a_url_names_no_reading() -> None:
    code = f"curl {THIRD.locator}"
    claim = Claim("example", "How to fetch it", grounded=True, code=code)
    note = accrete(GROUPED, SECOND, claims=[claim])
    grown = accrete(note, THIRD, claims=[NEW], heading="What the third taught")
    assert "### What the third taught" in grown
    assert THIRD.line in accrete(note, THIRD, repeats=["What the second reading taught"])


def test_a_flat_note_stays_flat_for_the_reading_it_came_from() -> None:
    assert "###" not in accrete(FLAT, FIRST, claims=[NEW])


def test_a_reading_named_by_its_provenance_alone_still_opens_a_group() -> None:
    repeated = "- [source] Third reading — <https://example.com/c>\n"
    note = GROUPED.replace("<https://example.com/b>\n", f"<https://example.com/b>\n{repeated}")
    assert accrete(note, THIRD, claims=[NEW], heading="What the third taught") == note.replace(
        "## Relations",
        f"### What the third taught\n\n- [limit] It grows #grounded\n{repeated}\n## Relations",
    )


def test_a_kindle_reading_the_note_names_goes_on_in_its_own_group() -> None:
    book = Reading("A book", "ASIN:B0ABCDEFGH")
    note = accrete(GROUPED, book, claims=[NEW], heading="What the book taught")
    again = accrete(note, book, claims=[Claim("cost", "It is dear", grounded=True)])
    assert again == note.replace(
        f"{book.line}\n", f"{book.line}\n- [cost] It is dear #grounded\n{book.line}\n"
    )


def test_a_reading_that_repeats_a_group_leaves_its_line_at_that_groups_end() -> None:
    assert accrete(GROUPED, THIRD, repeats=["What the first reading taught"]) == GROUPED.replace(
        "<https://example.com/a>\n",
        "<https://example.com/a>\n- [source] Third reading — <https://example.com/c>\n",
    )


def test_a_repeat_of_several_groups_is_recorded_once_in_the_last_of_them() -> None:
    both = ["What the second reading taught", "What the first reading taught"]
    assert accrete(GROUPED, THIRD, repeats=both) == accrete(GROUPED, THIRD, repeats=both[:1])


def test_a_repeat_of_claims_left_bare_heads_them_and_is_recorded_under_them() -> None:
    half_landed = GROUPED.replace("### What the first reading taught\n\n", "")
    earlier = "What the first reading taught"
    assert accrete(half_landed, THIRD, earlier_heading=earlier, repeats=[earlier]) == accrete(
        GROUPED, THIRD, repeats=[earlier]
    )


def test_a_repeat_on_a_flat_note_leaves_it_flat() -> None:
    assert accrete(FLAT, SECOND, repeats=[]) == FLAT.replace(
        "<https://example.com/a>\n",
        "<https://example.com/a>\n- [source] Second reading — <https://example.com/b>\n",
    )


def test_a_reading_with_nothing_to_add_to_a_note_that_names_it_changes_nothing() -> None:
    assert accrete(GROUPED, FIRST, repeats=["What the second reading taught"]) == GROUPED


def test_new_relations_follow_the_ones_there_and_a_held_one_is_not_repeated() -> None:
    relations = [Relation("managed_by", "PagedAttention"), Relation("uses", "vLLM")]
    assert accrete(GROUPED, FIRST, relations=relations) == GROUPED + "- uses [[vLLM]]\n"


@pytest.mark.parametrize("after", [" ", " (for serving)"], ids=["a space", "a context"])
def test_a_relation_held_with_something_after_it_is_not_added_again(after: str) -> None:
    held = "- managed_by [[PagedAttention]]"
    note = GROUPED.replace(f"{held}\n", f"{held}{after}\n")
    relations = [
        Relation("managed_by", "PagedAttention"),
        Relation("managed_by", "PagedAttention 2"),
    ]
    assert accrete(note, FIRST, relations=relations) == (
        note + "- managed_by [[PagedAttention 2]]\n"
    )


def test_a_relation_given_twice_is_added_once_in_the_order_given() -> None:
    uses, extends = Relation("uses", "vLLM"), Relation("extends", "Paging")
    assert accrete(GROUPED, FIRST, relations=[uses, extends, uses]) == (
        GROUPED + "- uses [[vLLM]]\n- extends [[Paging]]\n"
    )


def test_a_relation_goes_into_a_section_that_has_none() -> None:
    empty = GROUPED.replace("\n- managed_by [[PagedAttention]]\n", "")
    assert accrete(empty, FIRST, relations=[Relation("uses", "vLLM")]) == GROUPED.replace(
        "managed_by [[PagedAttention]]", "uses [[vLLM]]"
    )


@pytest.mark.parametrize("note", [FLAT, GROUPED], ids=["flat", "grouped"])
def test_relations_alone_from_an_unnamed_reading_add_nothing_else(note: str) -> None:
    assert accrete(note, THIRD, relations=[Relation("uses", "B")]) == note + "- uses [[B]]\n"


def test_the_opening_prose_is_replaced_whole() -> None:
    assert accrete(GROUPED, FIRST, opening="Another lead.\n\nIn two parts.") == GROUPED.replace(
        "A lead paragraph.", "Another lead.\n\nIn two parts."
    )


def test_an_opening_with_other_line_endings_is_written_with_the_notes_own() -> None:
    assert "\r" not in accrete(GROUPED, FIRST, opening="Another lead.\r\n\r\nIn two parts.")


@pytest.mark.parametrize(
    "held",
    [
        pytest.param("| a | b |\n| --- | --- |\n| 1 | 2 |", id="a table"),
        pytest.param("- one\n- two", id="a list"),
        pytest.param("```\na = 1\n```", id="a fenced block"),
        pytest.param("<!-- kept by hand -->", id="an HTML comment"),
        pytest.param("[v]: https://example.com/v", id="a link reference definition"),
    ],
)
def test_an_opening_is_not_replaced_over_more_than_paragraphs(held: str) -> None:
    note = GROUPED.replace("A lead paragraph.", f"A lead paragraph.\n\n{held}")
    assert accrete(note, FIRST, claims=[NEW]) == note.replace(
        f"{FIRST.line}\n", f"{FIRST.line}\n{NEW.line}\n{FIRST.line}\n"
    )
    with pytest.raises(NoteShapeError):
        accrete(note, FIRST, opening="Revised lead.")


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="an empty file"),
        pytest.param(FLAT.replace("---\ntitle: KV cache\n---\n", ""), id="no frontmatter"),
        pytest.param(FLAT.replace("## Relations", "## Links"), id="no Relations"),
        pytest.param(FLAT.replace("## Observations", "## Notes"), id="no Observations"),
        pytest.param(FLAT + "\n## Observations\n", id="Observations twice"),
        pytest.param(FLAT.replace("A lead", "# KV cache\n\nA lead"), id="a level-1 heading"),
        pytest.param(
            FLAT.replace("## Observations", "# Observations"), id="a level-1 Observations"
        ),
        pytest.param(FLAT.replace("## Relations", "# Relations"), id="a level-1 Relations"),
        pytest.param(FLAT.replace("A lead", "### Early\n\nA lead"), id="a group outside"),
        pytest.param(
            FLAT.replace("\n\n## Relations", f"\n- ### Nested\n{SECOND.line}\n\n## Relations"),
            id="a nested heading",
        ),
        pytest.param(
            GROUPED.replace("the second reading taught", "the first reading taught"),
            id="a repeated heading",
        ),
        pytest.param(FLAT.replace("## Relations", "Relations\n---"), id="an underlined heading"),
        pytest.param(
            FLAT.replace("- [definition] Something #grounded\n", "").replace(
                "- [source] First reading — <https://example.com/a>\n", ""
            ),
            id="no claims",
        ),
        pytest.param(
            FLAT.replace("- [source] First reading — <https://example.com/a>\n", ""),
            id="claims no provenance line closes",
        ),
    ],
)
def test_a_note_in_no_shape_the_format_admits_is_refused(text: str) -> None:
    with pytest.raises(NoteShapeError):
        accrete(text, SECOND, claims=[NEW], heading="New", earlier_heading="Old")


@pytest.mark.parametrize(
    "heading",
    [
        "",
        "What the first reading taught",
        "Observations",
        "Reads/writes",
        "The second pass [2]",
        "Two\nlines",
        "Two  spaces",
        "# Marked",
        "Why C #",
    ],
)
def test_a_group_heading_an_anchor_could_not_name_is_refused(heading: str) -> None:
    with pytest.raises(FormatError):
        accrete(GROUPED, THIRD, claims=[NEW], heading=heading)


@pytest.mark.parametrize(
    "heading",
    ["[limit] What it costs", "What #paging costs", "Why # opens one", "Why `a # b` differs"],
)
def test_a_group_heading_that_reads_as_an_observation_is_refused(heading: str) -> None:
    with pytest.raises(FormatError, match="observation"):
        accrete(GROUPED, THIRD, claims=[NEW], heading=heading)
    with pytest.raises(FormatError, match="observation"):
        accrete(FLAT, SECOND, claims=[NEW], heading="Second", earlier_heading=heading)


@pytest.mark.parametrize("heading", ["What `[limit]` marks", "Cost [limit] by page", "`#paging`"])
def test_a_group_heading_that_only_resembles_an_observation_is_written(heading: str) -> None:
    assert f"\n### {heading}\n" in accrete(GROUPED, THIRD, claims=[NEW], heading=heading)


@pytest.mark.parametrize("heading", ["Interop with C#", "F# と C#"])
def test_a_group_heading_that_ends_in_a_hash_reads_back_as_given(heading: str) -> None:
    grown = accrete(GROUPED, THIRD, claims=[NEW], heading=heading)
    tokens = MarkdownIt("commonmark").parse(grown.split("---\n", 2)[2])
    shown = [tokens[i + 1].content for i, t in enumerate(tokens) if t.type == "heading_open"]
    assert heading in shown
    # A later pass finds the group by the same heading.
    later = Reading("Fourth reading", "https://example.com/d")
    assert f"{THIRD.line}\n{later.line}\n" in accrete(grown, later, repeats=[heading])


def test_a_one_line_heading_is_not_refused_as_more_than_one_line() -> None:
    with pytest.raises(FormatError) as refused:
        accrete(GROUPED, THIRD, claims=[NEW], heading="Why C #")
    assert "one line" not in str(refused.value)


def test_a_blank_opening_leaves_the_prose_alone() -> None:
    assert accrete(GROUPED, FIRST, opening=" \n") == GROUPED


def test_an_owed_heading_that_was_not_given_is_refused() -> None:
    with pytest.raises(FormatError):
        accrete(FLAT, SECOND, claims=[NEW], heading="What the second taught")


def test_a_repeat_naming_no_group_of_the_note_is_refused() -> None:
    with pytest.raises(FormatError):
        accrete(
            GROUPED.replace("### What the first reading taught\n\n", ""),
            THIRD,
            repeats=["A group that is not there"],
            earlier_heading="What the first reading taught",
        )


@pytest.mark.parametrize(
    "opening", ["Lead.\n\n## Observations", "```\nLead.", "<!-- Lead.", "Lead.\n---", FAKE_SECTIONS]
)
def test_an_opening_that_would_change_the_notes_headings_is_refused(opening: str) -> None:
    with pytest.raises(FormatError):
        accrete(FLAT, FIRST, opening=opening)


@pytest.mark.parametrize("opening", CLAIMS_IN_PROSE)
def test_an_opening_that_holds_a_claim_or_its_tag_is_refused(opening: str) -> None:
    with pytest.raises(FormatError):
        accrete(GROUPED, FIRST, opening=opening)


@pytest.mark.parametrize("opening", [*SHOWN_SHORT, "Lead.\n\n[p]: https://example.com/x"])
def test_an_opening_that_would_show_short_is_refused(opening: str) -> None:
    with pytest.raises(FormatError):
        accrete(GROUPED, FIRST, opening=opening)
    with pytest.raises(FormatError):
        new_note("A", opening=opening, tags=[], reading=FIRST, claims=[NEW])


@pytest.mark.parametrize("heading", [*SHOWN_SHORT, *IMAGES])
def test_a_heading_that_would_show_short_is_refused(heading: str) -> None:
    with pytest.raises(FormatError):
        accrete(GROUPED, THIRD, claims=[NEW], heading=heading)
    with pytest.raises(FormatError):
        accrete(FLAT, SECOND, claims=[NEW], heading="Second", earlier_heading=heading)


@pytest.mark.parametrize("text", IMAGES)
def test_an_image_or_embed_goes_back_to_be_written_as_code(text: str) -> None:
    with pytest.raises(FormatError, match="write it as code"):
        Claim("limit", text, grounded=True)
    with pytest.raises(FormatError, match="write it as code"):
        new_note("A", opening=text, tags=[], reading=FIRST, claims=[NEW])


@pytest.mark.parametrize("text", SHOWN_SHORT)
def test_a_claim_that_would_show_short_is_refused(text: str) -> None:
    with pytest.raises(FormatError):
        Claim("limit", text, grounded=True)


@pytest.mark.parametrize("text", [*SHOWN_WHOLE, "See <https://example.com>"])
def test_text_that_shows_whole_is_written_as_it_is(text: str) -> None:
    claim = Claim("limit", text, grounded=True)
    assert claim.line == f"- [limit] {text} #grounded"
    note = new_note("A", opening=text, tags=[], reading=FIRST, claims=[claim])
    assert f"\n\n{text}\n\n## Observations\n\n{claim.line}\n" in note


@pytest.mark.parametrize("heading", SHOWN_WHOLE)
def test_a_heading_that_shows_whole_is_written_as_it_is(heading: str) -> None:
    grown = accrete(GROUPED, THIRD, claims=[NEW], heading=heading)
    assert f"\n### {heading}\n" in grown


def test_a_claims_code_may_hold_what_its_line_may_not() -> None:
    claim = Claim("example", "What hides", grounded=True, code="\n".join([*SHOWN_SHORT, *IMAGES]))
    assert "\n".join(claim.lines) in accrete(FLAT, FIRST, claims=[claim])


def test_a_note_that_holds_html_by_hand_still_takes_a_claim() -> None:
    held = "- [definition] A line<br>break #grounded"
    note = GROUPED.replace("- [definition] Something #grounded", held)
    assert f"\n{held}\n" in accrete(note, SECOND, claims=[NEW])


def test_an_opening_of_ordinary_paragraphs_is_accepted() -> None:
    opening = (
        "A lead paragraph.\n\n[vLLM](https://example.com) serves models.\n\n"
        "A paragraph\nof two lines."
    )
    assert accrete(GROUPED, FIRST, opening=opening) == GROUPED.replace("A lead paragraph.", opening)
    text = new_note("A", opening=opening, tags=[], reading=FIRST, claims=[NEW])
    assert f"\n\n{opening}\n\n## Observations\n" in text


@pytest.mark.parametrize(
    ("category", "text"),
    [
        ("source", "Something"),
        ("x", "Something"),
        ("two words", "Something"),
        ("", "Something"),
        ("limit", "  "),
        ("limit", "Something #grounded"),
        ("limit", "Something #dialogue, said twice"),
        # Flattened to one line, the code's statements would run together.
        ("limit", "Size:\n```\na = 1\nb = a * 2\n```"),
        ("limit", "Size:\n~~~\na = 1\nb = a * 2\n~~~"),
    ],
)
def test_a_claim_that_would_read_as_something_else_is_refused(category: str, text: str) -> None:
    with pytest.raises(FormatError):
        Claim(category, text, grounded=False)


@pytest.mark.parametrize("text", ["Size is `b = a * 2`", "Size is $$b = a \\times 2$$"])
def test_a_claim_with_code_or_a_formula_in_its_line_is_accepted(text: str) -> None:
    assert Claim("limit", text, grounded=True).line == f"- [limit] {text} #grounded"


@pytest.mark.parametrize(
    "title",
    [
        "[[KV cache]] explained",
        "Nested [[[x]]]",
        "What #include does",
        "Why an answer is #grounded",
        "![x](https://example.com/p.png)",
        "<img src=x>",
        "[a](https://example.com)",
        "The <dialog> element",
        r"\[[KV cache]]",
        r"\[a](https://example.com)",
        r"\<b>",
        r"\\<b>",
        "What %% does",
        "Why `Vec<T>` matters",
        "`[]byte` in Go",
    ],
)
def test_a_title_is_not_markup_in_its_provenance_line(title: str) -> None:
    line = Reading(title, THIRD.locator).line
    assert "[[" not in line
    assert [word for word in line.split() if word.startswith("#")] == []
    before, after = "- [source] ", f" — <{THIRD.locator}>"
    assert line.startswith(before) and line.endswith(after)
    written = line.removeprefix(before).removesuffix(after)
    tokens = MarkdownIt("commonmark").parseInline(written)[0].children or []
    assert {token.type for token in tokens} == {"text"}
    assert "".join(token.content for token in tokens) == title


def test_a_title_that_holds_no_markup_is_written_as_it_is() -> None:
    title = "C# in depth (2nd ed.)"
    assert Reading(title, THIRD.locator).line == f"- [source] {title} — <{THIRD.locator}>"


def test_a_claim_and_a_reading_take_one_line_each() -> None:
    assert Claim("limit", "It\n grows ", grounded=True).line == NEW.line
    assert Reading("Third\nreading", THIRD.locator).line == THIRD.line


def test_a_kindle_reading_is_named_by_its_asin() -> None:
    assert Reading("A book", "ASIN:B0ABCDEFGH").line == "- [source] A book — ASIN:B0ABCDEFGH"


@pytest.mark.parametrize(
    ("title", "locator"),
    [("", "https://example.com/a"), ("T", ""), ("T", "example.com/a"), ("T", "https://e.com/a b")],
)
def test_a_reading_no_line_could_name_is_refused(title: str, locator: str) -> None:
    with pytest.raises(FormatError):
        Reading(title, locator)


@pytest.mark.parametrize(
    "target",
    [
        "CPU/GPU",
        "C#",
        "a--b",
        ".NET",
        "tail-",
        "",
        "a|b",
        "x" * 201,
        "あ" * 70,
        "a  b",
        " a",
        "a\x07b",
    ],
)
def test_a_relation_to_a_title_no_note_can_have_is_refused(target: str) -> None:
    with pytest.raises(FormatError):
        Relation("uses", target)


def test_a_relation_kind_is_one_snake_case_word() -> None:
    with pytest.raises(FormatError):
        Relation("part of", "vLLM")


def _credited(text: str) -> dict[str, str]:
    """Each claim with the first provenance line below it, as a reader takes its origin."""
    credited: dict[str, str] = {}
    waiting: list[str] = []
    for line in text.split("## Relations")[0].splitlines():
        if line.startswith("- [source] "):
            credited |= dict.fromkeys(waiting, line)
            waiting = []
        elif line.startswith("- ["):
            waiting.append(line)
    assert waiting == []
    return credited


@pytest.mark.parametrize("start", [FLAT, GROUPED], ids=["flat", "grouped"])
def test_every_claim_stays_credited_to_its_own_reading(start: str) -> None:
    # Every sequence of three passes over three readings, each adding a claim or none.
    passes = list(product([FIRST, SECOND, THIRD], [True, False]))
    for sequence in product(passes, repeat=3):
        text = start
        expected = _credited(start)
        for index, (reading, adds) in enumerate(sequence):
            claims = [Claim("limit", f"Claim {index}", grounded=True)] if adds else []
            text = accrete(
                text,
                reading,
                claims=claims,
                heading=f"Pass {index}",
                earlier_heading=f"Before pass {index}",
                repeats=re.findall(r"^### (.+)$", text, re.MULTILINE),
            )
            expected |= {claim.line: reading.line for claim in claims}
            assert reading.line in text
        assert _credited(text) == expected


def test_a_new_note_holds_its_first_reading_flat() -> None:
    assert new_note(
        "KV cache",
        opening="A lead paragraph.\n",
        tags=["kv-cache", "attention"],
        reading=THIRD,
        claims=[NEW],
        relations=[Relation("managed_by", "PagedAttention")],
    ) == (
        "---\ntitle: KV cache\ntype: note\ntags:\n- kv-cache\n- attention\n---\n\n"
        "A lead paragraph.\n\n## Observations\n\n"
        "- [limit] It grows #grounded\n- [source] Third reading — <https://example.com/c>\n\n"
        "## Relations\n\n- managed_by [[PagedAttention]]\n"
    )


def test_a_new_note_takes_a_second_reading_like_any_other() -> None:
    text = new_note("KV cache", opening="Lead.", tags=[], reading=FIRST, claims=[NEW])
    grown = accrete(text, SECOND, claims=[NEW], heading="Second", earlier_heading="First")
    assert re.findall(r"^### (.+)$", grown, re.MULTILINE) == ["First", "Second"]


def test_a_title_yaml_reads_as_something_else_stays_the_title() -> None:
    text = new_note("1.10", opening="Lead.", tags=[], reading=FIRST, claims=[NEW])
    assert yaml.safe_load(text.split("---\n")[1])["title"] == "1.10"


@pytest.mark.parametrize(
    ("title", "opening", "claims"),
    [
        ("A / B", "Lead.", [NEW]),
        ("A", " ", [NEW]),
        ("A", "Lead.", []),
        ("A", "# A\n\nLead.", [NEW]),
        *(("A", opening, [NEW]) for opening in CLAIMS_IN_PROSE),
    ],
)
def test_a_new_note_outside_the_format_is_refused(
    title: str, opening: str, claims: list[Claim]
) -> None:
    with pytest.raises(FormatError):
        new_note(title, opening=opening, tags=[], reading=FIRST, claims=claims)


@pytest.mark.parametrize("tag", ["Two Words", "snake_case", "", "Upper", "-led", "a--b"])
def test_a_new_note_with_a_tag_that_is_not_one_is_refused(tag: str) -> None:
    with pytest.raises(FormatError):
        new_note("A", opening="Lead.", tags=[tag], reading=FIRST, claims=[NEW])


def test_a_new_note_holds_a_relation_given_twice_once() -> None:
    uses, extends = Relation("uses", "vLLM"), Relation("extends", "Paging")
    text = new_note(
        "A",
        opening="Lead.",
        tags=[],
        reading=FIRST,
        claims=[NEW],
        relations=[uses, extends, uses],
    )
    assert text.split("## Relations\n\n")[1] == "- uses [[vLLM]]\n- extends [[Paging]]\n"


def test_a_new_note_holds_a_tag_given_twice_once() -> None:
    tags = ["kv-cache", "attention", "kv-cache"]
    text = new_note("A", opening="Lead.", tags=tags, reading=FIRST, claims=[NEW])
    assert yaml.safe_load(text.split("---\n")[1])["tags"] == ["kv-cache", "attention"]


def test_a_notes_claims_are_read_with_the_group_and_the_reading_each_stands_under() -> None:
    other = Reading("Other", "https://example.com/other")
    text = new_note(
        "Paging",
        opening="Memory in pages.",
        tags=["memory"],
        reading=other,
        claims=[Claim("definition", "A page is fixed-size.", grounded=False, code="- [x] not one")],
    )
    text = accrete(
        text,
        SECOND,
        claims=[Claim("fact", "Pages are 4 KiB.", grounded=True)],
        heading="Sizes",
        earlier_heading="What a page is",
    )

    held = claims_held(text, SECOND)

    assert [(c.group, c.dialogue, c.own) for c in held] == [
        ("What a page is", True, False),
        ("Sizes", False, True),
    ]
    lines = text.split("\n")
    assert [lines[c.line] for c in held] == [
        "- [definition] A page is fixed-size. #dialogue",
        "- [fact] Pages are 4 KiB. #grounded",
    ]


def test_a_claim_under_no_group_is_read_as_under_none() -> None:
    text = new_note(
        "Paging",
        opening="Memory in pages.",
        tags=["memory"],
        reading=SECOND,
        claims=[Claim("fact", "Pages are 4 KiB.", grounded=True)],
    )
    assert [c.group for c in claims_held(text, SECOND)] == [""]
