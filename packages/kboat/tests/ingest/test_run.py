"""Behavior tests for one page's ingest (`kboat.ingest.run`).

The site, NotebookLM and the model lie outside the system and are faked; the vault is a
real one in a temporary directory, so what each outcome leaves there is what a run would.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from kboat.frontmatter import parse_frontmatter
from kboat.ingest.judgement import Calls
from kboat.ingest.page import build_client
from kboat.ingest.run import Ingest, Outcome, ingest_page
from kboat.lock import vault_lock
from kboat.model_call import RunOutput
from kboat.naming import note_slug
from kboat.nblm import Guide, Held, NotebookLM, NotebookLMError, Waited, WaitStatus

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
    "describe": {"summary": "要約。", "topics": ["Gleam"]},
}


class FakeNotebookLM(NotebookLM):
    """NotebookLM as one account holding the notebooks an ingest makes."""

    def __init__(self) -> None:
        self.notebooks: dict[str, str] = {}
        self.deleted: list[str] = []
        self.uploaded: list[bytes] = []
        self.waited = Waited(WaitStatus.READY, "web_page")
        self.text = PROSE
        self.failing: set[str] = set()
        # Whether an add that fails has put the source in the notebook all the same.
        self.add_lands = False

    def _do(self, operation: str) -> None:
        if operation in self.failing:
            raise NotebookLMError(f"{operation} refused")

    def create_notebook(self, title: str) -> str:
        self._do("create_notebook")
        self.notebooks["nb-1"] = title
        return "nb-1"

    def delete_notebook(self, notebook_id: str) -> None:
        self._do("delete_notebook")
        del self.notebooks[notebook_id]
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
        landed = "add_url" not in self.failing or self.add_lands
        return (Held("src-1", "web_page", URL, "A post"),) if landed else ()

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


@pytest.fixture
def world(tmp_path: Path) -> World:
    (tmp_path / "Sources").mkdir()
    (tmp_path / "PDFs").mkdir()
    return World(tmp_path)


def test_a_page_becomes_a_note_with_its_own_notebook(world: World) -> None:
    done = world.ingest()

    assert (done.outcome, done.slug, done.warnings) == (Outcome.INGESTED, SLUG, [])
    note = world.note()
    assert note is not None
    assert note["title"] == "A post"
    assert note["url"] == note["reading_link"] == URL
    assert note["source_type"] == "web_page"
    assert note["notebooklm_id"] == "nb-1"
    assert note["summary"] == "要約。"
    assert note["topics"] == ["Gleam"]
    assert note["blocked"] is False
    assert world.nblm.notebooks == {"nb-1": "A post"}
    assert done.evidence["article"] == {"is_article": True, "quote": PROSE, "reason": "prose"}


# What already stands at the slug


@pytest.mark.parametrize(
    ("fields", "outcome"),
    [
        ({"blocked": "true", "notebooklm_id": "nb-0"}, Outcome.ALREADY_BLOCKED),
        ({"dismiss": "true", "notebooklm_id": "nb-0"}, Outcome.ALREADY_DISMISSED),
        ({"distilled_date": "2026-12-01"}, Outcome.ALREADY_DISTILLED),
        ({"notebooklm_id": "nb-0"}, Outcome.ALREADY_INGESTED),
        (
            {"notebooklm_id": "nb-0", "distilled_date": "2026-12-01"},
            Outcome.ALREADY_INGESTED,
        ),
    ],
)
def test_a_source_already_dealt_with_stops_before_anything_is_fetched(
    world: World, fields: dict[str, str], outcome: Outcome
) -> None:
    world.put_note(**fields)
    before = world.note()

    # A second link to the same page is the same source.
    done = world.ingest(f"{URL}/?utm_source=feed")

    assert done.outcome is outcome
    assert world.requests == []
    assert world.nblm.notebooks == {}
    assert world.note() == before


def test_a_note_without_a_notebook_gets_one_and_keeps_what_it_held(world: World) -> None:
    world.put_note(added_date="2026-12-01", reading="true")

    assert world.ingest().outcome is Outcome.INGESTED

    note = world.note()
    assert note is not None
    assert (note["notebooklm_id"], note["reading"]) == ("nb-1", True)
    assert str(note["added_date"]) == "2026-12-01"
    assert "my words" in (world.vault / "Sources" / f"{SLUG}.md").read_text()


@pytest.mark.parametrize(
    "held",
    [
        {"url": "https://example.com/another"},
        {"url": "\n  - https://example.com/post"},
        {"blocked": "true\nblocked: false"},
        {"notebooklm_id": ">-\n  nb-0"},
    ],
    ids=["another page", "url unreadable", "field twice", "field unmodelled"],
)
def test_a_note_that_cannot_be_compared_is_left_for_a_person(
    world: World, held: dict[str, str]
) -> None:
    world.put_note(**held)

    done = world.ingest()

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert done.reason
    assert world.requests == []


def test_a_vault_without_its_folder_is_left_for_a_person(world: World) -> None:
    (world.vault / "Sources").rmdir()

    done = world.ingest()

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert world.requests == []


# What the page turned out to be


def test_a_url_that_could_not_be_asked_is_tried_again(world: World) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    world.answer = refuse

    done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert "no route" in (done.reason or "")
    assert world.note() is None


def test_a_url_into_this_network_is_left_for_a_person(world: World) -> None:
    done = world.ingest("http://127.0.0.1/admin")

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert world.requests == []


def test_a_page_this_machine_is_refused_is_ingested_under_its_link(world: World) -> None:
    world.answer = lambda _r: httpx.Response(403, html="<title>Forbidden</title>")

    done = world.ingest(link_text="The\n link")

    assert done.outcome is Outcome.INGESTED
    assert any("HTTP 403" in w for w in done.warnings)
    note = world.note()
    assert note is not None and note["title"] == "The link"


def test_a_page_named_by_nothing_is_filed_under_its_url(world: World) -> None:
    world.answer = lambda _r: httpx.Response(200, html="")

    world.ingest(link_text=" ")

    note = world.note()
    assert note is not None and note["title"] == URL


# What NotebookLM made of it


@pytest.mark.parametrize(
    ("waited", "text", "source_type"),
    [
        (Waited(WaitStatus.ERROR, None), PROSE, "web_page"),
        (Waited(WaitStatus.READY, "pdf"), PROSE, "pdf"),
        (Waited(WaitStatus.READY, "web_page"), "Sign in to read", "web_page"),
        (Waited(WaitStatus.READY, "web_page"), "", "web_page"),
    ],
    ids=["unprocessable", "a pdf after all", "a wall", "nothing extracted"],
)
def test_a_source_this_path_cannot_have_goes_to_the_dlq(
    world: World, waited: Waited, text: str, source_type: str
) -> None:
    world.nblm.waited, world.nblm.text = waited, text
    world.answers["article"] = WALL

    done = world.ingest()

    assert done.outcome is Outcome.BLOCKED
    assert done.reason
    note = world.note()
    assert note is not None
    assert note["blocked"] is True
    assert note["source_type"] == source_type
    assert note["title"] == "A post"
    assert not note.get("notebooklm_id")
    assert world.nblm.deleted == ["nb-1"]


def test_an_article_no_passage_shows_is_ingested_with_a_warning(world: World) -> None:
    world.answers["article"] = {**ARTICLE, "quote": "A passage the text does not hold."}
    world.answers["article_second_look"] = {**ARTICLE, "quote": "Another one it lacks."}

    done = world.ingest()

    assert done.outcome is Outcome.INGESTED
    assert any("passage" in w for w in done.warnings)


def test_a_type_the_schema_lacks_is_kept_and_named(world: World) -> None:
    world.nblm.waited = Waited(WaitStatus.READY, "youtube")

    done = world.ingest()

    assert done.outcome is Outcome.INGESTED
    assert any("youtube" in w for w in done.warnings)


@pytest.mark.parametrize("status", [WaitStatus.NOT_FOUND, WaitStatus.TIMEOUT])
def test_a_wait_that_settles_nothing_is_tried_again(world: World, status: WaitStatus) -> None:
    world.nblm.waited = Waited(status, None)

    done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert world.nblm.deleted == ["nb-1"]
    note = world.note()
    assert note is not None
    assert note["blocked"] is False
    assert not note.get("notebooklm_id")


@pytest.mark.parametrize("operation", ["create_notebook", "add_url", "wait", "fulltext"])
def test_a_notebooklm_failure_leaves_no_notebook_behind(world: World, operation: str) -> None:
    world.nblm.failing = {operation}

    done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert f"{operation} refused" in (done.reason or "")
    assert world.nblm.notebooks == {}


def test_a_page_whose_add_was_refused_goes_to_the_dlq(world: World) -> None:
    # What NotebookLM does with a page it cannot fetch: the add fails, and the source
    # stands in the notebook as one it could not process.
    world.nblm.failing = {"add_url"}
    world.nblm.add_lands = True
    world.nblm.waited = Waited(WaitStatus.ERROR, None)

    assert world.ingest().outcome is Outcome.BLOCKED
    note = world.note()
    assert note is not None and note["blocked"] is True
    assert world.nblm.deleted == ["nb-1"]


def test_an_add_that_landed_though_it_failed_is_ingested(world: World) -> None:
    world.nblm.failing = {"add_url"}
    world.nblm.add_lands = True

    assert world.ingest().outcome is Outcome.INGESTED


def test_a_failed_add_that_could_not_be_looked_up_is_tried_again(world: World) -> None:
    world.nblm.failing = {"add_url", "sources"}

    done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert world.nblm.deleted == ["nb-1"]


def test_a_second_look_that_could_not_be_taken_blocks_nothing(world: World) -> None:
    world.answers["article"] = WALL
    world.nblm.failing = {"guide"}

    assert world.ingest().outcome is Outcome.RETRY
    note = world.note()
    assert note is not None and note["blocked"] is False


def test_a_judgment_that_failed_blocks_nothing(world: World) -> None:
    world.answers["article"] = "overloaded"

    done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert "overloaded" in (done.reason or "")
    assert world.nblm.notebooks == {}


def test_a_persona_that_was_not_set_is_only_a_warning(world: World) -> None:
    world.nblm.failing = {"set_persona"}

    done = world.ingest()

    assert done.outcome is Outcome.INGESTED
    assert any("persona" in w for w in done.warnings)


@pytest.mark.parametrize("cause", ["guide", "describe"])
def test_a_source_without_a_description_is_ingested_and_keeps_the_old_one(
    world: World, cause: str
) -> None:
    world.put_note(summary="前の要約。")
    if cause == "guide":
        world.nblm.failing = {"guide"}
    else:
        world.answers["describe"] = "overloaded"

    done = world.ingest()

    assert done.outcome is Outcome.INGESTED
    assert any("summary" in w for w in done.warnings)
    note = world.note()
    assert note is not None
    assert (note["notebooklm_id"], note["summary"]) == ("nb-1", "前の要約。")


def test_a_notebook_that_would_not_go_is_named(world: World) -> None:
    world.nblm.waited = Waited(WaitStatus.TIMEOUT, None)
    world.nblm.failing = {"delete_notebook"}

    done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert any("nb-1" in w for w in done.warnings)


# Writes the vault refuses


def test_a_vault_another_run_holds_is_tried_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kboat.lock.DEFAULT_WAIT_S", 0.0)

    with vault_lock(world.vault):
        done = world.ingest()

    assert done.outcome is Outcome.RETRY
    assert world.nblm.notebooks == {}


def test_a_notebook_whose_note_could_not_take_it_is_deleted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing else names the notebook, so the next run would build a second one.
    note = world.vault / "Sources" / f"{SLUG}.md"
    fulltext = world.nblm.fulltext

    def spoil(notebook_id: str, source_id: str) -> str:
        note.write_text(note.read_text().replace("title:", "title: x\ntitle:", 1))
        return fulltext(notebook_id, source_id)

    monkeypatch.setattr(world.nblm, "fulltext", spoil)

    done = world.ingest()

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert "repeated_key" in (done.reason or "")
    assert world.nblm.deleted == ["nb-1"]


def test_a_notebook_another_run_gave_the_note_meanwhile_stands(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    fulltext = world.nblm.fulltext

    def overtaken(notebook_id: str, source_id: str) -> str:
        world.put_note(notebooklm_id="nb-0")
        return fulltext(notebook_id, source_id)

    monkeypatch.setattr(world.nblm, "fulltext", overtaken)

    done = world.ingest()

    assert done.outcome is Outcome.ALREADY_INGESTED
    note = world.note()
    assert note is not None and note["notebooklm_id"] == "nb-0"
    assert world.nblm.deleted == ["nb-1"]


def test_a_notebook_is_deleted_when_the_run_is_cut_short(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*_a: object) -> Waited:
        raise KeyboardInterrupt

    monkeypatch.setattr(world.nblm, "wait", interrupt)

    with pytest.raises(KeyboardInterrupt):
        world.ingest()

    assert world.nblm.deleted == ["nb-1"]


# A PDF


def test_a_pdf_becomes_a_note_its_file_and_a_notebook_holding_it(world: World) -> None:
    world.serve_pdf()

    done = world.ingest()

    assert (done.outcome, done.reason, done.warnings) == (Outcome.INGESTED, None, [])
    note = world.note()
    assert note is not None
    assert note["title"] == "Fearless Pipelines"
    assert (note["source_type"], note["url"]) == ("pdf", URL)
    assert note["reading_link"] == f"[[{SLUG}.pdf]]"
    assert (note["notebooklm_id"], note["summary"]) == ("nb-1", "要約。")
    assert world.file.read_bytes() == PDF
    assert world.nblm.uploaded == [PDF]
    assert len(world.requests) == 1


def test_a_pdf_that_names_itself_nowhere_is_filed_under_its_link(world: World) -> None:
    world.answer = lambda _r: httpx.Response(200, content=b"%PDF-1.7\n" + b"x" * 2_000)

    done = world.ingest(link_text="The link")

    note = world.note()
    assert note is not None and note["title"] == "The link"
    assert any("title" in w for w in done.warnings)


def test_a_pdf_behind_a_bot_check_goes_to_the_dlq(world: World) -> None:
    url = "https://example.com/paper.pdf"
    world.answer = lambda _r: httpx.Response(200, html="<title>Just a moment...</title>")

    done = world.ingest(url, "The paper")

    assert done.outcome is Outcome.BLOCKED
    note = dict(parse_frontmatter((world.vault / "Sources" / f"{done.slug}.md").read_text()))
    assert (note["blocked"], note["source_type"]) == (True, "pdf")
    assert (note["title"], note["reading_link"]) == ("The paper", url)
    assert world.nblm.deleted == []


def test_a_pdf_too_large_for_notebooklm_is_left_for_a_person(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kboat.ingest.page._MAX_PDF_BYTES", 100)
    world.serve_pdf()

    done = world.ingest()

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert world.note() is None


def test_a_pdf_notebooklm_cannot_process_keeps_its_file_and_no_notebook(world: World) -> None:
    world.serve_pdf()
    world.nblm.waited = Waited(WaitStatus.ERROR, None)

    done = world.ingest()

    assert done.outcome is Outcome.REJECTED
    note = world.note()
    assert note is not None
    assert note["blocked"] is False
    assert not note.get("notebooklm_id")
    assert world.file.exists()
    assert world.nblm.deleted == ["nb-1"]


@pytest.mark.parametrize("text", ["", "garbled"])
def test_a_pdf_that_extracts_to_nothing_usable_keeps_its_notebook(world: World, text: str) -> None:
    world.serve_pdf()
    world.nblm.text = text
    world.answers["extraction"] = {"verdict": "garbled", "reason": "mojibake"}

    done = world.ingest()

    assert done.outcome is Outcome.UNREADABLE
    assert done.reason
    note = world.note()
    assert note is not None
    assert (note["blocked"], note["notebooklm_id"]) == (False, "nb-1")
    assert world.nblm.deleted == []


def test_a_pdf_whose_extraction_was_not_judged_is_ingested_with_a_warning(world: World) -> None:
    world.serve_pdf()
    world.answers["extraction"] = "overloaded"

    done = world.ingest()

    assert done.outcome is Outcome.INGESTED
    assert any("overloaded" in w for w in done.warnings)


def test_an_upload_that_failed_is_tried_again_from_the_file_it_left(world: World) -> None:
    # The source an interrupted upload leaves behind ends in an error too, which says
    # nothing of the file.
    world.serve_pdf()
    world.nblm.failing = {"add_pdf"}
    world.nblm.add_lands = True

    assert world.ingest().outcome is Outcome.RETRY
    assert world.nblm.notebooks == {}
    world.nblm.failing = set()
    world.requests.clear()

    assert world.ingest().outcome is Outcome.INGESTED
    assert world.requests == []


def test_a_file_a_person_put_there_is_used_and_not_replaced(world: World) -> None:
    world.serve_pdf()
    theirs = PDF + b"\n% a copy with text"
    world.file.write_bytes(theirs)

    assert world.ingest().outcome is Outcome.INGESTED
    assert world.file.read_bytes() == theirs
    assert world.nblm.uploaded == [theirs]


@pytest.mark.parametrize("held", ["a directory", "a dangling link", "a page", "no folder"])
def test_a_name_no_pdf_can_take_is_left_for_a_person(world: World, held: str) -> None:
    world.serve_pdf()
    if held == "a directory":
        world.file.mkdir()
    elif held == "a dangling link":
        world.file.symlink_to(world.vault / "nowhere.pdf")
    elif held == "a page":
        world.file.write_text("<html>" * 500)
    else:
        world.file.parent.rmdir()

    done = world.ingest()

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert "PDFs" in (done.reason or "")
    assert world.note() is None
    assert world.nblm.notebooks == {}


def test_a_file_left_by_a_web_source_of_the_same_page_does_not_make_it_a_pdf(world: World) -> None:
    world.file.write_bytes(PDF)

    assert world.ingest().outcome is Outcome.INGESTED
    note = world.note()
    assert note is not None and note["source_type"] == "web_page"


# Building a notebook again for a source whose note stands


def test_a_rebuild_takes_a_distilled_source_and_asks_the_site_nothing(world: World) -> None:
    world.put_note(distilled_date="2026-12-01", distill="true", title="My title")

    done = world.ingest(rebuild=True)

    assert done.outcome is Outcome.INGESTED
    assert world.requests == []
    note = world.note()
    assert note is not None
    assert (note["title"], note["notebooklm_id"]) == ("My title", "nb-1")
    assert str(note["distilled_date"]) == "2026-12-01"


def test_a_rebuilt_pdf_comes_from_its_file(world: World) -> None:
    world.serve_pdf()
    world.file.write_bytes(PDF)
    world.put_note(source_type="pdf", title="My title")

    assert world.ingest(rebuild=True).outcome is Outcome.INGESTED
    assert world.requests == []
    assert world.nblm.uploaded == [PDF]
    note = world.note()
    assert note is not None
    assert (note["title"], note["reading_link"]) == ("My title", f"[[{SLUG}.pdf]]")


def test_a_rebuilt_web_page_gone_behind_a_wall_goes_to_the_dlq(world: World) -> None:
    world.put_note(title="My title")
    world.answers["article"] = WALL

    assert world.ingest(rebuild=True).outcome is Outcome.BLOCKED
    note = world.note()
    assert note is not None and (note["blocked"], note["title"]) == (True, "My title")


@pytest.mark.parametrize("held", [None, {"source_type": "pdf"}, {"title": ""}])
def test_a_rebuild_with_nothing_to_build_from_is_left_for_a_person(
    world: World, held: dict[str, str] | None
) -> None:
    if held is not None:
        world.put_note(**held)

    done = world.ingest(rebuild=True)

    assert done.outcome is Outcome.NEEDS_HUMAN
    assert done.reason
    assert world.requests == []
    assert world.nblm.notebooks == {}


@pytest.mark.parametrize(
    ("fields", "outcome"),
    [
        ({"blocked": "true"}, Outcome.ALREADY_BLOCKED),
        ({"dismiss": "true"}, Outcome.ALREADY_DISMISSED),
        ({"notebooklm_id": "nb-0"}, Outcome.ALREADY_INGESTED),
    ],
)
def test_a_rebuild_stops_at_every_other_settled_note(
    world: World, fields: dict[str, str], outcome: Outcome
) -> None:
    world.put_note(**fields)

    assert world.ingest(rebuild=True).outcome is outcome
    assert world.nblm.notebooks == {}


def test_a_note_holding_none_of_what_is_compared_is_left_for_a_person(world: World) -> None:
    (world.vault / "Sources" / f"{SLUG}.md").write_text("---\ntype: source\n---\n")

    assert world.ingest().outcome is Outcome.NEEDS_HUMAN
    assert world.requests == []
