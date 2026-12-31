"""Behavior tests for the NotebookLM layer (`kboat.nblm`).

The service is what lies outside the system, and it is replaced at two depths. Most
tests put a fake client in the library's place, to choose what the service answers.
The contract tests run the library's own client with every HTTP request refused: a fake
would go on answering to a call a release had removed or deprecated.
"""

import asyncio
import json
from collections.abc import AsyncGenerator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from notebooklm import (
    Artifact,
    ArtifactNotReadyError,
    ArtifactType,
    AuthTokens,
    ChatGoal,
    GenerationState,
    GenerationStatus,
    NotebookLMClient,
    RateLimitError,
    Source,
    SourceGuide,
    SourceNotFoundError,
    SourceProcessingError,
    SourceStatus,
    SourceTimeoutError,
    UnknownArtifactUserState,
)
from notebooklm import Notebook as LibraryNotebook
from notebooklm.options import ClientConfig, RetryOptions

from kboat.nblm import (
    Guide,
    Held,
    Notebook,
    NotebookLM,
    NotebookLMError,
    NotebookLMUnavailableError,
    Output,
    RefusedUrlError,
    Waited,
    WaitStatus,
    open_notebooklm,
)

# A 0.x minor may remove what the one before it deprecated, and Dependabot's update
# merges on green, so the deprecation has to be what turns CI red.
pytestmark = pytest.mark.filterwarnings("error::DeprecationWarning")

NB = "11111111-1111-1111-1111-111111111111"
SRC = "22222222-2222-2222-2222-222222222222"
URL = "https://example.com/post"
PDF = Path(__file__).parent / "ingest" / "title.pdf"

OPERATIONS: dict[str, Callable[[NotebookLM], object]] = {
    "create_notebook": lambda n: n.create_notebook("title"),
    "delete_notebook": lambda n: n.delete_notebook(NB),
    "set_persona": lambda n: n.set_persona(NB),
    "add_url": lambda n: n.add_url(NB, URL),
    "add_pdf": lambda n: n.add_pdf(NB, PDF),
    "sources": lambda n: n.sources(NB),
    "add_text": lambda n: n.add_text(NB, "title", "text"),
    "delete_source": lambda n: n.delete_source(NB, SRC),
    "notebooks": lambda n: n.notebooks(),
    "wait": lambda n: n.wait(NB, SRC),
    "fulltext": lambda n: n.fulltext(NB, SRC),
    "guide": lambda n: n.guide(NB, SRC),
    "history": lambda n: n.history(NB),
    "summary": lambda n: n.summary(NB),
    "outputs": lambda n: n.outputs(NB),
    "make_quiz": lambda n: n.make_quiz(NB),
    "questions": lambda n: n.questions(NB, "q"),
    "make_infographic": lambda n: n.make_infographic(NB),
    "infographic": lambda n: n.infographic(NB),
}


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Refuse every HTTP request before it leaves; the hosts asked for are returned."""
    hosts: list[str] = []

    async def refuse(_self: object, request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        raise httpx.ConnectError("refused by the test", request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    return hosts


def _signed_in() -> NotebookLMClient:
    auth = AuthTokens(cookies={("SID", ".google.com", "/"): "x"}, csrf_token="x", session_id="x")
    # The shipped retries would spend their backoff on a refusal that never clears.
    retry = RetryOptions(rate_limit_max_retries=0, server_error_max_retries=0)
    return NotebookLMClient(auth, config=ClientConfig(retry=retry))


def test_the_contract_covers_every_operation() -> None:
    assert set(OPERATIONS) == {n for n in vars(NotebookLM) if not n.startswith("_")}


@pytest.mark.parametrize("operation", OPERATIONS.values(), ids=OPERATIONS)
def test_the_installed_library_takes_the_call_without_a_deprecation(
    operation: Callable[[NotebookLM], object],
    refused: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(NotebookLMClient, "from_storage", _signed_in)

    with open_notebooklm() as nblm, pytest.raises(NotebookLMError):
        operation(nblm)

    assert refused, "the call never reached the service"


@pytest.mark.parametrize(
    ("name", "api", "first", "answer"),
    [
        ("make_quiz", "settings", "get_output_language", "ja"),
        ("make_infographic", "settings", "get_output_language", "ja"),
        ("infographic", "artifacts", "list", [Artifact("i", "Picture", 7, 3)]),
    ],
)
def test_the_installed_library_takes_the_second_call_too(
    name: str,
    api: str,
    first: str,
    answer: object,
    refused: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The refusal of the first would hide it.
    def from_storage() -> NotebookLMClient:
        client = _signed_in()
        monkeypatch.setattr(getattr(client, api), first, AsyncMock(return_value=answer))
        return client

    monkeypatch.setattr(NotebookLMClient, "from_storage", from_storage)

    with open_notebooklm() as nblm, pytest.raises(NotebookLMError):
        OPERATIONS[name](nblm)

    assert refused, "the call never reached the service"


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """A fake library client in the opened one's place, its async operations mocked."""
    client = MagicMock()
    for api, names in {
        client.notebooks: ("create", "delete", "list", "get_summary"),
        client.chat: ("configure", "get_history"),
        client.settings: ("get_output_language",),
        client.artifacts: (
            "list",
            "generate_quiz",
            "download_quiz",
            "generate_infographic",
            "download_infographic",
        ),
        client.sources: (
            "add_url",
            "add_file",
            "add_text",
            "delete",
            "list",
            "wait_until_ready",
            "get_fulltext",
            "get_guide",
        ),
    }.items():
        for name in names:
            setattr(api, name, AsyncMock())

    @asynccontextmanager
    async def from_storage() -> AsyncGenerator[MagicMock]:
        yield client

    monkeypatch.setattr(NotebookLMClient, "from_storage", from_storage)
    return client


