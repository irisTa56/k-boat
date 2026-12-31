"""Behavior tests for draining the whole queue (`kboat.ingest.drain`)."""

import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from kboat.ingest.drain import drain
from kboat.ingest.page import build_client
from kboat.lock import vault_lock
from kboat.naming import note_slug
from kboat.nblm import Held, Waited, WaitStatus
from kboat.repos.gather import Verdict

from .world import SLUG, URL, WALL, World


@pytest.fixture
def queue(world: World) -> World:
    (world.vault / "Queue").mkdir()
    return world


def _capture(world: World, n: int, url: str, title: str = "a link") -> Path:
    path = world.vault / "Queue" / f"kboat-queue-{n}.md"
    path.write_text(f"[{title}]({url})\n")
    return path


def _drain(
    world: World, *, seconds: float = 300, gathered: dict[str, Any] | None = None
) -> dict[str, Any]:
    def gather(url: str, **_kw: Any) -> dict[str, Any]:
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


def test_a_queue_that_cannot_be_read_still_lets_the_backfill_run(world: World) -> None:
    world.put_note(notebooklm_id="nb-0")
    world.nblm.earlier = {"nb-0": (Held("s", "web_page", URL, "Old"),)}

    report = _drain(world)

    assert report["unread"] is True
    assert [a["path"] for a in report["anomalies"]] == ["Queue"]
    assert [b["outcome"] for b in report["backfill"]] == ["filled"]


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
    queue.put_note(url="https://example.com/else", notebooklm_id="nb-0")
    queue.nblm.earlier = {"nb-0": (Held("s", "web_page", URL, "Old"),)}

    report = _drain(queue, seconds=0)

    assert _outcomes(report) == [("retry", "kept")]
    assert "time" in report["captures"][0]["reason"]
    assert [b["outcome"] for b in report["backfill"]] == ["retry"]
    assert path.exists()
    assert queue.requests == []


def test_no_repository_is_catalogued_past_the_time_limit(queue: World) -> None:
    path = _capture(queue, 1, REPO)

    report = _drain(queue, gathered=GATHERED, seconds=0)

    assert _outcomes(report) == [("retry", "kept")]
    assert report["repos"] == []
    assert path.exists()


# The backfill


def test_a_source_whose_note_names_a_key_twice_is_left_for_a_person(queue: World) -> None:
    queue.put_note(notebooklm_id="nb-0")
    path = queue.vault / "Sources" / f"{SLUG}.md"
    path.write_text(path.read_text().replace("title: Old", "title: Old\ntitle: Older"))

    (done,) = _drain(queue)["backfill"]

    assert (done["slug"], done["outcome"]) == (SLUG, "needs_human")
    assert "title" in done["reason"]


def test_a_backfill_reports_its_calls(queue: World) -> None:
    queue.put_note(notebooklm_id="nb-0")
    queue.nblm.earlier = {"nb-0": (Held("s", "web_page", URL, "Old"),)}

    (done,) = _drain(queue)["backfill"]

    assert [c["purpose"] for c in done["calls"]] == ["describe"]


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_vault_held_throughout_loses_nothing(queue: World) -> None:
    path = _capture(queue, 1, URL)
    queue.answers["article"] = WALL

    with vault_lock(queue.vault):
        report = _drain(queue)

    assert _outcomes(report) == [("retry", "kept")]
    assert path.exists()
