"""Behavior tests for draining the whole queue (`kboat.ingest.drain`)."""

import json
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from kboat.ingest import scheduled
from kboat.ingest.drain import drain
from kboat.ingest.page import build_client
from kboat.lock import vault_lock
from kboat.model_call import RunOutput
from kboat.naming import note_slug
from kboat.nblm import Held, NotebookLMError, Waited, WaitStatus
from kboat.repos.gather import Verdict
from kboat.routine.phase import Ended

from .world import SLUG, URL, WALL, World


@pytest.fixture
def queue(world: World) -> World:
    (world.vault / "Queue").mkdir()
    (world.vault / "Repos").mkdir()
    return world


def _capture(world: World, n: int, url: str, title: str = "a link") -> Path:
    path = world.vault / "Queue" / f"kboat-queue-{n}.md"
    path.write_text(f"[{title}]({url})\n")
    return path


def _drain(
    world: World, *, seconds: float = 300, gathered: dict[str, Any] | None = None
) -> dict[str, Any]:
    def gather(url: str, **_kw: Any) -> dict[str, Any]:
        world.requests.append(url)
        assert gathered is not None, f"gather was asked about {url}"
        return gathered

    def site(request: httpx.Request) -> httpx.Response:
        world.requests.append(str(request.url))
        return world.answer(request)

    with build_client(transport=httpx.MockTransport(site)) as http:
        report, unread = drain(
            world.vault,
            today="2026-12-19",
            http=http,
            nblm=world.nblm,
            runner=world,
            gather=gather,
            seconds=seconds,
        )
    return {**report, "unread": unread}


def _outcomes(report: dict[str, Any]) -> list[tuple[str, str]]:
    return [(i["outcome"], i["capture"]) for i in report["captures"]]


def _failed(world: World, path: Path) -> bool:
    """Whether the capture was put aside, where the next run does not take it."""
    return (world.vault / "Queue" / "Failed" / path.name).exists()


def test_every_capture_is_ingested_and_removed(queue: World) -> None:
    paths = [_capture(queue, n, f"https://example.com/{n}") for n in range(6)]

    report = _drain(queue)

    assert _outcomes(report) == [("ingested", "removed")] * 6
    # In the queue's order, whichever ended first.
    assert [i["path"] for i in report["captures"]] == [f"Queue/{p.name}" for p in paths]
    assert not any(p.exists() for p in paths)
    assert len(queue.nblm.made) == 6
    first = report["captures"][0]
    assert first["url"] == "https://example.com/0"
    assert first["evidence"]["title"] == "A post"
    assert [c["purpose"] for c in first["calls"]] == ["title", "article", "describe"]


def test_no_more_than_four_are_worked_at_once(queue: World) -> None:
    for n in range(8):
        _capture(queue, n, f"https://example.com/{n}")
    at_once, most, lock = 0, 0, threading.Lock()
    plain = queue.answer

    def slow(request: httpx.Request) -> httpx.Response:
        nonlocal at_once, most
        with lock:
            at_once += 1
            most = max(most, at_once)
        time.sleep(0.05)
        with lock:
            at_once -= 1
        return plain(request)

    queue.answer = slow

    _drain(queue)

    assert most == 4


def test_two_captures_of_one_page_make_one_notebook(queue: World) -> None:
    _capture(queue, 1, URL)
    _capture(queue, 2, URL + "?utm_source=x")

    report = _drain(queue)

    assert _outcomes(report) == [("ingested", "removed"), ("already_ingested", "removed")]
    assert len(queue.nblm.made) == 1


@pytest.mark.parametrize("status", [WaitStatus.TIMEOUT, WaitStatus.ERROR])
def test_a_capture_is_removed_only_where_a_note_settles_it(
    queue: World, status: WaitStatus
) -> None:
    path = _capture(queue, 1, URL)
    queue.nblm.waited = Waited(status, None)

    report = _drain(queue)

    settled = status is WaitStatus.ERROR
    expected = ("blocked", "removed") if settled else ("retry", "failed")
    assert _outcomes(report) == [expected]
    assert not path.exists()
    assert _failed(queue, path) is not settled


def test_a_capture_that_could_not_be_removed_says_so(queue: World) -> None:
    path = _capture(queue, 1, URL)
    real = queue.nblm.guide

    def guide(notebook_id: str, source_id: str) -> Any:
        # Something takes the file's place, which deleting a file cannot answer.
        path.unlink()
        path.mkdir()
        return real(notebook_id, source_id)

    queue.nblm.guide = guide

    (done,) = _drain(queue)["captures"]

    assert (done["outcome"], done["capture"]) == ("ingested", "stuck")
    assert any("capture" in w for w in done["warnings"])