def test_a_ready_source_says_what_notebooklm_typed_it(service: MagicMock) -> None:
    service.sources.wait_until_ready.return_value = Source(id=SRC, _type_code=3)

    with open_notebooklm() as nblm:
        waited = nblm.wait(NB, SRC)

    assert waited == Waited(WaitStatus.READY, "pdf")


def test_a_wait_gives_up_when_its_caller_said_to(service: MagicMock) -> None:
    service.sources.wait_until_ready.return_value = Source(id=SRC, _type_code=3)

    with open_notebooklm() as nblm:
        nblm.wait(NB, SRC)
        nblm.wait(NB, SRC, timeout=5)

    # The library's own default is longer than the 90 seconds the procedure allows.
    given = [c.kwargs for c in service.sources.wait_until_ready.await_args_list]
    assert given == [{"timeout": 90}, {"timeout": 5}]


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (SourceProcessingError(SRC), WaitStatus.ERROR),
        (SourceNotFoundError(SRC), WaitStatus.NOT_FOUND),
        (SourceTimeoutError(SRC, 90), WaitStatus.TIMEOUT),
    ],
)
def test_the_ways_a_wait_ends_unready_stay_apart(
    service: MagicMock, error: Exception, status: WaitStatus
) -> None:
    service.sources.wait_until_ready.side_effect = error

    with open_notebooklm() as nblm:
        assert nblm.wait(NB, SRC) == Waited(status, None)


def test_a_wait_that_could_not_be_made_is_no_verdict_on_the_source(service: MagicMock) -> None:
    service.sources.wait_until_ready.side_effect = RateLimitError("slow down")

    with open_notebooklm() as nblm, pytest.raises(RateLimitError):
        nblm.wait(NB, SRC)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/a",
        "https:///no-host",
        "http://[broken",
        "http:// /blank-host",
        "http:// localhost/",
        "http://localhost:8080/",
        "http://LOCALHOST./",
        "http://printer.localhost/",
        "http://localhost.localdomain/",
        "http://127.0.0.1/",
        "http://127.1/",
        "http://2130706433/",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest",
        "http://0.0.0.0/",
        "http://[::1]/",
        "http://[::ffff:10.0.0.1]/",
    ],
)
def test_a_url_that_names_no_public_page_is_refused_unsent(service: MagicMock, url: str) -> None:
    with open_notebooklm() as nblm, pytest.raises(RefusedUrlError):
        nblm.add_url(NB, url)

    service.sources.add_url.assert_not_called()


@pytest.mark.parametrize("url", [URL, "http://example.com:8080/a", "https://8.8.8.8/"])
def test_a_public_url_is_added_as_it_stands(service: MagicMock, url: str) -> None:
    service.sources.add_url.return_value = Source(id=SRC)

    with open_notebooklm() as nblm:
        assert nblm.add_url(NB, url) == SRC

    service.sources.add_url.assert_awaited_once_with(NB, url)


def test_a_pdf_is_uploaded_as_one(service: MagicMock) -> None:
    service.sources.add_file.return_value = Source(id=SRC)

    with open_notebooklm() as nblm:
        assert nblm.add_pdf(NB, PDF) == SRC

    service.sources.add_file.assert_awaited_once_with(NB, PDF, "application/pdf")


def test_a_text_is_added_under_its_title(service: MagicMock) -> None:
    service.sources.add_text.return_value = Source(id=SRC)

    with open_notebooklm() as nblm:
        assert nblm.add_text(NB, "題", "body") == SRC

    service.sources.add_text.assert_awaited_once_with(NB, "題", "body")


