"""The daily pick's vault I/O: the candidates report, and the two writes a pick makes.

Every source note is read through one scan, so the candidates, `set_picks` and the record
of a body read agree on which notes there are and what could not be read.
"""

from datetime import date
from pathlib import Path

from kboat.cli import scan_required_dir
from kboat.io_utils import atomic_write_text
from kboat.schema import DIR_BY_TYPE, NOTES_DIR, QUESTIONS_FILE

from .candidates import candidate_from, is_active_web
from .notes import NOTE_READ_ERRORS, Value, parse_frontmatter, set_assessment, set_picked
from .questions import QuestionsUnreadableError, extract_questions
from .recentnotes import extract_recent_notes


def load_sources(
    vault: Path,
) -> tuple[list[tuple[str, str, dict[str, Value]]], list[dict[str, str]], bool]:
    """Parse every `Sources/*.md` note. Returns `(notes, anomalies, unread)` where each
    note is `(slug, rel_path, frontmatter)` and `unread` is whether `Sources/` itself
    could not be read."""
    notes: list[tuple[str, str, dict[str, Value]]] = []
    found, anomalies, unread = scan_required_dir(vault, DIR_BY_TYPE["source"])
    for path in found:
        rel = path.relative_to(vault).as_posix()
        try:
            fm = parse_frontmatter(path.read_text(encoding="utf-8"))
        except NOTE_READ_ERRORS as exc:
            anomalies.append({"path": rel, "error": str(exc)})
            continue
        notes.append((path.stem, rel, fm))
    return notes, anomalies, unread


def gather(vault: Path, today: date, lookback_days: int) -> tuple[dict[str, object], bool]:
    """The candidates report, and whether a required input — `Sources/` or the
    questions file — could not be read. The notes scan never sets it: the pick
    degrades over the recent notes by design, so what could not be read there is
    only reported.
    """
    notes, anomalies, unread = load_sources(vault)
    candidates = [
        candidate_from(slug, rel, fm).to_json() for slug, rel, fm in notes if is_active_web(fm)
    ]
    recent, unreadable_notes = extract_recent_notes(vault / NOTES_DIR, today, lookback_days)
    recent_notes = [{"name": n.name, "modified": n.modified, "body": n.body} for n in recent]
    anomalies.extend(unreadable_notes)
    try:
        questions = [
            {"rank": q.rank, "question": q.question, "note": q.note}
            for q in extract_questions(vault / QUESTIONS_FILE)
        ]
    except QuestionsUnreadableError as exc:
        questions = []
        anomalies.append({"path": QUESTIONS_FILE, "error": str(exc)})
        unread = True
    return {
        "today": today.isoformat(),
        "vault": str(vault),
        "lookback_days": lookback_days,
        "recent_notes": recent_notes,
        "questions": questions,
        "candidates": candidates,
        "counts": {
            "candidates_total": len(candidates),
            "recent_notes_total": len(recent_notes),
            "questions_total": len(questions),
        },
        "anomalies": anomalies,
    }, unread


def set_picks(vault: Path, slugs: list[str]) -> tuple[dict[str, object], bool]:
    chosen = set(slugs)
    notes, anomalies, unread = load_sources(vault)
    present = {slug for slug, _, _ in notes}
    picked: list[str] = []
    reset = 0
    for slug, rel, _ in notes:
        want = slug in chosen
        path = vault / rel
        try:
            text = path.read_text(encoding="utf-8")
            new_text = set_picked(text, want)
            if new_text != text:
                atomic_write_text(path, new_text)
            if want:
                picked.append(slug)
            else:
                reset += 1
        except NOTE_READ_ERRORS as exc:
            anomalies.append({"path": rel, "error": f"picked write failed: {exc}"})
    return {
        "vault": str(vault),
        "requested": sorted(chosen),
        "picked": sorted(picked),
        # A slug is missing only from a `Sources/` that was read: an unread one
        # holds nothing this pass could look for, and `missing` is read as a slug
        # the ranker named that the vault does not hold.
        "missing": [] if unread else sorted(chosen - present),
        "reset": reset,
        "anomalies": anomalies,
    }, unread


def record_read(vault: Path, slug: str, body_chars: int, act_early: bool) -> dict[str, object]:
    rel = f"{DIR_BY_TYPE['source']}/{slug}.md"
    path = vault / rel
    anomalies: list[dict[str, str]] = []
    try:
        text = path.read_text(encoding="utf-8")
        new_text = set_assessment(text, body_chars, act_early)
        if new_text != text:
            atomic_write_text(path, new_text)
    except NOTE_READ_ERRORS as exc:
        anomalies.append({"path": rel, "error": f"assessment write failed: {exc}"})
    return {"vault": str(vault), "slug": slug, "assessed": not anomalies, "anomalies": anomalies}
