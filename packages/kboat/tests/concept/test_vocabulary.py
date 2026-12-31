"""Tests for `kboat.concept.vocabulary`: reading the tag vocabulary note and adding to it."""

from datetime import date

import pytest

from kboat.concept.note import FormatError, NoteShapeError
from kboat.concept.vocabulary import add_tag, read_vocabulary

NOTE = """---
title: Tag vocabulary
type: guide
permalink: k-boat-knowledge/meta/tag-vocabulary
---

The canonical tag set.

- not, a-family

## Canonical tags

### Retrieval and RAG

- retrieval

### GPU and kernels

- gpu, cuda

## Folded tags (avoid -> use)

### Generic -> specific (use the more specific canonical)

| Avoid | Use | Note |
|---|---|---|
| inference | llm-inference | |
| memory | kv-cache | when the note is about KV-cache memory |

## Observations

- [reference] Added `retrieval` (2026-07-07) as a new family. #meta
"""
TODAY = date(2026, 12, 22)


def test_the_canonical_tags_are_read_by_family_and_the_folded_ones_apart() -> None:
    vocabulary = read_vocabulary(NOTE)
    assert vocabulary.families == {
        "Retrieval and RAG": ["retrieval"],
        "GPU and kernels": ["gpu", "cuda"],
    }
    assert vocabulary.folded == {"inference", "memory"}


@pytest.mark.parametrize(
    "row",
    [
        "|   inference   | llm-inference | |",
        "| `inference` | llm-inference | |",
        "|inference|llm-inference||",
    ],
    ids=["padded", "backticked", "unspaced"],
)
def test_a_folded_tag_is_read_however_its_cell_is_written(row: str) -> None:
    text = NOTE.replace("| inference | llm-inference | |", row)
    assert read_vocabulary(text).folded == {"inference", "memory"}


def test_a_tag_joins_its_family_and_says_why_at_the_top_of_the_observations() -> None:
    assert add_tag(NOTE, "triton", "GPU and kernels", "no tag\nnamed it", TODAY) == NOTE.replace(
        "gpu, cuda", "gpu, cuda, triton"
    ).replace(
        "## Observations\n\n",
        "## Observations\n\n"
        "- [reference] Added `triton` (2026-12-22) to the GPU and kernels family"
        " — no tag named it #meta\n",
    )


def test_a_tag_can_open_a_family() -> None:
    assert add_tag(NOTE, "dns", "Naming", "no tag named it", TODAY) == NOTE.replace(
        "## Folded", "### Naming\n\n- dns\n\n## Folded"
    ).replace(
        "## Observations\n\n",
        "## Observations\n\n"
        "- [reference] Added `dns` (2026-12-22) as a new Naming family — no tag named it #meta\n",
    )


def test_a_new_log_entry_comes_first_where_no_blank_line_follows_the_heading() -> None:
    text = NOTE.replace("## Observations\n\n", "## Observations\n")
    grown = add_tag(text, "triton", "GPU and kernels", "no tag named it", TODAY)
    below = grown.split("## Observations\n")[1].lstrip("\n")
    assert below.startswith("- [reference] Added `triton`")


@pytest.mark.parametrize(
    ("tag", "family", "reason"),
    [
        ("retrieval", "GPU and kernels", "why"),
        ("inference", "GPU and kernels", "why"),
        ("Two words", "GPU and kernels", "why"),
        ("dns", "Observations", "why"),
        ("dns", "", "why"),
        ("dns", "Two\nlines", "why"),
        ("dns", "Naming #", "why"),
        ("dns", "Naming", " "),
        ("dns", "Naming", "Notes on Vec<T>"),
        ("dns", "Vec<T>", "why"),
    ],
)
def test_a_tag_the_vocabulary_does_not_admit_is_refused(tag: str, family: str, reason: str) -> None:
    with pytest.raises(FormatError):
        add_tag(NOTE, tag, family, reason, TODAY)


@pytest.mark.parametrize("family", ["[web] Browsers", "The #web", "Languages (`a # b`)"])
def test_a_new_family_that_reads_as_an_observation_is_refused(family: str) -> None:
    with pytest.raises(FormatError, match="observation"):
        add_tag(NOTE, "dns", family, "why", TODAY)


def test_a_tag_joins_a_family_headed_by_hand_as_an_observation_reads() -> None:
    text = NOTE.replace("### GPU and kernels", "### The #gpu family")
    assert "- gpu, cuda, triton\n" in add_tag(text, "triton", "The #gpu family", "why", TODAY)


@pytest.mark.parametrize("family", ["C# and .NET", "`#include` and headers"])
def test_a_new_family_that_only_resembles_an_observation_is_opened(family: str) -> None:
    assert f"\n### {family}\n\n- dns\n" in add_tag(NOTE, "dns", family, "why", TODAY)


def test_a_reason_that_shows_html_in_a_code_span_is_accepted() -> None:
    grown = add_tag(NOTE, "dns", "Naming", "Notes on `Vec<T>`", TODAY)
    assert " — Notes on `Vec<T>` #meta\n" in grown


@pytest.mark.parametrize(
    "text",
    [
        "",
        NOTE.replace("## Canonical tags", "## Tags"),
        NOTE.replace("## Folded tags (avoid -> use)", "## Folded"),
        NOTE.replace("## Observations", "## Log"),
        NOTE.replace("- gpu, cuda\n", ""),
        NOTE + "\n## Canonical tags\n",
        NOTE.replace("- gpu, cuda\n", "- gpu\n- cuda\n"),
        NOTE.replace("| inference |", "| Two words |"),
        NOTE.replace("| inference |", "| snake_case |"),
        NOTE.replace("| inference |", "|  |"),
    ],
)
def test_a_note_that_is_not_the_vocabulary_is_refused(text: str) -> None:
    with pytest.raises(NoteShapeError):
        read_vocabulary(text)
