"""Behavior tests for checking notebooks and restoring a lost original.

NotebookLM and the model lie outside the system and are faked; the vault is a real one in
a temporary directory. Each ending is told by what it leaves in the notebook.
"""

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kboat.nblm import (
    Guide,
    Held,
    Notebook,
    NotebookLM,
    NotebookLMError,
    RefusedUrlError,
    Waited,
    WaitStatus,
)
from kboat.notebooks import health as checking
from kboat.notebooks import restore as restoring
from kboat.notebooks.health import check, health
from kboat.routine.order import SECONDS

from ..fake_runner import FakeRunner

URL = "https://example.com/post"
PROSE = "The scheduler was rewritten in Gleam, and the old one retired in March."
ARTICLE = {"verdict": "article", "quote": PROSE, "reason": "prose"}
UNSHOWN = {"verdict": "article", "quote": "not in the text at all", "reason": "prose"}
WALL = {"verdict": "wall", "quote": "", "reason": "only a sign-in prompt"}
READABLE = {"verdict": "readable", "reason": "prose"}
GARBLED = {"verdict": "garbled", "reason": "mojibake"}
TALK = Held("talk", "gemini_chat", None, "A talk")
PAGE = Held("page", "web_page", URL, "A post")
PDF = (Path(__file__).parents[1] / "ingest" / "title.pdf").read_bytes()


class Account(NotebookLM):
    """NotebookLM as one account, its notebooks holding what is added and deleted."""

    def __init__(self, **notebooks: list[Held]) -> None:
        self.holding = {k.replace("_", "-"): v for k, v in notebooks.items()}
        self.shared: set[str] = set()
        self.failing: set[str] = set()
        # What an add puts in the notebook, before NotebookLM has typed it or after.
        self.lands: list[Held] = []
        self.add_fails = False
        self.refuses: Exception | None = None
        self.waited = Waited(WaitStatus.READY, "web_page")
        self.text = PROSE
        # Called with each listing of a notebook's sources, to change it meanwhile.
        self.on_listing: Callable[[], None] = lambda: None
        self.deleted: list[str] = []
        self.delete_works = True
        self.sent: list[tuple[str, ...]] = []

    def _do(self, operation: str) -> None:
        if operation in self.failing:
            raise NotebookLMError(f"{operation} refused")

    def notebooks(self) -> tuple[Notebook, ...]:
        self._do("notebooks")
        return tuple(Notebook(i, f"{i} title", i not in self.shared) for i in self.holding)

    def sources(self, notebook_id: str) -> tuple[Held, ...]:
        self.on_listing()
        self._do("sources")
        self._do(f"sources {notebook_id}")
        if notebook_id not in self.holding:
            raise NotebookLMError("Not found")
        return tuple(self.holding[notebook_id])

    def _add(self, notebook_id: str, landed: Held) -> str:
        if self.refuses is not None:
            raise self.refuses
        self.holding[notebook_id] += self.lands if self.add_fails else [landed]
        if self.add_fails:
            raise NotebookLMError("add refused")
        return landed.id

    def add_url(self, notebook_id: str, url: str) -> str:
        self.sent.append(("url", url))
        return self._add(notebook_id, Held("new", "web_page", url, "A post"))

    def add_pdf(self, notebook_id: str, path: Path) -> str:
        self.sent.append(("pdf", path.name))
        return self._add(notebook_id, Held("new", "pdf", None, path.name))

    def add_text(self, notebook_id: str, title: str, text: str) -> str:
        self.sent.append(("text", title, text))
        return self._add(notebook_id, Held("new", "pasted_text", None, title))

    def delete_source(self, notebook_id: str, source_id: str) -> None:
        self._do("delete_source")
        self.deleted.append(source_id)
        if self.delete_works:
            held = self.holding[notebook_id]
            self.holding[notebook_id] = [h for h in held if h.id != source_id]

    def wait(self, notebook_id: str, source_id: str, *, timeout: float = 90) -> Waited:
        self._do("wait")
        return self.waited

    def fulltext(self, notebook_id: str, source_id: str) -> str:
        self._do("fulltext")
        return self.text

    def guide(self, notebook_id: str, source_id: str) -> Guide:
        self._do("guide")
        return Guide("A scheduler.", ("Gleam",))


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    for folder in ("Sources", "PDFs"):
        (tmp_path / folder).mkdir()
    return tmp_path


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restoring, "_APART_SECONDS", 0)