def test_a_capture_put_aside_is_tried_again_only_once_put_back(queue: World) -> None:
    path = _capture(queue, 1, URL)
    queue.nblm.failing = {"create_notebook"}
    _drain(queue)
    queue.nblm.failing = set()

    assert _drain(queue)["captures"] == []

    (queue.vault / "Queue" / "Failed" / path.name).rename(path)
    assert _outcomes(_drain(queue)) == [("ingested", "removed")]


def test_a_failed_capture_that_could_not_be_put_aside_says_so(queue: World) -> None:
    path = _capture(queue, 1, URL)
    (queue.vault / "Queue" / "Failed").write_text("a file where the folder should be")
    queue.nblm.failing = {"create_notebook"}

    (done,) = _drain(queue)["captures"]

    assert (done["outcome"], done["capture"]) == ("retry", "stuck")
    assert any("put aside" in w for w in done["warnings"])
    assert path.exists()


def test_a_capture_deleted_while_a_failing_ingest_was_under_way_is_absent(queue: World) -> None:
    path = _capture(queue, 1, URL)

    def create_notebook(title: str) -> str:
        path.unlink()
        raise NotebookLMError("create_notebook refused")

    queue.nblm.create_notebook = create_notebook

    (done,) = _drain(queue)["captures"]

    assert done["capture"] == "absent"
    assert not any("put aside" in w for w in done["warnings"])


def test_a_capture_file_that_cannot_be_read_stays_queued_and_is_told(queue: World) -> None:
    path = _capture(queue, 1, URL)
    path.chmod(0o000)
    try:
        report = _drain(queue)
    finally:
        for held in (path, queue.vault / "Queue" / "Failed" / path.name):
            if held.exists():
                held.chmod(0o644)

    assert queue.requests == []
    assert path.exists()
    # Whichever part of the report names it, it says why.
    told = [e for part in ("captures", "repos", "anomalies") for e in report[part]]
    (entry,) = [e for e in told if e["path"] == f"Queue/{path.name}"]
    assert "Permission denied" in json.dumps(entry)


def test_one_capture_that_breaks_costs_only_itself(queue: World) -> None:
    broken = _capture(queue, 1, "https://example.com/broken")
    _capture(queue, 2, URL)
    plain = queue.answer

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/broken":
            raise RuntimeError("a bug")
        return plain(request)

    queue.answer = answer

    report = _drain(queue)

    assert _outcomes(report) == [("needs_human", "failed"), ("ingested", "removed")]
    assert "a bug" in report["captures"][0]["reason"]
    assert _failed(queue, broken)


@pytest.mark.parametrize(
    "body", ["no link", "[x](https://example.com/`id`)", "[x](https://example.com:99999/a)"]
)
def test_a_capture_with_no_usable_url_is_left_for_a_person(queue: World, body: str) -> None:
    path = _capture(queue, 1, URL)
    path.write_text(body)

    report = _drain(queue)

    assert _outcomes(report) == [("needs_human", "failed")]
    assert report["captures"][0]["reason"]
    assert _failed(queue, path)


def test_what_is_not_a_capture_is_an_anomaly_left_unread(queue: World) -> None:
    (queue.vault / "Queue" / "mine.md").write_text(f"[x]({URL})")

    report = _drain(queue)

    assert report["captures"] == []
    assert [a["path"] for a in report["anomalies"]] == ["Queue/mine.md"]


def test_a_queue_that_cannot_be_read_is_no_empty_one(queue: World) -> None:
    (queue.vault / "Queue").rmdir()

    report = _drain(queue)

    assert report["unread"] is True
    assert [a["path"] for a in report["anomalies"]] == ["Queue"]


@contextmanager
def _unwritable(folder: Path, condition: str) -> Generator[None]:
    """The folder, empty until now, as one no note or file can be written into."""
    if condition == "refused":
        folder.chmod(0o000)
        try:
            yield
        finally:
            folder.chmod(0o755)
        return
    folder.rmdir()
    if condition == "a file":
        folder.write_text("a file where the folder should be")
    yield


