"""One pass of the lifecycle over a vault: the cooldown clock kept, and the work sets."""

from datetime import date
from pathlib import Path

from kboat.io_utils import atomic_write_text

from .core import Kindle, Source, compute_plan, select_ripe_kindles
from .load import load_kindles, load_sources
from .notes import NOTE_READ_ERRORS, set_filed_date


def _source_json(s: Source) -> dict[str, object]:
    return {
        "slug": s.slug,
        "path": s.path,
        "title": s.title,
        "source_type": s.source_type,
        "url": s.url,
        "distill": s.distill,
        "keep": s.keep,
        "dismiss": s.dismiss,
        "filed_date": s.filed_date,
        "distilled_date": s.distilled_date,
        "notebooklm_id": s.notebooklm_id,
        "quiz_id": s.quiz_id,
    }


def _kindle_json(k: Kindle) -> dict[str, object]:
    return {
        "slug": k.slug,  # the bare ASIN — kboat-distill writes it as the ASIN:<asin> provenance value
        "path": k.path,
        "title": k.title,
        "distilled_date": k.distilled_date,
    }


def _apply_phase_a(
    plan_stamp: list[Source],
    plan_clear: list[Source],
    today_iso: str,
    vault: Path,
) -> tuple[list[Source], list[Source], list[dict[str, str]]]:
    """Rewrite the `filed_date` line on disk.

    Returns the sources actually stamped, those actually cleared, and a write
    anomaly for each of the rest, so the report names a note whose write failed
    as that anomaly and not also as stamped or cleared.
    """
    written: dict[str | None, list[Source]] = {today_iso: [], None: []}
    anomalies: list[dict[str, str]] = []
    for s, value in [(s, today_iso) for s in plan_stamp] + [(s, None) for s in plan_clear]:
        path = vault / s.path
        try:
            atomic_write_text(path, set_filed_date(path.read_text(encoding="utf-8"), value))
        except NOTE_READ_ERRORS as exc:
            anomalies.append({"path": s.path, "error": f"filed_date write failed: {exc}"})
        else:
            written[value].append(s)
    return written[today_iso], written[None], anomalies


def _held(path: str, keys: tuple[str, ...], work_set: str) -> dict[str, str]:
    """The anomaly for a note held out of `work_set` because it names `keys` twice."""
    named = ", ".join(repr(key) for key in keys)
    return {
        "path": path,
        "error": f"held out of {work_set}: the note names {named} on more than one line,"
        " so the note writer would refuse the write that pass ends in",
    }


def advance(vault: Path, today: date, *, dry_run: bool) -> tuple[dict[str, object], bool]:
    """Read the vault, compute the plan, apply Phase A unless `dry_run`, and
    return the JSON output with whether a required folder could not be read.

    The read and the write are one step so that they happen under one hold of
    the vault lock: a plan computed before another run's writes would stamp
    dates the notes no longer call for.

    One unread folder does not stop the other: each work set is decided from its
    own notes alone, so what was read is reported and acted on, and the folder
    that was not is its own anomaly and the exit code.
    """
    sources, anomalies, sources_unread = load_sources(vault)
    plan = compute_plan(sources, today)
    anomalies += [_held(s.path, s.repeated_keys, work_set) for s, work_set in plan.held]

    # No on-disk writes for Kindle notes — Kindle has no cooldown clock — only
    # ripe selection.
    kindles, kindle_anomalies, kindles_unread = load_kindles(vault)
    anomalies += kindle_anomalies
    ripe_kindles = []
    for k in select_ripe_kindles(kindles):
        if k.repeated_keys:
            anomalies.append(_held(k.path, k.repeated_keys, "kindles.ripe"))
        else:
            ripe_kindles.append(k)

    stamped, cleared = plan.phase_a_stamp, plan.phase_a_clear
    if not dry_run:
        stamped, cleared, write_anomalies = _apply_phase_a(
            stamped, cleared, today.isoformat(), vault
        )
        anomalies += write_anomalies

    counts = dict(plan.counts)
    counts["filed_stamped"] = len(stamped)
    counts["filed_cleared"] = len(cleared)
    counts["kindles_total"] = len(kindles)
    counts["kindles_ripe"] = len(ripe_kindles)
    counts["kindles_already_distilled"] = sum(1 for k in kindles if k.distilled_date is not None)

    return {
        "today": plan.today,
        "vault": str(vault),
        "dry_run": dry_run,
        "phase_a": {
            "stamped": [_source_json(s) for s in stamped],
            "cleared": [_source_json(s) for s in cleared],
        },
        "ambiguous": [_source_json(s) for s in plan.ambiguous],
        "phase_b": {
            "ripe": [_source_json(s) for s in plan.ripe],
            "dismiss_discard": [_source_json(s) for s in plan.dismiss_discard],
        },
        "needs_summary": [_source_json(s) for s in plan.needs_summary],
        "kindles": {
            "ripe": [_kindle_json(k) for k in ripe_kindles],
        },
        "counts": counts,
        "anomalies": anomalies,
    }, sources_unread or kindles_unread