def _note(vault: Path, slug: str, notebook: str | None, **fields: object) -> None:
    held = {"source_type": "web_page", "url": URL, "reading": "true", **fields}
    lines = ["type: source", "title: A post", *(f"{k}: {v}" for k, v in held.items())]
    if notebook:
        lines.append(f"notebooklm_id: {notebook}")
    (vault / "Sources" / f"{slug}.md").write_text("---\n" + "\n".join(lines) + "\n---\n")


def _files(vault: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in vault.rglob("*") if p.is_file()}


def _health(
    vault: Path, account: Account, *answers: dict[str, Any] | str, **said: Any
) -> dict[str, Any]:
    report, _ = health(vault, nblm=account, runner=FakeRunner(*answers), reported=said)
    return report


def _check(
    vault: Path, account: Account, *answers: dict[str, Any] | str, text: str | None = None
) -> dict[str, Any]:
    """Check the source `a`, and see that the vault came through as it was."""
    before = _files(vault)
    report, stopped = check(vault, "a", nblm=account, runner=FakeRunner(*answers), text=text)
    assert not stopped
    assert _files(vault) == before
    (source,) = report["sources"]
    return source


# What a run checks


def test_a_run_checks_what_is_read_and_what_each_phase_named(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    _note(vault, "b", "nb-b", reading="false")
    _note(vault, "c", "nb-c", distill="true")
    _note(vault, "d", "nb-d", reading="false")
    account = Account(nb_a=[PAGE], nb_b=[PAGE], nb_c=[PAGE], nb_d=[PAGE])

    report = _health(vault, account, backfill=["a", "b"], distill=["c"], pick=[])

    assert {s["slug"]: s["found_by"] for s in report["sources"]} == {
        "a": ["sweep", "backfill"],
        "b": ["backfill"],
        "c": ["distill"],
    }
    assert {s["outcome"] for s in report["sources"]} == {"healthy"}
    assert report["reports"] == {"backfill": ["a", "b"], "distill": ["c"], "pick": []}


def test_a_source_something_else_watches_is_left_to_it(vault: Path) -> None:
    _note(vault, "parked", "nb-1", blocked="true")
    _note(vault, "dropped", "nb-2", dismiss="true")
    _note(vault, "discarded", None)
    _note(vault, "distilled", "nb-3", distill="true", distilled_in='"[[Reviews/2026-10-01]]"')
    account = Account(nb_1=[PAGE], nb_2=[PAGE], nb_3=[PAGE])

    assert [s["slug"] for s in _health(vault, account)["sources"]] == ["distilled"]


def test_a_phase_that_was_not_passed_on_is_told_from_one_that_named_nothing(vault: Path) -> None:
    _note(vault, "a", "nb-a")

    report = _health(vault, Account(nb_a=[PAGE]), backfill=[], pick=None)

    assert report["reports"] == {
        "backfill": [],
        "distill": "not_given",
        "pick": "not_given",
    }


def test_a_notebook_no_note_names_is_listed_and_left(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[PAGE], nb_x=[], nb_shared=[])
    account.shared = {"nb-shared"}

    report = _health(vault, account)

    assert report["unreferenced"] == [{"id": "nb-x", "title": "nb-x title"}]
    assert report["counts"] == {"stored_ids": 1, "resolved_ids": 1}
    assert set(account.holding) == {"nb-a", "nb-x", "nb-shared"}


def test_no_list_of_unnamed_notebooks_is_made_with_no_id_to_check_the_account_by(
    vault: Path,
) -> None:
    _note(vault, "a", None)

    assert _health(vault, Account(nb_x=[]))["unreferenced"] is None


def test_a_note_that_could_not_be_read_is_named_beside_what_was_checked(vault: Path) -> None:
    """It may be the one naming a notebook listed as one no note names."""
    _note(vault, "a", "nb-a")
    (vault / "Sources" / "torn.md").write_text("no frontmatter here\n")

    report = _health(vault, Account(nb_a=[PAGE], nb_x=[]))

    assert [a["path"] for a in report["anomalies"]] == ["Sources/torn.md"]
    assert [n["id"] for n in report["unreferenced"]] == ["nb-x"]


def test_another_accounts_listing_stops_the_run(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_stranger=[])

    report, stopped = health(vault, nblm=account, runner=FakeRunner(), reported={"pick": ["a"]})

    assert stopped
    assert "no notebook the vault names" in report["stopped"]
    assert report["sources"] == []
    assert report["unreferenced"] is None
    assert report["counts"] == {"stored_ids": 1, "resolved_ids": 0}


@pytest.mark.parametrize("cause", ["listing", "folder"])
def test_a_run_that_cannot_read_either_side_says_so_and_stops(vault: Path, cause: str) -> None:
    account = Account(nb_a=[PAGE])
    if cause == "listing":
        _note(vault, "a", "nb-a")
        account.failing = {"notebooks"}
    else:
        (vault / "Sources").rmdir()

    for report, stopped in (
        health(vault, nblm=account, runner=FakeRunner(), reported={}),
        check(vault, "a", nblm=account, runner=FakeRunner()),
    ):
        assert stopped
        assert report["stopped"]
        assert report["sources"] == []
        assert bool(report["anomalies"]) == (cause == "folder")


def test_one_source_is_checked_whatever_its_dispositions(vault: Path) -> None:
    _note(vault, "a", "nb-a", reading="false", dismiss="true", blocked="true")

    done = _check(vault, Account(nb_a=[PAGE]))

    assert done["outcome"] == "healthy"
    assert "blocked" in done["warnings"][0]


@pytest.mark.parametrize("cause", ["no note", "no notebook", "a key named twice"])
def test_a_source_its_note_cannot_speak_for_needs_a_human(vault: Path, cause: str) -> None:
    _note(vault, "other", "nb-a")
    if cause == "no notebook":
        _note(vault, "a", None)
    elif cause == "a key named twice":
        _note(vault, "a", "nb-a", title="Another")

    done = _check(vault, Account(nb_a=[]))

    assert done["outcome"] == "needs_human"
    assert done["reason"]


# What a look tells apart


def test_a_notebook_gone_from_the_account_is_reported_and_not_rebuilt(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    _note(vault, "b", "nb-b")
    account = Account(nb_b=[PAGE])

    report = _health(vault, account)

    assert {s["slug"]: s["outcome"] for s in report["sources"]} == {"a": "gone", "b": "healthy"}
    assert account.sent == []


def test_a_listing_that_failed_is_not_an_empty_notebook(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    _note(vault, "b", "nb-b")
    account = Account(nb_a=[], nb_b=[PAGE])
    account.failing = {"sources nb-a"}

    report = _health(vault, account)

    assert {s["slug"]: s["outcome"] for s in report["sources"]} == {"a": "retry", "b": "healthy"}
    assert account.sent == []


@pytest.mark.parametrize(
    "held",
    [
        Held("x", "web_page", "https://example.com/other", "Other"),
        Held("x", "unknown", None, "Other"),
        Held("x", "web_page", URL, "A post", failed=True),
    ],
    ids=["another page", "a type not known", "the original, failed"],
)
def test_nothing_is_added_beside_what_could_be_the_original(vault: Path, held: Held) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK, held])

    done = _check(vault, account)

    assert done["outcome"] == "ambiguous"
    assert held.title in done["reason"]
    assert account.sent == []
    assert account.holding["nb-a"] == [TALK, held]


# The restore


def _restored(account: Account) -> bool:
    return [h.id for h in account.holding["nb-a"]] == ["talk", "new"]


def test_a_restore_reports_why_an_answer_was_not_taken(vault: Path) -> None:
    _note(vault, "a", "nb-a")

    done = _check(vault, Account(nb_a=[TALK]), WALL, UNSHOWN)

    assert done["outcome"] == "walled"
    assert [c.get("refused") for c in done["calls"]] == [
        None,
        ["the quote shows no passage of the text"],
    ]


def test_a_lost_page_is_added_back_from_its_url(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])

    done = _check(vault, account, ARTICLE)

    assert done["outcome"] == "restored"
    assert account.sent == [("url", URL)]
    assert _restored(account)
    assert done["evidence"]["article"]["quote"] == PROSE
    assert "A talk" in done["evidence"]["lost"]
    assert [c["session_id"] for c in done["calls"]] == ["s-1"]
    assert done["left"] == []