def test_a_notebooks_sources_are_listed_with_what_tells_them_apart(service: MagicMock) -> None:
    service.sources.list.return_value = [
        Source(id=SRC, url=URL, title="題\ud83d", _type_code=5),
        Source(id="another", _type_code=3),
    ]

    with open_notebooklm() as nblm:
        assert nblm.sources(NB) == (
            Held(SRC, "web_page", URL, "題?"),
            Held("another", "pdf", None, ""),
        )


def test_a_source_notebooklm_could_not_process_is_listed_as_failed(service: MagicMock) -> None:
    service.sources.list.return_value = [
        Source(id=SRC, url=URL, _type_code=5, status=SourceStatus.ERROR),
        Source(id="another", url=URL, _type_code=5, status=SourceStatus.PROCESSING),
    ]

    with open_notebooklm() as nblm:
        assert [s.failed for s in nblm.sources(NB)] == [True, False]


def test_a_listing_with_an_unreadable_row_is_an_error(service: MagicMock) -> None:
    """Skipped, the row could be the original, and its notebook would read as without one."""
    service.sources.list.return_value = []

    with open_notebooklm() as nblm:
        nblm.sources(NB)

    service.sources.list.assert_awaited_once_with(NB, strict=True)


def test_a_source_is_deleted_from_the_notebook_named(service: MagicMock) -> None:
    with open_notebooklm() as nblm:
        nblm.delete_source(NB, SRC)

    service.sources.delete.assert_awaited_once_with(NB, SRC)


def test_the_accounts_notebooks_are_listed_with_whose_they_are(service: MagicMock) -> None:
    service.notebooks.list.return_value = [
        LibraryNotebook(id=NB, title="題\ud83d"),
        LibraryNotebook(id="nb-2", title="Shared", is_owner=False),
    ]

    with open_notebooklm() as nblm:
        assert nblm.notebooks() == (Notebook(NB, "題?", True), Notebook("nb-2", "Shared", False))


def test_what_notebooklm_wrote_comes_back_fit_for_a_note(service: MagicMock) -> None:
    # Half an astral character, which UTF-8 cannot encode: the note write would fail.
    half = "a\ud83d"
    service.sources.get_fulltext.return_value = MagicMock(content=half)
    service.sources.get_guide.return_value = SourceGuide(half, (half, "題"))
    service.chat.get_history.return_value = [(half, "答"), ("問", half)]
    service.notebooks.get_summary.return_value = half

    with open_notebooklm() as nblm:
        assert nblm.fulltext(NB, SRC) == "a?"
        assert nblm.guide(NB, SRC) == Guide("a?", ("a?", "題"))
        assert nblm.history(NB) == (("a?", "答"), ("問", "a?"))
        assert nblm.summary(NB) == "a?"


def test_a_long_chat_is_asked_for_whole(service: MagicMock) -> None:
    service.chat.get_history.return_value = []

    with open_notebooklm() as nblm:
        nblm.history(NB)

    # The library's limit counts single messages, and it drops the older ones unsaid.
    asked = service.chat.get_history.await_args
    limit = asked.kwargs.get("limit", asked.args[1] if len(asked.args) > 1 else 100)
    assert limit >= 1000


def test_threads_share_the_one_client(service: MagicMock) -> None:
    """Every call runs on the loop that opened the client, whichever thread makes it."""
    loops: list[asyncio.AbstractEventLoop] = []

    async def create(title: str) -> MagicMock:
        loops.append(asyncio.get_running_loop())
        await asyncio.sleep(0)
        return MagicMock(id=title)

    service.notebooks.create = create

    with open_notebooklm() as nblm, ThreadPoolExecutor(3) as pool:
        ids = list(pool.map(nblm.create_notebook, ["a", "b", "c"]))

    assert ids == ["a", "b", "c"]
    assert len(loops) == 3 and len(set(loops)) == 1