@pytest.mark.parametrize("condition", ["absent", "a file", "refused"])
@pytest.mark.parametrize("folder", ["Sources", "Repos", "PDFs"])
def test_a_folder_an_ingest_writes_into_being_unusable_leaves_the_queue_as_it_is(
    queue: World, folder: str, condition: str
) -> None:
    paths = [_capture(queue, 1, URL), _capture(queue, 2, REPO)]

    with _unwritable(queue.vault / folder, condition):
        report = _drain(queue, gathered=GATHERED)

    assert [p.exists() for p in paths] == [True, True]
    assert queue.requests == []
    assert (queue.nblm.made, queue.nblm.deleted) == ({}, [])
    if condition == "absent":
        assert not (queue.vault / folder).exists()
    assert folder in [a["path"] for a in report["anomalies"]]
    assert report["unread"] is True


def test_an_earlier_source_without_its_description_is_left_as_it_is(queue: World) -> None:
    queue.put_note(notebooklm_id="nb-0")
    queue.nblm.earlier = {"nb-0": (Held("s", "web_page", URL, "Old"),)}
    before = queue.note()

    assert _drain(queue) == {"captures": [], "repos": [], "anomalies": [], "unread": False}
    assert queue.note() == before


# GitHub


REPO = "https://github.com/a/b"
GATHERED = {
    "url": REPO,
    "slug": note_slug(REPO),
    "title": "a/b",
    "status": Verdict.OK,
    "fields": {"description": "", "language": [], "topics": [], "status": "recent"},
    "readme_excerpt": "",
    "readme_error": None,
}


def test_a_repository_is_catalogued_and_its_capture_removed(queue: World) -> None:
    path = _capture(queue, 1, REPO)

    report = _drain(queue, gathered=GATHERED)

    (done,) = report["repos"]
    assert [c["purpose"] for c in done.pop("calls")] == ["classify_repo"]
    assert done == {
        "path": "Queue/kboat-queue-1.md",
        "url": REPO,
        "slug": note_slug(REPO),
        "outcome": "created",
        "reason": None,
        "warnings": [],
        "capture": "removed",
    }
    assert report["captures"] == []
    assert not path.exists()
    assert (queue.vault / "Repos" / f"{note_slug(REPO)}.md").exists()


def test_a_repository_the_model_did_not_judge_puts_its_capture_aside(queue: World) -> None:
    path = _capture(queue, 1, REPO)
    queue.answers["classify_repo"] = "overloaded"

    (done,) = _drain(queue, gathered=GATHERED)["repos"]

    assert (done["outcome"], done["capture"]) == ("retry", "failed")
    assert _failed(queue, path)


def test_a_repository_that_breaks_the_code_stops_no_other_capture(queue: World) -> None:
    _capture(queue, 1, REPO)
    _capture(queue, 2, URL)

    report = _drain(queue, gathered={**GATHERED, "fields": None})

    assert [(r["outcome"], r["capture"]) for r in report["repos"]] == [("needs_human", "failed")]
    assert _outcomes(report) == [("ingested", "removed")]


@pytest.mark.parametrize(
    "verdict", [Verdict.SKIP_NOT_A_REPO, Verdict.SKIP_NO_SUCH_REPO, Verdict.SOURCE_FILE]
)
def test_a_github_link_that_is_no_repository_is_a_source(queue: World, verdict: Verdict) -> None:
    _capture(queue, 1, "https://github.com/a/b/raw/main/x.md")

    (done,) = _drain(queue, gathered={"url": URL, "status": verdict})["captures"]

    assert (done["url"], done["slug"], done["outcome"]) == (URL, SLUG, "ingested")
    # gh answers so for a repository this login may not see, too.
    told = any("github.com/a/b" in w for w in done["warnings"])
    assert told is (verdict is Verdict.SKIP_NO_SUCH_REPO)


@pytest.mark.parametrize(
    ("verdict", "outcome"),
    [(Verdict.ERROR_META, "retry"), (Verdict.DEFECT_PAYLOAD, "needs_human")],
)
def test_a_repository_gh_could_not_describe_puts_its_capture_aside(
    queue: World, verdict: Verdict, outcome: str
) -> None:
    path = _capture(queue, 1, "https://www.github.com/a/b")

    report = _drain(
        queue, gathered={"url": "https://github.com/a/b", "status": verdict, "error": "HTTP 502"}
    )

    (done,) = report["repos"]
    assert (done["outcome"], done["capture"]) == (outcome, "failed")
    assert "HTTP 502" in done["reason"]
    assert _failed(queue, path)


# The time limit


def test_nothing_is_started_past_the_time_limit(queue: World) -> None:
    path = _capture(queue, 1, URL)

    report = _drain(queue, seconds=0)

    assert _outcomes(report) == [("retry", "kept")]
    assert "time" in report["captures"][0]["reason"]
    assert path.exists()
    assert queue.requests == []


