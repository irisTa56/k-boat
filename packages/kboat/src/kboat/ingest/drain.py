"""Drain the vault's queue.

Several captures are worked at once, and those of one page in turn, since the later one's
de-dup has to read the note the earlier one writes. Each is tried once: it is removed
where a note then stands for it, and put aside for a person where none does.

Nothing is started once the time limit has passed: the command this runs in is cut off
at a fixed time, and what is left waits in the queue for the next run.
"""

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from kboat.cli import scan_required_dir
from kboat.ingest.run import UNSETTLED, Ingest, Outcome, ingest_page
from kboat.judgement import Calls
from kboat.lock import HELD, VaultLockedError
from kboat.model_call import Runner
from kboat.naming import note_slug
from kboat.nblm import NotebookLM
from kboat.queue.captures import list_captures, put_aside, remove_capture
from kboat.repos.catalogue import CATALOGUED, Catalogued, catalogue
from kboat.repos.catalogue import Outcome as Ending
from kboat.repos.gather import Verdict
from kboat.run_report import broke
from kboat.schema import DIR_BY_TYPE, PDFS_DIR, QUEUE_DIR

_WORKERS = 4
# The folders a capture is ingested into.
_WRITTEN_DIRS = (DIR_BY_TYPE["source"], DIR_BY_TYPE["repo"], PDFS_DIR)
# The outcomes, of a source and of a repository, after which no note stands for the capture.
_NO_NOTE = UNSETTLED | (frozenset(Ending) - CATALOGUED)
_OUT_OF_TIME = "not started: the run's time limit had passed"


@dataclass
class _Capture:
    path: str
    url: str
    slug: str
    title: str
    # What was learned of it before it was ingested.
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Trial:
    """How one capture's ingest or cataloguing ended."""

    done: Ingest | Catalogued
    calls: list[dict[str, Any]]
    # What became of the capture; None until it is dealt with.
    capture: object = None


def is_github(url: str) -> bool:
    """Whether `url` is on GitHub, and so `kboat.repos.gather`'s to route first.

    Raises `ValueError` for a URL no parser can take.
    """
    return (urlsplit(url).hostname or "").removeprefix("www.") == "github.com"