def test_no_stored_login_is_one_error_naming_the_cause(
    refused: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOTEBOOKLM_HOME", str(tmp_path))

    with pytest.raises(NotebookLMUnavailableError, match="FileNotFoundError"), open_notebooklm():
        pytest.fail("opened without a login")


def test_an_unreachable_service_is_the_same_error(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def from_storage() -> AsyncGenerator[None]:
        raise httpx.ConnectError("no route")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(NotebookLMClient, "from_storage", from_storage)

    with pytest.raises(NotebookLMUnavailableError, match="no route"), open_notebooklm():
        pytest.fail("opened without a service")


def test_an_error_of_the_callers_own_passes_through(service: MagicMock) -> None:
    with pytest.raises(OSError, match="disk full"), open_notebooklm():
        raise OSError("disk full")


def test_the_persona_set_is_the_one_the_procedure_shows(service: MagicMock) -> None:
    procedures = Path(__file__).parents[3] / "skills/kboat-notes/references/procedures.md"
    section = procedures.read_text().split("## Procedure: set the notebook chat persona")[1]
    shown = section.split("```text\n")[1].split("\n```")[0]

    with open_notebooklm() as nblm:
        nblm.set_persona(NB)

    service.chat.configure.assert_awaited_once_with(NB, goal=ChatGoal.CUSTOM, custom_prompt=shown)


def test_a_quiz_is_in_the_language_of_the_account(service: MagicMock) -> None:
    service.settings.get_output_language.return_value = "ja"
    generate = service.artifacts.generate_quiz
    generate.return_value = GenerationStatus("made", GenerationState.PENDING)

    with open_notebooklm() as nblm:
        assert nblm.make_quiz(NB) == "made"

    assert generate.await_args.kwargs["language"] == "ja"


def test_a_quiz_that_failed_at_once_still_gives_its_id(service: MagicMock) -> None:
    # By the id its caller finds out that the quiz failed, and has it made again.
    failed = GenerationStatus("quiz-1", GenerationState.FAILED)
    service.artifacts.generate_quiz.return_value = failed

    with open_notebooklm() as nblm:
        assert nblm.make_quiz(NB) == "quiz-1"


def test_an_output_carries_how_it_stands_and_the_record_of_its_answers(service: MagicMock) -> None:
    raw = [None, None, None, None, True]
    service.artifacts.list.return_value = [
        Artifact("q", "Quiz", 4, 3, _variant=2, user_state=UnknownArtifactUserState(raw)),
        Artifact("i", "Picture", 7, 4),
    ]

    with open_notebooklm() as nblm:
        assert nblm.outputs(NB) == (
            Output("q", "completed", raw),
            Output("i", "failed"),
        )


def test_a_quizs_questions_come_with_their_answers(service: MagicMock) -> None:
    asked = {"type": "multiple_choice", "question": "ページ\ud83d", "answerOptions": []}

    async def download(notebook_id: str, path: str, artifact_id: str, output_format: str) -> str:
        assert (notebook_id, artifact_id, output_format) == (NB, "q", "json")
        Path(path).write_text(json.dumps({"title": "Quiz", "questions": [asked]}), encoding="utf-8")
        return path

    service.artifacts.download_quiz.side_effect = download

    with open_notebooklm() as nblm:
        [got] = nblm.questions(NB, "q")

    assert got["type"] == "multiple_choice"
    # Fit for a prompt and a note, which a lone surrogate is not.
    assert got["question"].encode().decode().startswith("ページ")


@pytest.mark.parametrize("kept", ["{}", '{"questions": []}', '{"questions": [1]}', "[]", "no"])
def test_a_quiz_in_no_shape_known_is_an_error(service: MagicMock, kept: str) -> None:
    async def download(notebook_id: str, path: str, **_: str) -> str:
        Path(path).write_text(kept, encoding="utf-8")
        return path

    service.artifacts.download_quiz.side_effect = download

    with open_notebooklm() as nblm, pytest.raises(NotebookLMError):
        nblm.questions(NB, "q")


def test_an_infographic_is_asked_for_in_the_account_s_language(service: MagicMock) -> None:
    service.settings.get_output_language.return_value = "ja"

    with open_notebooklm() as nblm:
        nblm.make_infographic(NB)

    generate = service.artifacts.generate_infographic
    assert (generate.await_args.args, generate.await_args.kwargs) == ((NB,), {"language": "ja"})


def test_the_infographic_comes_as_its_image(service: MagicMock) -> None:
    async def download(notebook_id: str, path: str) -> str:
        Path(path).write_bytes(b"image")
        return path

    service.artifacts.list.return_value = [Artifact("i", "Picture", 7, 3)]
    service.artifacts.download_infographic.side_effect = download

    with open_notebooklm() as nblm:
        assert nblm.infographic(NB) == b"image"


def test_a_notebook_that_holds_no_infographic_gives_none(service: MagicMock) -> None:
    async def listed(_: str, kind: ArtifactType | None = None) -> list[Artifact]:
        return [] if kind is ArtifactType.INFOGRAPHIC else [Artifact("q", "Quiz", 4, 3, _variant=2)]

    service.artifacts.list.side_effect = listed

    with open_notebooklm() as nblm:
        assert nblm.infographic(NB) is None


@pytest.mark.parametrize("status", [1, 2, 4], ids=["pending", "processing", "failed"])
def test_an_infographic_not_finished_is_told_apart_from_none(
    service: MagicMock, status: int
) -> None:
    service.artifacts.list.return_value = [Artifact("i", "Picture", 7, status)]
    service.artifacts.download_infographic.side_effect = ArtifactNotReadyError("infographic")

    with open_notebooklm() as nblm, pytest.raises(NotebookLMError):
        nblm.infographic(NB)
