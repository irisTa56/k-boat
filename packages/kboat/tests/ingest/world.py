"""A fake site, NotebookLM and model around a real vault, for the ingest tests."""

import itertools
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from kboat.frontmatter import parse_frontmatter
from kboat.ingest.page import build_client
from kboat.ingest.run import Ingest, ingest_page
from kboat.judgement import Calls
from kboat.model_call import RunOutput
from kboat.naming import note_slug
from kboat.nblm import Guide, Held, Notebook, NotebookLM, NotebookLMError, Waited, WaitStatus

URL = "https://example.com/post"
SLUG = note_slug(URL)
PDF = (Path(__file__).parent / "title.pdf").read_bytes()
PROSE = "The scheduler was rewritten in Gleam, and the old one retired in March."
ARTICLE = {"verdict": "article", "quote": PROSE, "reason": "prose"}
WALL = {"verdict": "wall", "quote": "", "reason": "only a sign-in prompt"}
ANSWERS: dict[str, dict[str, Any] | str] = {
    "title": {"title": "A post"},
    "article": ARTICLE,
    "article_second_look": WALL,
    "pdf_title": {"title": "Fearless Pipelines"},
    "extraction": {"verdict": "readable", "reason": "prose"},
    "describe": {"summary": "要約です。", "topics": ["Gleam"]},
    "classify_repo": {"summary": "データを扱うライブラリ。", "role": "library", "domain": ["data"]},
}


class FakeNotebookLM(NotebookLM):
    """NotebookLM as one account holding the notebooks an ingest makes."""

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.made: dict[str, str] = {}
        self.deleted: list[str] = []
        self.uploaded: list[bytes] = []
        self.waited = Waited(WaitStatus.READY, "web_page")
        self.text = PROSE
        self.failing: set[str] = set()
        # Whether an add that fails has put the source in the notebook all the same.
        self.add_lands = False
        # What a notebook made before the run holds, by its id.
        self.earlier: dict[str, tuple[Held, ...]] = {}

    def _do(self, operation: str) -> None:
        if operation in self.failing:
            raise NotebookLMError(f"{operation} refused")

    def create_notebook(self, title: str) -> str:
        self._do("create_notebook")
        # Several captures make theirs at once, so the id has to be taken in one step.
        notebook_id = f"nb-{next(self._ids)}"
        self.made[notebook_id] = title
        return notebook_id

    def delete_notebook(self, notebook_id: str) -> None:
        self._do("delete_notebook")
        del self.made[notebook_id]
        self.deleted.append(notebook_id)

    def set_persona(self, notebook_id: str) -> None:
        self._do("set_persona")

    def add_url(self, notebook_id: str, url: str) -> str:
        self._do("add_url")
        return "src-1"

    def add_pdf(self, notebook_id: str, path: Path) -> str:
        self._do("add_pdf")
        self.uploaded.append(path.read_bytes())
        return "src-1"

    def sources(self, notebook_id: str) -> tuple[Held, ...]:
        self._do("sources")
        if notebook_id in self.earlier:
            return self.earlier[notebook_id]
        if notebook_id not in self.made:
            raise NotebookLMError("Not found")
        landed = "add_url" not in self.failing or self.add_lands
        return (Held("src-1", "web_page", URL, "A post"),) if landed else ()

    def notebooks(self) -> tuple[Notebook, ...]:
        self._do("notebooks")
        return tuple(Notebook(i, "", True) for i in (*self.made, *self.earlier))

    def wait(self, notebook_id: str, source_id: str, *, timeout: float = 90) -> Waited:
        self._do("wait")
        return self.waited

    def fulltext(self, notebook_id: str, source_id: str) -> str:
        self._do("fulltext")
        return self.text

    def guide(self, notebook_id: str, source_id: str) -> Guide:
        self._do("guide")
        return Guide("A scheduler.", ("Gleam",))


class World:
    """One vault, site, NotebookLM and model, and the ingest run among them."""

    def __init__(self, vault: Path) -> None:
        self.vault = vault
        self.nblm = FakeNotebookLM()
        self.answers = dict(ANSWERS)
        self.requests: list[str] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(
            200, html="<title>A post | Site</title>"
        )

    def run(self, **kw: Any) -> RunOutput:
        # The answer's shape tells the calls apart, and the guide the second look.
        properties = frozenset(kw["schema"]["properties"])
        purpose = {
            frozenset({"title"}): "pdf_title" if "<first_page>" in kw["prompt"] else "title",
            frozenset({"summary", "topics"}): "describe",
            frozenset({"verdict", "reason"}): "extraction",
            frozenset({"summary", "role", "domain"}): "classify_repo",
        }.get(
            properties,
            "article_second_look" if "<account>" in kw["prompt"] else "article",
        )
        got = self.answers[purpose]
        if isinstance(got, str):
            return RunOutput(None, "s", 0.0, got)
        return RunOutput(got, "s", 0.0, None)

    def serve_pdf(self) -> None:
        self.answer = lambda _r: httpx.Response(200, content=PDF)
        self.nblm.waited = Waited(WaitStatus.READY, "pdf")

    @property
    def file(self) -> Path:
        return self.vault / "PDFs" / f"{SLUG}.pdf"

    def ingest(self, url: str = URL, link_text: str = "a link", *, rebuild: bool = False) -> Ingest:
        def site(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            return self.answer(request)

        with build_client(transport=httpx.MockTransport(site)) as http:
            return ingest_page(
                url,
                link_text,
                vault=self.vault,
                today="2026-12-19",
                http=http,
                nblm=self.nblm,
                calls=Calls(self),
                rebuild=rebuild,
            )

    def note(self) -> dict[str, Any] | None:
        path = self.vault / "Sources" / f"{SLUG}.md"
        return dict(parse_frontmatter(path.read_text())) if path.exists() else None

    def put_note(self, **fields: str) -> None:
        lines = {"type": "source", "title": "Old", "source_type": "web_page", "url": URL, **fields}
        text = "\n".join(f"{k}: {v}" for k, v in lines.items())
        (self.vault / "Sources" / f"{SLUG}.md").write_text(f"---\n{text}\n---\n\nmy words\n")