def test_a_lost_pdf_is_added_back_from_its_file(vault: Path) -> None:
    _note(vault, "a", "nb-a", source_type="pdf")
    (vault / "PDFs" / "a.pdf").write_bytes(PDF)
    account = Account(nb_a=[TALK])
    account.waited = Waited(WaitStatus.READY, "pdf")

    done = _check(vault, account, READABLE)

    assert done["outcome"] == "restored"
    assert account.sent == [("pdf", "a.pdf")]
    assert _restored(account)


def test_a_captured_text_is_added_in_place_of_the_page(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    account.waited = Waited(WaitStatus.READY, "pasted_text")

    done = _check(vault, account, ARTICLE, text=PROSE)

    assert done["outcome"] == "restored"
    assert done["warnings"] == []
    assert account.sent == [("text", "A post", PROSE)]
    assert _restored(account)


def test_a_captured_text_is_not_added_beside_an_original_still_there(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[PAGE])

    assert _check(vault, account, text=PROSE)["outcome"] == "healthy"
    assert account.sent == []


def _wait_error(account: Account) -> None:
    account.waited = Waited(WaitStatus.ERROR, None)


def _typed_pdf(account: Account) -> None:
    account.waited = Waited(WaitStatus.READY, "pdf")


def _timeout(account: Account) -> None:
    account.waited = Waited(WaitStatus.TIMEOUT, None)


def _no_text(account: Account) -> None:
    account.text = ""


def _fails(operation: str) -> Callable[[Account], None]:
    return lambda account: account.failing.add(operation)


@pytest.mark.parametrize(
    ("happens", "answers", "outcome"),
    [
        (_wait_error, (), "walled"),
        (lambda _a: None, (WALL, WALL), "walled"),
        (_no_text, (), "walled"),
        (_typed_pdf, (), "mismatch"),
        (_timeout, (), "retry"),
        (_fails("wait"), (), "retry"),
        (_fails("fulltext"), (), "retry"),
        (_fails("guide"), (WALL,), "retry"),
        (lambda _a: None, ("overloaded",), "retry"),
        # Kept, a wall taken for the article would read as healthy from here on.
        (lambda _a: None, (UNSHOWN, UNSHOWN), "retry"),
    ],
)
def test_a_page_not_shown_to_be_the_article_is_deleted_again(
    vault: Path, happens: Callable[[Account], None], answers: tuple[Any, ...], outcome: str
) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    happens(account)

    done = _check(vault, account, *answers)

    assert done["outcome"] == outcome
    assert done["reason"]
    assert account.holding["nb-a"] == [TALK]
    assert done["left"] == []


@pytest.mark.parametrize(
    ("happens", "answers", "outcome"),
    [
        (_wait_error, (), "file_unusable"),
        (_typed_pdf, (GARBLED,), "file_unusable"),
        (_typed_pdf, ("overloaded",), "retry"),
        (lambda _a: None, (), "mismatch"),
    ],
)
def test_a_pdf_not_shown_to_read_is_deleted_again(
    vault: Path, happens: Callable[[Account], None], answers: tuple[Any, ...], outcome: str
) -> None:
    _note(vault, "a", "nb-a", source_type="pdf")
    (vault / "PDFs" / "a.pdf").write_bytes(PDF)
    account = Account(nb_a=[TALK])
    happens(account)

    assert _check(vault, account, *answers)["outcome"] == outcome
    assert account.holding["nb-a"] == [TALK]


@pytest.mark.parametrize("cause", ["no file", "not a PDF", "a folder", "no PDFs folder"])
def test_a_pdf_whose_file_cannot_be_added_is_not_sent(vault: Path, cause: str) -> None:
    _note(vault, "a", "nb-a", source_type="pdf")
    file = vault / "PDFs" / "a.pdf"
    if cause == "not a PDF":
        file.write_text("<html>")
    elif cause == "a folder":
        file.mkdir()
    elif cause == "no PDFs folder":
        file.parent.rmdir()
    account = Account(nb_a=[])

    done = _check(vault, account)

    assert done["outcome"] == ("needs_human" if cause == "no PDFs folder" else "file_unusable")
    assert account.sent == []


@pytest.mark.parametrize("cause", ["no url", "a type not known", "a text for a PDF"])
def test_a_note_that_gives_nothing_to_add_needs_a_human(vault: Path, cause: str) -> None:
    fields = {
        "no url": {"url": ""},
        "a type not known": {"source_type": "epub"},
        "a text for a PDF": {"source_type": "pdf"},
    }[cause]
    _note(vault, "a", "nb-a", **fields)
    account = Account(nb_a=[])

    done = _check(vault, account, text=PROSE if cause == "a text for a PDF" else None)

    assert done["outcome"] == "needs_human"
    assert account.sent == []


def test_a_url_notebooklm_may_not_be_sent_needs_a_human(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    account.refuses = RefusedUrlError("an internal address")

    assert _check(vault, account)["outcome"] == "needs_human"


def test_what_would_not_be_known_again_for_the_original_is_deleted(vault: Path) -> None:
    """Left, it would stop every later run as something that could be the original."""
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    typed = Held("new", "pasted_text", None, "Another title")

    def retitle() -> None:
        account.holding["nb-a"] = [typed if h.id == "new" else h for h in account.holding["nb-a"]]

    account.on_listing = retitle

    done = _check(vault, account, ARTICLE, text=PROSE)

    assert done["outcome"] == "needs_human"
    assert account.holding["nb-a"] == []


def test_an_error_nobody_foresaw_still_takes_back_what_was_added(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])

    # An answer the runner does not have raises IndexError in the judgment.
    done = _check(vault, account)

    assert done["outcome"] == "needs_human"
    assert "IndexError" in done["reason"]
    assert account.holding["nb-a"] == [TALK]


# An add that failed


def test_a_page_whose_failed_add_landed_is_judged_by_its_wait(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    account.add_fails = True
    account.lands = [Held("new", "web_page", URL, "", failed=True)]
    account.waited = Waited(WaitStatus.ERROR, None)

    assert _check(vault, account)["outcome"] == "walled"
    assert account.holding["nb-a"] == [TALK]


def test_a_dialogue_saved_during_a_failed_add_is_never_deleted(vault: Path) -> None:
    _note(vault, "a", "nb-a", source_type="pdf")
    (vault / "PDFs" / "a.pdf").write_bytes(PDF)
    saved = Held("saved", "gemini_chat", None, "a.pdf")
    account = Account(nb_a=[TALK])
    account.add_fails = True
    account.lands = [saved, Held("new", "unknown", None, "a.pdf")]

    done = _check(vault, account)

    assert done["outcome"] == "retry"
    assert account.deleted == ["new"]
    assert account.holding["nb-a"] == [TALK, saved]


def test_a_row_under_the_articles_title_is_not_deleted_before_it_is_typed(vault: Path) -> None:
    """It may be a dialogue the reader saved meanwhile."""
    _note(vault, "a", "nb-a")
    untyped = Held("saved", "unknown", None, "A post")
    account = Account(nb_a=[TALK])
    account.add_fails = True
    account.lands = [untyped]

    done = _check(vault, account, text=PROSE)

    assert account.deleted == []
    assert account.holding["nb-a"] == [TALK, untyped]
    assert done["left"][0].startswith("saved:")


def test_a_source_is_waited_for_until_the_listing_shows_what_it_is(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    account.add_fails = True
    account.lands = [Held("new", "unknown", None, "")]
    listings = 0

    def settle() -> None:
        nonlocal listings
        listings += 1
        if listings == 4:
            account.holding["nb-a"] = [Held("new", "web_page", URL, "A post")]

    account.on_listing = settle

    assert _check(vault, account, ARTICLE)["outcome"] == "restored"


def test_a_source_that_never_says_what_it_is_is_named_and_left(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    account.add_fails = True
    account.lands = [Held("new", "unknown", None, "")]

    done = _check(vault, account)

    assert done["outcome"] == "retry"
    assert account.deleted == []
    assert len(done["left"]) == 1 and done["left"][0].startswith("new:")


def test_a_failed_add_that_showed_nothing_says_so(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    account.add_fails = True

    done = _check(vault, account)

    assert (done["outcome"], done["left"]) == ("retry", [])
    assert "left no source" in done["warnings"][0]


@pytest.mark.parametrize("cause", ["refused", "no effect"])
def test_a_source_that_could_not_be_deleted_is_named(vault: Path, cause: str) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    if cause == "refused":
        account.failing = {"delete_source"}
    else:
        account.delete_works = False

    done = _check(vault, account, WALL, WALL)

    assert done["outcome"] == "walled"
    assert len(done["left"]) == 1 and done["left"][0].startswith("new:")


def test_a_failed_add_whose_listings_fail_too_names_what_is_not_known(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    account.add_fails = True
    add_url = account.add_url

    def add(notebook_id: str, url: str) -> str:
        account.failing = {"sources"}
        return add_url(notebook_id, url)

    account.add_url = add

    done = _check(vault, account)

    assert done["outcome"] == "retry"
    assert len(done["left"]) == 1


# A run over several


def test_a_restore_is_not_started_past_the_time_limit(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checking, "RESTORE_WITHIN_SECONDS", 0)
    _note(vault, "a", "nb-a")
    _note(vault, "b", "nb-b")
    account = Account(nb_a=[], nb_b=[PAGE])

    report = _health(vault, account)

    assert {s["slug"]: s["outcome"] for s in report["sources"]} == {"a": "retry", "b": "healthy"}
    assert account.sent == []


def test_one_restore_is_checked_before_the_next_begins(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    _note(vault, "b", "nb-b")
    account = Account(nb_a=[], nb_b=[])
    unchecked: list[int] = []
    account.on_listing = lambda: unchecked.append(sum(len(h) for h in account.holding.values()))

    report = _health(vault, account, WALL, WALL, ARTICLE)

    assert {s["slug"]: s["outcome"] for s in report["sources"]} == {"a": "walled", "b": "restored"}
    assert max(unchecked) == 1
    assert [len(s["calls"]) for s in report["sources"]] == [2, 1]


def test_a_restore_out_of_time_takes_back_what_it_added(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Killed instead, it would leave a source every later run takes for the original."""
    _note(vault, "a", "nb-a")
    monkeypatch.setattr(checking, "CHECK_WITHIN_SECONDS", 0)
    account = Account(nb_a=[TALK])

    done = _check(vault, account)

    assert done["outcome"] == "retry"
    assert "time limit" in done["reason"]
    assert [kind for kind, *_ in account.sent] == ["url"]
    assert account.holding["nb-a"] == [TALK]


def _minutes_pass_once_added(
    account: Account, monkeypatch: pytest.MonkeyPatch, minutes: int
) -> None:
    """Have the page take `minutes` to be added, by the clock the limits read."""
    real, passed = time.monotonic, 0
    add_url = account.add_url

    def add(notebook_id: str, url: str) -> str:
        nonlocal passed
        passed = minutes * 60
        return add_url(notebook_id, url)

    monkeypatch.setattr(account, "add_url", add)
    monkeypatch.setattr(time, "monotonic", lambda: real() + passed)


def test_the_sweep_goes_on_with_a_restore_ten_minutes_in(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    _minutes_pass_once_added(account, monkeypatch, 10)

    (done,) = _health(vault, account, ARTICLE)["sources"]

    assert done["outcome"] == "restored"


def test_a_restore_of_the_sweep_out_of_time_takes_back_what_it_added(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    _minutes_pass_once_added(account, monkeypatch, SECONDS["notebooks"] // 60 - 5)

    (done,) = _health(vault, account)["sources"]

    assert done["outcome"] == "retry"
    assert "time limit" in done["reason"]
    assert account.holding["nb-a"] == [TALK]


def test_the_check_of_one_source_ends_within_a_foreground_call(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A skill runs it in one, which is killed at ten minutes."""
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    _minutes_pass_once_added(account, monkeypatch, 6)

    done = _check(vault, account)

    assert done["outcome"] == "retry"
    assert "time limit" in done["reason"]
    assert account.holding["nb-a"] == [TALK]


def test_the_sweep_starts_restores_for_most_of_its_time_and_ends_before_it_is_cut_off() -> None:
    # What is left is for the last restore, which a cut-off would leave unchecked: part of it
    # for its steps, and part for the last of them and for deleting what was added.
    limit = SECONDS["notebooks"]
    assert limit / 2 <= checking.RESTORE_WITHIN_SECONDS
    assert limit / 6 <= checking.STEP_WITHIN_SECONDS - checking.RESTORE_WITHIN_SECONDS
    assert limit - checking.STEP_WITHIN_SECONDS >= limit / 6


def test_one_look_that_broke_does_not_end_the_others(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _note(vault, "a", "nb-a")
    _note(vault, "b", "nb-b")
    account = Account(nb_a=[PAGE], nb_b=[PAGE])
    listed = account.sources

    def sources(notebook_id: str) -> tuple[Held, ...]:
        if notebook_id == "nb-a":
            raise KeyError("unforeseen")
        return listed(notebook_id)

    monkeypatch.setattr(account, "sources", sources)

    report = _health(vault, account)

    assert {s["slug"]: s["outcome"] for s in report["sources"]} == {
        "a": "needs_human",
        "b": "healthy",
    }


# What could not be looked at, or is not as expected


def _failing_once(account: Account, held: list[str]) -> None:
    """Fail every listing made once the notebook holds `held`."""

    def fail() -> None:
        now = [h.id for h in account.holding["nb-a"]]
        account.failing = {"sources"} if now == held else set()

    account.on_listing = fail


def test_a_restore_already_judged_survives_a_last_listing_that_fails(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    _failing_once(account, ["talk", "new"])

    done = _check(vault, account, ARTICLE)

    assert done["outcome"] == "restored"
    assert "not listed" in done["warnings"][0]
    assert _restored(account)


def test_a_deletion_no_listing_could_confirm_is_said(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    delete = account.delete_source

    def deleting(notebook_id: str, source_id: str) -> None:
        delete(notebook_id, source_id)
        account.failing = {"sources"}

    monkeypatch.setattr(account, "delete_source", deleting)

    done = _check(vault, account, WALL, WALL)

    assert done["left"] == []
    assert "not confirmed" in done["warnings"][0]


def test_a_page_typed_as_something_else_is_kept_with_a_warning(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    account.waited = Waited(WaitStatus.READY, "youtube")

    done = _check(vault, account, ARTICLE)

    assert done["outcome"] == "restored"
    assert "youtube" in done["warnings"][0]


def test_a_captured_text_notebooklm_could_not_process_needs_a_human(vault: Path) -> None:
    """The page is not what failed, so it is no wall to send back to the browser."""
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    _wait_error(account)

    assert _check(vault, account, text=PROSE)["outcome"] == "needs_human"
    assert account.holding["nb-a"] == [TALK]


def test_a_captured_text_is_not_added_without_a_title_to_know_it_by(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    note = vault / "Sources" / "a.md"
    note.write_text(note.read_text().replace("title: A post\n", ""))
    account = Account(nb_a=[])

    assert _check(vault, account, text=PROSE)["outcome"] == "needs_human"
    assert account.sent == []


def test_a_pdf_file_that_could_not_be_read_is_not_a_bad_file(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _note(vault, "a", "nb-a", source_type="pdf")

    def refused(path: Path) -> bool:
        raise PermissionError("denied")

    monkeypatch.setattr(restoring, "pdf_stands", refused)

    assert _check(vault, Account(nb_a=[]))["outcome"] == "needs_human"


def test_an_original_that_came_back_before_its_restore_is_not_deleted(vault: Path) -> None:
    """The look found it gone, and the reader added it again before the restore began."""
    _note(vault, "a", "nb-a")
    back = Held("back", "web_page", URL, "A post")
    account = Account(nb_a=[TALK])
    account.add_fails = True
    listings = 0

    def readd() -> None:
        nonlocal listings
        listings += 1
        if listings == 2 and back not in account.holding["nb-a"]:
            account.holding["nb-a"].append(back)

    account.on_listing = readd

    (done,) = _health(vault, account, WALL, WALL)["sources"]

    assert back in account.holding["nb-a"]
    assert done["outcome"] not in {"walled", "needs_human"}


def test_a_second_look_that_broke_starts_no_restore(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[])
    looks = iter([()])
    monkeypatch.setattr(account, "sources", lambda _notebook_id: next(looks))

    assert _check(vault, account)["outcome"] == "needs_human"
    assert account.sent == []


def _on_listing_number(account: Account, number: int, then: Callable[[], None]) -> None:
    """Run `then` at the listing of a notebook's sources numbered `number`, from one."""
    listings = 0

    def count() -> None:
        nonlocal listings
        listings += 1
        if listings == number:
            then()

    account.on_listing = count


def _broken() -> None:
    raise KeyError("unforeseen")


@pytest.mark.parametrize(
    ("cause", "outcome", "said"),
    [("listing", "retry", "sources refused"), ("unforeseen", "needs_human", "KeyError")],
)
def test_a_loss_seen_is_reported_though_the_second_look_fails(
    vault: Path, cause: str, outcome: str, said: str
) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    fail = (lambda: account.failing.add("sources")) if cause == "listing" else _broken
    _on_listing_number(account, 2, fail)

    done = _check(vault, account)

    assert done["outcome"] == outcome
    assert said in done["reason"]
    assert account.sent == []
    assert "A talk" in done["evidence"].get("lost", "")


def test_an_original_found_again_by_the_second_look_is_not_reported_lost(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    _on_listing_number(account, 2, lambda: account.holding["nb-a"].append(PAGE))

    done = _check(vault, account)

    assert done["outcome"] == "healthy"
    assert "lost" not in done["evidence"]
    assert account.sent == []


def test_a_first_look_that_failed_reports_no_loss(vault: Path) -> None:
    _note(vault, "a", "nb-a")
    account = Account(nb_a=[TALK])
    account.failing = {"sources"}

    done = _check(vault, account)

    assert done["outcome"] == "retry"
    assert "lost" not in done["evidence"]
