"""The daily pick, run from code: the steps of `kboat-notes`' "Daily pick", with a model
called only for its three judgments (`kboat.pick.judging`).

The vault is written only at the end, under the vault lock: the record of each body read
and the `picked` flags. NotebookLM is only read. A judgment the model did not give stops
the run with nothing written, since a pick made without it reads like one made with it.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from kboat.judgement import Calls, NotJudgedError
from kboat.lock import VaultLockedError, VaultLockUnavailableError, vault_lock
from kboat.model_call import Runner
from kboat.nblm import NotebookLM, NotebookLMError, NotebookLMUnavailableError
from kboat.notebooks.original import Identity, State, look

from .judging import Assessed, BodyRead, choose, read_body, shortlist
from .vault import gather, load_sources, record_read, set_picks

# Reading speed, in characters a minute, and what makes a read long (`kboat-notes`' "Daily
# pick").
_JAPANESE_PER_MINUTE = 600
_ENGLISH_PER_MINUTE = 1500
_LONG_MINUTES = 15
# A text this share of whose letters are Japanese is read at the Japanese speed.
_JAPANESE_SHARE = 0.3

# What a look into a notebook that found no original tells of it.
_NOTEBOOK_STATES = {State.LOST: "lost", State.AMBIGUOUS: "ambiguous", State.GONE: "gone"}


@dataclass
class _Read:
    """One shortlisted candidate's body read."""

    slug: str
    # `read`, `no_body`, or `not_read`.
    outcome: str = "not_read"
    # Why the body was not read, or holds none; None where it was read.
    why: str | None = None
    body: BodyRead | None = None
    body_chars: int | None = None
    # The body's text, for its language; None where none was read.
    text: str | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    # What a look found of a notebook that no longer holds the original, or None.
    notebook: dict[str, str] | None = None
    # Why the model gave no usable reading of a body it was given, or None.
    unjudged: str | None = None

    def shown(self) -> dict[str, Any]:
        body = self.body
        return {
            "slug": self.slug,
            "outcome": self.outcome,
            "why": self.why,
            "body_chars": self.body_chars,
            "act_early": None if body is None else body.act_early,
            "relevance": None if body is None else body.relevance,
            "matched": None if body is None else body.matched,
            "reason": None if body is None else body.reason,
        }