def drain(
    vault: Path,
    *,
    today: str,
    http: httpx.Client,
    nblm: NotebookLM,
    runner: Runner,
    gather: Callable[..., dict[str, Any]],
    seconds: float,
) -> tuple[dict[str, Any], bool]:
    """The run's report, and whether the queue could not be taken up: it, or a folder a
    capture is ingested into, could not be read. No capture is tried then, since each would
    fail for what is wrong with the vault and be put aside.

    `gather` is `kboat.repos.gather.gather`. Nothing is started later than `seconds` from
    now. The caller must not hold the vault lock, which this takes for each write.

    The report's `captures` holds one entry for each capture but a repository's, in the
    queue's order: its `path`, how its ingest ended, its `calls`, and what became of the
    `capture`. That is `removed`, or `absent` where it was gone already; `failed` where it
    was put aside; `kept` where the next run takes it, as it was not started or another run
    held the vault; and `stuck` where it could not be taken out of the queue. A
    repository's is in `repos` instead, with the same keys but for how its cataloguing ended.
    """
    until = time.monotonic() + seconds
    listing, unread = list_captures(vault, QUEUE_DIR)
    trials: dict[str, _Trial] = {}
    files: list[dict[str, Any]] = listing["files"]  # ty: ignore[invalid-assignment]
    anomalies: list[dict[str, str]] = listing["anomalies"]  # ty: ignore[invalid-assignment]
    unusable = [a for d in _WRITTEN_DIRS for a in scan_required_dir(vault, d)[1]]
    if unread or unusable:
        return {"captures": [], "repos": [], "anomalies": [*anomalies, *unusable]}, True

    def routed(entry: dict[str, Any]) -> _Capture | Ingest | None:
        """The capture to ingest, or how it ended already; None for a repository, which is
        catalogued here."""
        path, url, title = entry["path"], entry["url"], entry["title"]
        if url is None:
            return _unstarted("", Outcome.NEEDS_HUMAN, f"no usable link: {entry['error']}")
        try:
            slug, github = note_slug(url), is_github(url)
        except ValueError as exc:
            return _unstarted(url, Outcome.NEEDS_HUMAN, f"not a usable URL: {exc}")
        if not github:
            return _Capture(path, url, slug, title)
        if time.monotonic() >= until:
            return _out_of_time(url)
        record = gather(url, today=date.fromisoformat(today))
        if record["status"] in (Verdict.OK, Verdict.ERROR_META, Verdict.DEFECT_PAYLOAD):
            add_repo(path, record)
            return None
        source = _Capture(path, record["url"], note_slug(record["url"]), title)
        if record["status"] == Verdict.SKIP_NO_SUCH_REPO:
            source.warnings.append(
                f"gh shows this login no repository at {url}, so it was read as a page"
            )
        return source

    def add_repo(path: str, record: dict[str, Any]) -> None:
        calls = Calls(runner)
        try:
            done = catalogue(record, vault=vault, today=today, calls=calls)
        except Exception as exc:  # noqa: BLE001
            done = Catalogued(record["url"], record["slug"], Ending.NEEDS_HUMAN, broke(exc))
        ended(path, done, calls.records)

    def ingest(capture: _Capture) -> None:
        calls = Calls(runner)
        if time.monotonic() >= until:
            done = _out_of_time(capture.url)
        else:
            try:
                done = ingest_page(
                    capture.url,
                    capture.title,
                    vault=vault,
                    today=today,
                    http=http,
                    nblm=nblm,
                    calls=calls,
                )
            except Exception as exc:  # noqa: BLE001
                # The other captures are none the worse for it.
                done = _unstarted(capture.url, Outcome.NEEDS_HUMAN, broke(exc))
        done.warnings[:0] = capture.warnings
        ended(capture.path, done, calls.records)

    def ended(path: str, done: Ingest | Catalogued, calls: list[dict[str, Any]]) -> None:
        """Take the capture out of the queue where a note stands for it."""
        trials[path] = trial = _Trial(done, calls)
        if done.outcome not in _NO_NOTE:
            trial.capture = take_out(path, done.warnings, stands=True)

    def take_out(path: str, warnings: list[str], *, stands: bool) -> object:
        """What became of a capture that is removed, or put aside where no note `stands`."""
        try:
            if stands:
                return remove_capture(vault, path)["status"]
            return "failed" if put_aside(vault, path) else "absent"
        except VaultLockedError as exc:
            warnings.append(f"the capture is still in the queue: {exc}")
            return "kept"
        except OSError as exc:
            what = "removed" if stands else "put aside"
            warnings.append(f"the capture could not be {what}: {exc}")
            return "stuck"

    with ThreadPoolExecutor(_WORKERS) as pool:
        by_slug: dict[str, list[_Capture]] = {}
        for entry, to in zip(files, pool.map(routed, files), strict=True):
            if isinstance(to, _Capture):
                by_slug.setdefault(to.slug, []).append(to)
            elif isinstance(to, Ingest):
                ended(entry["path"], to, [])

        def in_turn(captures: Sequence[_Capture]) -> None:
            for capture in captures:
                ingest(capture)

        list(pool.map(in_turn, by_slug.values()))

    # Only once every capture has ended, so that a run that is stopped puts none aside: what
    # stops it fails the captures under way too, and it makes no report to tell of any.
    for path, trial in trials.items():
        if trial.capture is None:
            put_off = _is_put_off(trial.done)
            trial.capture = "kept" if put_off else take_out(path, trial.done.warnings, stands=False)

    def entries(kind: type) -> list[dict[str, Any]]:
        tried = [(f["path"], trials[f["path"]]) for f in files]
        return [
            {"path": path, **asdict(t.done), "capture": t.capture, "calls": t.calls}
            for path, t in tried
            if isinstance(t.done, kind)
        ]

    return {
        "captures": entries(Ingest),
        "repos": entries(Catalogued),
        "anomalies": anomalies,
    }, False


def _is_put_off(done: Ingest | Catalogued) -> bool:
    """Whether what stopped it says nothing of the capture itself, which the next run then
    takes: the time limit, or another run that held the vault."""
    reason = done.reason or ""
    # Every other reason of a retry begins with what failed, and never with a page's words.
    return reason == _OUT_OF_TIME or (done.outcome == "retry" and reason.startswith(HELD))


def _unstarted(url: str, outcome: Outcome, reason: str) -> Ingest:
    return Ingest(url, "", outcome, reason)


def _out_of_time(url: str) -> Ingest:
    return _unstarted(url, Outcome.RETRY, _OUT_OF_TIME)
