"""Drain the vault's queue, then backfill the sources whose description is missing.

Several captures are worked at once, and those of one page in turn, since the later one's
de-dup has to read the note the earlier one writes. A capture is removed once a note
stands for it and at no other time.

Nothing is started once the time limit has passed: the command this runs in is cut off
at a fixed time, and what is left waits in the queue or on its note for the next run.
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

from kboat.ingest.backfill import Backfill, Filled, backfill
from kboat.ingest.judgement import Calls
from kboat.ingest.run import UNSETTLED, Ingest, Outcome, ingest_page
from kboat.lifecycle.core import Source, compute_plan
from kboat.lifecycle.load import load_sources
from kboat.lock import VaultLockedError
from kboat.model_call import Runner
from kboat.naming import note_slug
from kboat.nblm import NotebookLM
from kboat.queue.captures import list_captures, remove_capture
from kboat.repos.gather import Verdict
from kboat.schema import QUEUE_DIR

_WORKERS = 4
_OUT_OF_TIME = "not started: the run's time limit had passed"


@dataclass
class _Capture:
    path: str
    url: str
    slug: str
    title: str
    # What was learned of it before it was ingested.
    warnings: list[str] = field(default_factory=list)


def is_github(url: str) -> bool:
    """Whether `url` is on GitHub, and so `kboat.repos.gather`'s to classify first.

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
    """The run's report, and whether a folder it reads could not be read.

    `gather` is `kboat.repos.gather.gather`. Nothing is started later than `seconds` from
    now. The caller must not hold the vault lock, which this takes for each write.

    The report's `captures` holds one entry for each capture but a repository's, in the
    queue's order: its `path`, how its ingest ended, its `calls`, and what became of the
    `capture`, `removed`, `absent` or `kept`. A repository's is in `repos` with its
    `gather` record, and is the caller's to catalogue and to remove.
    """
    until = time.monotonic() + seconds
    listing, queue_unread = list_captures(vault, QUEUE_DIR)
    reports: dict[str, dict[str, Any]] = {}
    repos: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = listing["files"]  # ty: ignore[invalid-assignment]

    def routed(entry: dict[str, Any]) -> _Capture | Ingest | dict[str, Any]:
        """The capture to ingest, how it ended already, or a repository's record."""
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
            return _unstarted(url, Outcome.RETRY, _OUT_OF_TIME)
        record = gather(url, today=date.fromisoformat(today))
        match record["status"]:
            case Verdict.OK:
                return record
            case Verdict.ERROR_META:
                return _unstarted(url, Outcome.RETRY, f"gh did not answer: {record['error']}")
            case Verdict.DEFECT_PAYLOAD:
                reason = f"gh's answer could not be read: {record['error']}"
                return _unstarted(url, Outcome.NEEDS_HUMAN, reason)
        source = _Capture(path, record["url"], note_slug(record["url"]), title)
        if record["status"] == Verdict.SKIP_NO_SUCH_REPO:
            source.warnings.append(
                f"gh shows this login no repository at {url}, so it was read as a page"
            )
        return source

    def ingest(capture: _Capture) -> None:
        calls = Calls(runner)
        if time.monotonic() >= until:
            done = _unstarted(capture.url, Outcome.RETRY, _OUT_OF_TIME)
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
                done = _unstarted(capture.url, Outcome.NEEDS_HUMAN, _broke(exc))
        done.warnings[:0] = capture.warnings
        settle(capture.path, done, calls)

    def settle(path: str, done: Ingest, calls: Calls | None = None) -> None:
        kept = "kept"
        if done.outcome not in UNSETTLED:
            try:
                kept = remove_capture(vault, path)["status"]
            except (VaultLockedError, OSError) as exc:
                done.warnings.append(f"the capture could not be removed: {exc}")
        made = calls.records if calls else []
        reports[path] = {"path": path, **asdict(done), "capture": kept, "calls": made}

    with ThreadPoolExecutor(_WORKERS) as pool:
        by_slug: dict[str, list[_Capture]] = {}
        for entry, to in zip(files, pool.map(routed, files), strict=True):
            if isinstance(to, _Capture):
                by_slug.setdefault(to.slug, []).append(to)
            elif isinstance(to, Ingest):
                settle(entry["path"], to)
            else:
                repos.append({"path": entry["path"], "record": to})

        def in_turn(captures: Sequence[_Capture]) -> None:
            for capture in captures:
                ingest(capture)

        list(pool.map(in_turn, by_slug.values()))

    # Read only now, so a source this run left without a description is tried again too.
    sources, unread_notes, sources_unread = load_sources(vault)
    plan = compute_plan(sources, date.fromisoformat(today))
    stored = {s.notebooklm_id for s in sources if s.notebooklm_id}

    def fill(source: Source) -> dict[str, Any]:
        calls = Calls(runner)
        if time.monotonic() >= until:
            done = Backfill(source.slug, source.title, Filled.RETRY, _OUT_OF_TIME)
        else:
            try:
                done = backfill(
                    source, vault=vault, today=today, nblm=nblm, calls=calls, stored=stored
                )
            except Exception as exc:  # noqa: BLE001
                done = Backfill(source.slug, source.title, Filled.NEEDS_HUMAN, _broke(exc))
        return {**asdict(done), "calls": calls.records}

    with ThreadPoolExecutor(_WORKERS) as pool:
        filled = list(pool.map(fill, plan.needs_summary))
    for source, held_from in plan.held:
        if held_from == "needs_summary":
            reason = f"the note names a key twice: {', '.join(source.repeated_keys)}"
            held = Backfill(source.slug, source.title, Filled.NEEDS_HUMAN, reason)
            filled.append({**asdict(held), "calls": []})
    return {
        "captures": [reports[f["path"]] for f in files if f["path"] in reports],
        "repos": repos,
        "backfill": filled,
        "anomalies": [*listing["anomalies"], *unread_notes],  # ty: ignore[not-iterable]
    }, queue_unread or sources_unread


def _unstarted(url: str, outcome: Outcome, reason: str) -> Ingest:
    return Ingest(url, "", outcome, reason)


def _broke(exc: Exception) -> str:
    return f"an unexpected error: {type(exc).__name__}: {exc}"
