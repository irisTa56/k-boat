"""A vault, a knowledge base and a NotebookLM account for the distillation tests.

The model and NotebookLM lie outside the system and are faked; the notes are real files.
"""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from kboat.concept.note import Claim, Reading, new_note
from kboat.model_call import RunOutput
from kboat.nblm import Held, Notebook, NotebookLM, NotebookLMError, Output

from ..fake_runner import FakeRunner, FakeTalker

TODAY = "2026-06-12"
URL = "https://example.com/paging"
SLUG = "0123456789ab"
ASIN = "B0ABCDEFGH"
OTHER = Reading("An older article", "https://example.com/older")
SENTENCE = "The kernel maps pages of four kibibytes to frames of memory."
TEXT = f"Menu\n{SENTENCE} A translation cache holds recent mappings.\nFooter"

VOCABULARY = """---
title: Tag vocabulary
type: guide
---

## Canonical tags

### Memory

- memory, paging

## Folded tags (avoid -> use)

| Avoid | Use |
| --- | --- |
| `mem` | memory |

## Observations

- [reference] The first entry #meta
"""


def source(**fields: str) -> str:
    held = {
        "type": "source",
        "title": "How paging works",
        "source_type": "web_page",
        "url": URL,
        "reading_link": URL,
        "summary": "How a kernel pages memory.",
        "topics": "\n  - paging",
        "added_date": "2026-06-01",
        "filed_date": "2026-06-02",
        "distilled_date": "",
        "reading": "true",
        "distill": "true",
        "keep": "false",
        "dismiss": "false",
        "blocked": "false",
        "picked": "false",
        "notebooklm_id": "nb",
    } | fields
    lines = [f"{k}:{v if v.startswith(chr(10)) else ' ' + v}".rstrip() for k, v in held.items()]
    return "\n".join(["---", *lines, "---", "", "## Notes", "", "mine", ""])


def book(body: str = "> Pages are four kibibytes.\n\nWhy not larger?\n", **fields: str) -> str:
    held = {
        "type": "kindle",
        "title": "A book of pages",
        "reading_link": f"https://read.amazon.co.jp/?asin={ASIN}",
        "author": "\n  - A. Writer",
        "store_link": f"https://www.amazon.co.jp/dp/{ASIN}",
        "published": "2020",
        "publisher": "",
        "reading": "true",
        "finished": "true",
        "distill": "true",
        "distilled_date": "",
        "added_date": "2026-06-01",
        "tags": "[]",
    } | fields
    lines = [f"{k}:{v if v.startswith(chr(10)) else ' ' + v}".rstrip() for k, v in held.items()]
    return "\n".join(["---", *lines, "---", "", body])


def page_note(title: str, *claims: Claim) -> str:
    return new_note(
        title,
        opening=f"What {title} is.",
        tags=["memory"],
        reading=OTHER,
        claims=claims or [Claim("definition", f"{title} is a thing.", grounded=True)],
    )


class World:
    def __init__(self, root: Path) -> None:
        self.vault, self.base = root / "vault", root / "base"
        for folder in ("Sources", "Reviews", "Kindles", "Infographics"):
            (self.vault / folder).mkdir(parents=True)
        (self.base / "concepts").mkdir(parents=True)
        (self.base / "meta").mkdir()
        self.note.write_text(source(), encoding="utf-8")
        self.vocabulary.write_text(VOCABULARY, encoding="utf-8")
        self.concept("Page table").write_text(page_note("Page table"), encoding="utf-8")

    @property
    def note(self) -> Path:
        return self.vault / "Sources" / f"{SLUG}.md"

    @property
    def book(self) -> Path:
        return self.vault / "Kindles" / f"{ASIN}.md"

    @property
    def vocabulary(self) -> Path:
        return self.base / "meta" / "Tag vocabulary.md"

    @property
    def review(self) -> Path:
        return self.vault / "Reviews" / f"{TODAY}.md"

    def concept(self, title: str) -> Path:
        return self.base / "concepts" / f"{title}.md"

    def snapshot(self) -> dict[str, str]:
        files = [*self.vault.rglob("*.md"), *self.base.rglob("*.md")]
        return {str(p): p.read_text(encoding="utf-8") for p in files}