def test_no_repository_is_catalogued_past_the_time_limit(queue: World) -> None:
    path = _capture(queue, 1, REPO)

    report = _drain(queue, gathered=GATHERED, seconds=0)

    assert _outcomes(report) == [("retry", "kept")]
    assert report["repos"] == []
    assert path.exists()


@contextmanager
def _held_elsewhere(vault: Path) -> Generator[None]:
    """A writer's `vault_lock` while another holds the vault, which lets go once refused."""
    with vault_lock(vault), vault_lock(vault, wait_s=0):
        yield


@pytest.mark.parametrize(
    ("url", "part", "writer"),
    [
        pytest.param(URL, "captures", "kboat.ingest.run", id="web page"),
        pytest.param(REPO, "repos", "kboat.repos.catalogue", id="repository"),
    ],
)
def test_a_capture_whose_note_a_held_vault_refused_stays_queued(
    queue: World, monkeypatch: pytest.MonkeyPatch, url: str, part: str, writer: str
) -> None:
    path = _capture(queue, 1, url)
    # The note's write alone is refused: the vault is free again for the capture file.
    monkeypatch.setattr(f"{writer}.vault_lock", _held_elsewhere)

    (done,) = _drain(queue, gathered=GATHERED if url == REPO else None)[part]

    assert "lock" in json.dumps(done)
    assert done["capture"] == "kept"
    assert path.exists()


@pytest.mark.parametrize(
    ("failing", "outcome"),
    [
        pytest.param(set(), "ingested", id="to be removed"),
        pytest.param({"create_notebook"}, "retry", id="to be put aside"),
    ],
)
def test_a_capture_file_a_held_vault_refused_to_take_out_stays_queued(
    queue: World, monkeypatch: pytest.MonkeyPatch, failing: set[str], outcome: str
) -> None:
    path = _capture(queue, 1, URL)
    queue.nblm.failing = failing
    # The capture file's write alone is refused: the vault was free for the note's.
    monkeypatch.setattr("kboat.queue.captures.vault_lock", _held_elsewhere)

    report = _drain(queue)

    assert _outcomes(report) == [(outcome, "kept")]
    assert path.exists()
    assert not _failed(queue, path)


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_vault_held_throughout_loses_nothing(queue: World) -> None:
    path = _capture(queue, 1, URL)
    queue.answers["article"] = WALL

    with vault_lock(queue.vault):
        report = _drain(queue)

    assert _outcomes(report) == [("retry", "kept")]
    assert path.exists()


# A stopped run


def _main_thread_calls() -> list[tuple[str, str]]:
    """The file and name of each function the main thread is in, innermost first."""
    frame = sys._current_frames()[threading.main_thread().ident or 0]
    calls = []
    while frame is not None:
        calls.append((frame.f_code.co_filename, frame.f_code.co_name))
        frame = frame.f_back
    return calls


def _blocked_on_workers() -> bool:
    calls = _main_thread_calls()
    # Starting a thread waits too, and an interrupt there would not be met in the run's wait.
    return calls[0] == (threading.__file__, "wait") and "start" not in [n for _, n in calls]


def _until(condition: Callable[[], bool], *, seconds: float) -> bool:
    end = time.monotonic() + seconds
    pause = threading.Event()
    while not condition():
        if time.monotonic() >= end:
            return False
        pause.wait(0.001)
    return True


@contextmanager
def _stoppable() -> Generator[Callable[[], None]]:
    """What a worker calls to stop the run that is waiting for it, as Ctrl-C does."""
    met, left = threading.Event(), threading.Event()

    def stop() -> None:
        assert _until(_blocked_on_workers, seconds=0.5), "the run is not waiting for its workers"
        signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGINT)
        met.wait(0.5)

        # The worker goes on only once the run has taken the stop in: it waits for this
        # thread to end, or is over.
        def taken_in() -> bool:
            return left.is_set() or (threading.__file__, "join") in _main_thread_calls()

        _until(taken_in, seconds=0.5)

    def interrupt(signum: int, frame: Any) -> None:
        met.set()
        signal.default_int_handler(signum, frame)

    before = set(threading.enumerate())
    previous = signal.signal(signal.SIGINT, interrupt)
    try:
        yield stop
    finally:
        left.set()
        # A process waits for its workers before it exits, so what they move counts too.
        for worker in set(threading.enumerate()) - before:
            worker.join(1)
        signal.signal(signal.SIGINT, previous)