def _is_japanese(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    kana_kanji = [c for c in letters if "\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff"]
    return bool(letters) and len(kana_kanji) / len(letters) >= _JAPANESE_SHARE


def reading_minutes(chars: int, sample: str) -> int:
    """How long `chars` characters take to read, in the language of `sample`."""
    speed = _JAPANESE_PER_MINUTE if _is_japanese(sample) else _ENGLISH_PER_MINUTE
    return max(1, round(chars / speed))


def _read_one(
    nblm: NotebookLM,
    stored: frozenset[str],
    runner: Runner,
    interests: list[dict[str, str]],
    candidate: dict[str, Any],
    why: Assessed,
) -> _Read:
    done = _Read(candidate["slug"])
    notebook_id = candidate["notebooklm_id"]
    if not notebook_id:
        done.why = "the note names no notebook"
        return done
    source = Identity(candidate["title"] or None, "web_page", candidate["url"] or None)
    try:
        found = look(nblm, notebook_id, source, stored)
        if found.state in _NOTEBOOK_STATES:
            state = _NOTEBOOK_STATES[found.state]
            done.notebook = {
                "slug": done.slug,
                "title": candidate["title"],
                "state": state,
                "reason": found.reason or "",
            }
        if found.original is None:
            done.why = found.reason
            return done
        text = nblm.fulltext(notebook_id, found.original.id)
    except NotebookLMError as exc:
        done.why = f"the body could not be fetched: {exc}"
        return done
    calls = Calls(runner)
    got = read_body(calls, interests, candidate, why, text)
    done.calls = [{**c, "slug": done.slug} for c in calls.records]
    if isinstance(got, str):
        done.unjudged = got
    elif got is None:
        done.outcome, done.why = "no_body", "the text holds no body"
    elif got.span is None:
        # The body is shown by sentences the text holds, as an article is at ingest.
        done.why = "the sentences the model gave as the body's are not in the text"
    else:
        done.outcome, done.body = "read", got
        done.text = text[got.span[0] : got.span[1]]
        done.body_chars = len(done.text)
    return done


def _read_all(
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
    stored: frozenset[str],
    runner: Runner,
    interests: list[dict[str, str]],
    shortlisted: list[tuple[dict[str, Any], Assessed]],
) -> tuple[list[_Read], str | None]:
    """Each shortlisted body read, and why NotebookLM could not be opened, or None."""
    try:
        with open_nblm() as nblm, ThreadPoolExecutor(max(1, len(shortlisted))) as pool:
            reads = list(
                pool.map(
                    lambda pair: _read_one(nblm, stored, runner, interests, *pair), shortlisted
                )
            )
    except NotebookLMUnavailableError as exc:
        why = f"NotebookLM could not be opened: {exc}"
        return [_Read(c["slug"], why=why) for c, _ in shortlisted], why
    return reads, None


def _entries(
    shortlisted: list[tuple[dict[str, Any], Assessed]], reads: list[_Read]
) -> list[dict[str, Any]]:
    """What the final choice is shown of each shortlisted candidate."""
    by_age = sorted(range(len(shortlisted)), key=lambda i: shortlisted[i][0]["added_date"])
    older = set(by_age[: len(by_age) // 2])
    entries = []
    for i, ((candidate, why), done) in enumerate(zip(shortlisted, reads, strict=True)):
        chars = done.body_chars if done.body_chars is not None else candidate["body_chars"]
        minutes = None if chars is None else reading_minutes(chars, done.text or candidate["title"])
        body = done.body
        entries.append(
            {
                "slug": candidate["slug"],
                "title": candidate["title"],
                "summary": candidate["summary"],
                "topics": candidate["topics"],
                "added_date": candidate["added_date"],
                "age": "older" if i in older else "newer",
                "shortlisted": {"tier": why.tier, "matched": why.matched, "reason": why.reason},
                # The body read is the act-early test where there was one, over the
                # tier its summary earned (`kboat-notes`' "Daily pick").
                "act_early": why.tier == "act_early" if body is None else body.act_early,
                "body": (
                    {"not_read": done.why}
                    if body is None
                    else {
                        "relevance": body.relevance,
                        "matched": body.matched,
                        "reason": body.reason,
                    }
                ),
                "reading_minutes": minutes,
                "long": None if minutes is None else minutes >= _LONG_MINUTES,
            }
        )
    return entries


def _write(vault: Path, slugs: list[str], reads: list[_Read]) -> tuple[dict[str, Any], bool]:
    """Record each body read and set `picked`, and whether a required input went unread."""
    try:
        with vault_lock(vault):
            assessed, anomalies = [], []
            for done in reads:
                if done.body is not None and done.body_chars is not None:
                    got = record_read(vault, done.slug, done.body_chars, done.body.act_early)
                    anomalies += got["anomalies"]  # ty: ignore[unsupported-operator]
                    if got["assessed"]:
                        assessed.append(done.slug)
            out, unread = set_picks(vault, slugs)
    except VaultLockedError as exc:
        return {"status": "locked", "holder": exc.holder}, True
    except VaultLockUnavailableError as exc:
        return {"status": "lock_unavailable", "error": str(exc)}, True
    return {"assessed": assessed, **out, "anomalies": anomalies + out["anomalies"]}, unread  # ty: ignore[unsupported-operator]


def run(
    vault: Path,
    *,
    today: str,
    lookback_days: int,
    deciding: Runner,
    reading: Runner,
    open_nblm: Callable[[], AbstractContextManager[NotebookLM]],
    dry_run: bool,
) -> tuple[dict[str, Any], bool]:
    """The report of one daily pick, and whether it stopped or could not write.

    `deciding` makes the shortlist and the final choice, `reading` each body read. With
    `dry_run` nothing is written, and the report is the one a run would make.
    """
    report: dict[str, Any] = {
        "today": today,
        "dry_run": dry_run,
        "stopped": None,
        "interests": [],
        "picks": [],
        "dropped": [],
        "reads": [],
        "notebooks": [],
        "notebooklm": None,
        "calls": [],
        "written": None,
        "anomalies": [],
    }
    gathered, unread = gather(vault, date.fromisoformat(today), lookback_days)
    report["anomalies"] = list(gathered["anomalies"])  # ty: ignore[invalid-argument-type]
    if unread:
        report["stopped"] = "a required input could not be read"
        return report, True
    candidates: list[dict[str, Any]] = gathered["candidates"]  # ty: ignore[invalid-assignment]
    titles = {c["slug"]: c["title"] for c in candidates}
    picks: list[str] = []
    reads: list[_Read] = []
    if candidates:
        calls = Calls(deciding)
        try:
            listed = shortlist(
                calls,
                gathered["questions"],  # ty: ignore[invalid-argument-type]
                gathered["recent_notes"],  # ty: ignore[invalid-argument-type]
                candidates,
            )
        except NotJudgedError as exc:
            report["calls"] = calls.records
            report["stopped"] = f"the shortlist was not judged: {exc}"
            return report, True
        report["interests"] = listed.interests
        report["dropped"] = [
            {"slug": a.slug, "title": titles[a.slug], "stage": "shortlist", "reason": a.reason}
            for a in listed.assessed.values()
            if a.slug not in listed.slugs
        ]
        by_slug = {c["slug"]: c for c in candidates}
        shortlisted = [(by_slug[s], listed.assessed[s]) for s in listed.slugs]
        if shortlisted:
            notes, _, _ = load_sources(vault)
            ids = (fm.get("notebooklm_id") for _, _, fm in notes)
            stored = frozenset(i for i in ids if isinstance(i, str) and i)
            reads, report["notebooklm"] = _read_all(
                open_nblm, stored, reading, listed.interests, shortlisted
            )
            report["reads"] = [r.shown() for r in reads]
            report["notebooks"] = [r.notebook for r in reads if r.notebook is not None]
            body_calls = [c for r in reads for c in r.calls]
            if unjudged := [f"{r.slug}: {r.unjudged}" for r in reads if r.unjudged]:
                report["calls"] = calls.records + body_calls
                report["stopped"] = f"a body was not judged: {'; '.join(unjudged)}"
                return report, True
            try:
                chosen, left = choose(calls, listed.interests, _entries(shortlisted, reads))
            except NotJudgedError as exc:
                report["calls"] = calls.records + body_calls
                report["stopped"] = f"the final choice was not judged: {exc}"
                return report, True
            report["calls"] = calls.records + body_calls
            picks = [c.slug for c in chosen]
            report["picks"] = [
                {"slug": c.slug, "title": titles[c.slug], "reason": c.reason} for c in chosen
            ]
            report["dropped"] += [
                {"slug": c.slug, "title": titles[c.slug], "stage": "final", "reason": c.reason}
                for c in left
            ]
        else:
            report["calls"] = calls.records
    if dry_run:
        return report, False
    report["written"], failed = _write(vault, picks, reads)
    return report, failed