class Account(NotebookLM):
    """One account holding the source's notebook, with a dialogue saved beside the page."""

    def __init__(self) -> None:
        page = Held("page", "web_page", URL, "How paging works")
        chat = Held("chat", "gemini_chat", None, "About huge pages")
        self.holding = {"nb": [page, chat]}
        self.texts = {"page": TEXT, "chat": "Huge pages cut cache misses."}
        self.quizzes = [Output("quiz-1", "completed")]
        # The image of the notebook's infographic, where it has one.
        self.picture: bytes | None = None
        self.failing: set[str] = set()
        self.deleted: list[str] = []
        # What else happens while a notebook is being deleted.
        self.while_deleting: Callable[[], object] = lambda: None

    def _try(self, call: str) -> None:
        if call in self.failing:
            raise NotebookLMError(f"{call} refused")

    def notebooks(self) -> tuple[Notebook, ...]:
        self._try("notebooks")
        return tuple(Notebook(i, i, True) for i in self.holding)

    def sources(self, notebook_id: str) -> tuple[Held, ...]:
        self._try("sources")
        if notebook_id not in self.holding:
            raise NotebookLMError("Not found")
        return tuple(self.holding[notebook_id])

    def outputs(self, notebook_id: str) -> tuple[Output, ...]:
        self._try("outputs")
        return tuple(self.quizzes)

    def infographic(self, notebook_id: str) -> bytes | None:
        if "infographic cookies" in self.failing:
            raise ValueError("Missing required cookies for downloads")
        self._try("infographic")
        if notebook_id not in self.holding:
            raise NotebookLMError("Not found")
        return self.picture

    def fulltext(self, notebook_id: str, source_id: str) -> str:
        self._try(f"fulltext {source_id}")
        return self.texts[source_id]

    def history(self, notebook_id: str) -> tuple[tuple[str, str], ...]:
        self._try("history")
        return (("Why four?", "Because of history."),)

    def summary(self, notebook_id: str) -> str:
        self._try("summary")
        return "An account of paging."

    def delete_notebook(self, notebook_id: str) -> None:
        self._try("delete")
        self.while_deleting()
        self.deleted.append(notebook_id)


ARTICLE = {"reason": "prose", "verdict": "article", "quote": SENTENCE}


def drawn(text: str, *, grounding: str = "grounded", **fields: Any) -> dict[str, Any]:
    return {
        "category": "mechanism",
        "text": text,
        "code": "",
        "grounding": grounding,
        "dialogue": "no",
        "gist": "",
    } | fields


def extraction(**fields: Any) -> dict[str, Any]:
    """An answer drawing two concepts, the second from the dialogue."""
    return {
        "concepts": [
            {"name": "Page table", "claims": [drawn("A page table maps pages to frames.")]},
            {
                "name": "Huge page",
                "claims": [
                    drawn("A huge page is larger than four KiB."),
                    drawn(
                        "Huge pages cut cache misses.",
                        grounding="dialogue",
                        dialogue="as_stated",
                        gist="fewer misses",
                    ),
                ],
            },
        ],
        "related": ["Page table"],
        "set_aside": ["memory in general"],
    } | fields


def placed(title: str, action: str, claims: list[str], **fields: Any) -> dict[str, Any]:
    return {
        "title": title,
        "action": action,
        "why": f"why {title}",
        "claims": claims,
        "heading": "What the kernel maps" if action == "append" else "",
        "earlier_heading": "What a table is" if action == "append" else "",
        "opening": "" if action == "append" else f"{title} is a kind of page.",
        "tags": [] if action == "append" else ["memory"],
        "relations": [],
        "added": "the mapping" if action == "append" else "",
    } | fields


def reconciliation(**fields: Any) -> dict[str, Any]:
    """An answer adding to one note and creating the other."""
    return {
        "notes": [
            placed("Page table", "append", ["c1"]),
            placed(
                "Huge page",
                "create",
                ["c2", "c3"],
                relations=[{"kind": "part_of", "target": "Page table"}],
            ),
        ],
        "repeated": [],
        "left": [],
        "new_tags": [],
        "related": [{"title": "Page table", "phrase": "the same map"}],
        "merge_candidates": [],
    } | fields


def doubts(*found: tuple[str, str]) -> dict[str, Any]:
    """An answer of the check: each statement in doubt by its id, with why."""
    return {"doubts": [{"id": i, "words": f"words of {i}", "why": why} for i, why in found]}


class FakeJudge(FakeTalker):
    """The model that draws and places the claims, an answer given for each turn.

    One written as `extraction` or `reconciliation` returns it is the part of its own step.
    A call outside the conversation is a check of what was written. It is on record in
    `checks`, and takes its answer from `doubting`, or doubts nothing once that is empty.
    """

    def __init__(
        self, *answers: dict[str, Any] | str, doubting: Sequence[dict[str, Any] | str] = ()
    ) -> None:
        super().__init__(*answers)
        self._checker = FakeRunner(*doubting)

    @property
    def checks(self) -> list[dict[str, Any]]:
        return self._checker.calls

    def run(self, **kw: Any) -> RunOutput:
        if "conversation" not in kw:
            if not self._checker.answers:
                self._checker.answers.append(doubts())
            return self._checker.run(**kw)
        got = self.answers[0]
        if isinstance(got, dict):
            part = "drawn" if "concepts" in got else "placed" if "notes" in got else None
            self.answers[0] = {part: got} if part else got
        return super().run(**kw)


def kinds(count: int) -> dict[str, Any]:
    """An answer drawing one claim of each of `count` concepts."""
    concepts = [
        {"name": f"Kind {n}", "claims": [drawn(f"Kind {n} is a page.")]} for n in range(count)
    ]
    return extraction(concepts=concepts, set_aside=[])


def made(*numbers: int) -> list[dict[str, Any]]:
    return [placed(f"Kind {n}", "create", [f"c{n + 1}"], added=f"kind {n}") for n in numbers]