def test_a_stopped_run_puts_no_capture_aside(queue: World) -> None:
    # Two captures of one page are worked in turn, so the first has failed before the stop.
    paths = [_capture(queue, 1, URL), _capture(queue, 2, URL + "?utm_source=x")]
    judged: list[str] = []
    plain = queue.run

    with _stoppable() as stop:

        def run(**kw: Any) -> RunOutput:
            if "verdict" not in kw["schema"]["properties"]:
                return plain(**kw)
            judged.append(kw["prompt"])
            if len(judged) == 1:
                return RunOutput(None, "s", 0.0, "overloaded")
            stop()
            return RunOutput(None, "s", 0.0, "interrupted")

        queue.run = run
        with pytest.raises(KeyboardInterrupt):
            _drain(queue)

    assert len(judged) == 2
    assert [(p.exists(), _failed(queue, p)) for p in paths] == [(True, False)] * 2


def test_a_capture_that_ended_unready_before_a_stop_is_told_of_by_the_next_run(
    queue: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One worker, so that the first capture has ended before the second is begun.
    monkeypatch.setattr("kboat.ingest.drain._WORKERS", 1)
    walled = _capture(queue, 1, URL)
    _capture(queue, 2, "https://example.com/other")
    queue.answers["article"] = WALL
    plain = queue.answer

    with _stoppable() as stop:

        def answer(request: httpx.Request) -> httpx.Response:
            if request.url.path != "/other":
                return plain(request)
            stop()
            raise httpx.ConnectError("interrupted", request=request)

        queue.answer = answer
        with pytest.raises(KeyboardInterrupt):
            _drain(queue)

    queue.answer = plain
    report = _drain(queue)

    told = [c["outcome"] for c in report["captures"] if c["url"] == URL]
    assert len(told) == 1, f"the next run does not tell of it: {report['captures']}"
    assert told[0] not in ("ingested", "already_ingested")
    assert not walled.exists()


# As the scheduled run reads it


def _stand_in_launch(world: World, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Run the scheduled run's processes here, and return the queue runs' reports as they come."""
    reports: list[dict[str, Any]] = []

    def launch(phase: str, _argv: list[str], *, seconds: float) -> Ended:
        report = None
        if phase == "ingest":
            report = json.loads(json.dumps(_drain(world, gathered=GATHERED))) | {"log": None}
            reports.append(report)
        return Ended(phase, phase, 0, report, "", None, seconds)

    monkeypatch.setattr(scheduled, "launch", launch)
    return reports


@pytest.mark.parametrize(
    ("failing", "answers", "line"),
    [
        pytest.param(None, {}, None, id="all ready"),
        pytest.param("guide", {}, scheduled.TO_CHECK, id="no summary"),
        pytest.param("create_notebook", {}, scheduled.TO_CHECK, id="a page put aside"),
        pytest.param(
            None, {"classify_repo": "overloaded"}, scheduled.TO_CHECK, id="a repository put aside"
        ),
    ],
)
def test_the_scheduled_run_tells_from_the_report_whether_all_is_ready(
    queue: World,
    monkeypatch: pytest.MonkeyPatch,
    failing: str | None,
    answers: dict[str, Any],
    line: str | None,
) -> None:
    _capture(queue, 1, URL)
    _capture(queue, 2, REPO)
    queue.nblm.failing |= {failing} if failing else set()
    queue.answers |= answers
    _stand_in_launch(queue, monkeypatch)

    assert scheduled.run(queue.vault, "2026-12-31") == line


@pytest.mark.parametrize(
    ("url", "part", "failing", "line"),
    [
        pytest.param(URL, "captures", set(), None, id="a page ready"),
        pytest.param(REPO, "repos", set(), None, id="a repository ready"),
        pytest.param(URL, "captures", {"guide"}, scheduled.TO_CHECK, id="no summary"),
    ],
)
def test_the_scheduled_run_tells_of_a_capture_a_held_vault_kept_only_for_its_own_warning(
    queue: World,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    part: str,
    failing: set[str],
    line: str | None,
) -> None:
    path = _capture(queue, 1, url)
    queue.nblm.failing = failing
    reports = _stand_in_launch(queue, monkeypatch)

    with monkeypatch.context() as held:
        held.setattr("kboat.queue.captures.vault_lock", _held_elsewhere)
        lines = [scheduled.run(queue.vault, "2026-12-31")]
        # A warning of its own is owed only at the run that met it.
        if line is None:
            lines.append(scheduled.run(queue.vault, "2026-12-31"))

    assert lines == [line] * len(lines)
    assert [r[part][0]["capture"] for r in reports] == ["kept"] * len(lines)
    assert path.exists()

    if line is None:
        assert scheduled.run(queue.vault, "2026-12-31") is None
        assert not path.exists()
