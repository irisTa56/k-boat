"""The run's report, at the top of the day's review note.

The layout is the `kboat-notes` skill's, "Review note". What a phase reports holds text of
pages and of a model, so each piece is put on one line with its Markdown escaped: no line of
the report may pass for one of the distillation's sections, whose heading is a `### ` and
whose `Source:` line is how `kboat.distill.review` knows a reading the note holds already.
"""

import os
import re
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kboat.distill.review import as_shown, opened, ticked, undone
from kboat.frontmatter import FrontmatterError, parse_frontmatter, set_field
from kboat.io_utils import atomic_write_text, list_note_dir
from kboat.schema import DIR_BY_TYPE, REVIEWS_DIR, SOURCE
from kboat.studio.phase import OFFERED, Outcome
from kboat.studio.quiz import DROP

from .order import locked
from .phase import Ended
from .verdict import LOGIN, Finding, each_entry, model_calls

# How a notebook's address follows from its id, as the source note has it.
_NOTEBOOK_URL = next(
    f.derived for f in SOURCE.fields if f.derived is not None and f.name == "notebooklm_url"
)
DISTILLATION_HEADING = "## Distillation"
# How much of one text is shown from each of its ends; the log holds the whole.
_SHOWN_CHARS = 400
# How the report lists a notebook no note references, after its checkbox. `read_ticks` finds
# by it, in the reviews already written, the ones the reader ticked.
_STRAY = "notebooks: no note references the notebook"
_QUIZ = "quiz: "
# A box that waits for the reader. The one that drops a quiz does not: a quiz they go on with
# leaves it unticked.
_UNTICKED = re.compile(rf"[\s>]*(?:[-*+]|\d+[.)])\s+\[ \] (?!{DROP})")
# The endings that list a quiz, where there is one.
_LISTED = OFFERED | {Outcome.UNREAD, Outcome.NOT_MADE, Outcome.BROKE}
# The endings that tell where a quiz stands, of which those the reader has to deal with are listed.
_KNOWN = OFFERED | {
    Outcome.NOT_MADE,
    Outcome.WAITING,
    Outcome.FINISHED,
    Outcome.DROPPED,
    Outcome.UNREAD,
}
# A run that looked into every quiz lists those to answer anew, so in an older review their
# boxes wait for no one.
_UNTICKED_BEFORE = re.compile(rf"{_UNTICKED.pattern}(?!{_QUIZ})")
_TICKED = re.compile(rf"\s*[-*+] \[\S\] {_STRAY} `([^`]+)`")


@dataclass(frozen=True)
class Ticks:
    """The notebooks no note references that the reader ticked, by id, and each review that
    could not be read for them, with why."""

    ids: frozenset[str] = frozenset()
    unread: tuple[str, ...] = ()


def compose(
    ends: Sequence[Ended],
    findings: Sequence[Finding],
    not_run: Sequence[str],
    *,
    at: str,
    log: str | None,
    checkout: Path,
    ticks: Ticks = Ticks(),
) -> str:
    """The report as Markdown, what a person has to act on first.

    A notebook that `ticks` holds is not listed among those no note references.
    """
    needing = [f for f in findings if f.needs_a_person]
    quiet = [f for f in findings if not f.needs_a_person]
    lines = [f"## Run {at}", ""]
    if needing:
        lines += ["#### Needs a person", "", *_how(needing, checkout), *_listed(needing)]
    else:
        lines += ["Nothing needs a person.", ""]
    if not_run:
        lines += [f"Not run: {', '.join(not_run)}", ""]
    if quiet:
        lines += ["#### Left as designed, or to the next run", "", *_listed(quiet)]
    if quizzes := [line for end in ends if end.phase == "studio" for line in _offered(end)]:
        lines += ["#### Quizzes", "", *quizzes, ""]
    phases = [line for end in ends for line in _phase(end)]
    phases += [f"- log of the run: `{log}`"] if log else []
    lines += _folded(f"Phases ({len(ends)})", phases)
    warned = [w for end in ends for w in _warnings(end, ticks)]
    warned += [] if log else ["log of the run: not written"]
    # The counts take in what the next run clears; those for a person are findings.
    counts = [line for end in ends for line in _backlog(end)]
    if warned or counts:
        listed = [*(f"- [ ] {w}" for w in warned), *(f"- {c}" for c in counts)]
        lines += ["#### Warnings", "", *listed, ""]
    if calls := [(end.phase, call) for end in ends for call in model_calls(end)]:
        listed = [f"- {_call(phase, call)}" for phase, call in calls]
        lines += _folded(f"Model calls ({len(calls)})", listed)
    return "\n".join(lines)


def read_ticks(vault: Path) -> Ticks:
    """What the reader ticked in the reviews, the day's own included.

    A review that cannot be read costs its own ticks alone, so that a notebook is listed once
    too often rather than not at all.
    """
    ids, unread = ticked(vault, _TICKED)
    return Ticks(ids, tuple(f"{u['path']}: {u['error']}" for u in unread))


def _folded(title: str, lines: Sequence[str]) -> list[str]:
    """`lines` in a callout that Obsidian shows closed, so that the day's readings, which
    stand below the run, are near at hand."""
    # An entry can hold lines of its own, and one without the mark would end the callout.
    held = "\n".join(lines).split("\n")
    return [f"> [!info]- {title}", *(f"> {line}" for line in held), ""]


def put(vault: Path, today: str, report: str) -> None:
    """Put `report` above all else in the day's review note, made where there is none.

    Raises `OSError` or `UnicodeDecodeError` where it was not. The caller holds the vault
    lock.
    """
    path, held = opened(vault, today)
    head, body = _split(undone(held) if _waits(report, _UNTICKED) else held)
    # So that a reading distilled later, whose section goes last, is not under the run.
    heading = "" if DISTILLATION_HEADING in body.splitlines() else f"{DISTILLATION_HEADING}\n\n"
    atomic_write_text(path, f"{head}\n{report}\n{heading}{body}")


def settle(vault: Path, today: str, ends: Sequence[Ended]) -> None:
    """Set `done` on each review with no box left that waits for its reader, once the day's
    holds the report of the run whose phases ended as `ends` says.

    One that cannot be read or written is told on stderr and costs no other its flag. The
    caller holds the vault lock.
    """
    before = _UNTICKED_BEFORE if _saw_quizzes(ends) else _UNTICKED
    for path in list_note_dir(vault / REVIEWS_DIR, required=True):
        try:
            note = path.read_text(encoding="utf-8")
            box = _UNTICKED if path.stem == today else before
            if parse_frontmatter(note).get("done") is False and not _waits(note, box):
                atomic_write_text(path, set_field(note, "done", "true"))
        except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
            sys.stderr.write(f"{REVIEWS_DIR}/{path.name}: `done` not set: {exc}\n")


def _saw_quizzes(ends: Sequence[Ended]) -> bool:
    """Whether the run found where every quiz stands."""
    report = next((e.report for e in ends if e.phase == "studio" and not locked(e)), None)
    return (
        report is not None
        and report["stopped"] is None
        # A source note that could not be read has its quiz nowhere else in the report.
        and not report["anomalies"]
        and all(e["outcome"] in _KNOWN for e in report["quizzes"])
    )


def _waits(text: str, box: re.Pattern[str]) -> bool:
    return any(box.match(line) for line in text.splitlines())


def _split(note: str) -> tuple[str, str]:
    """The note's frontmatter, whole, and the rest."""
    lines = note.split("\n")
    if lines[0] == "---" and "---" in lines[1:]:
        at = lines.index("---", 1) + 1
        return "\n".join(lines[:at]) + "\n", "\n".join(lines[at:]).lstrip("\n")
    return "", note


def _text(value: object) -> str:
    text = str(value)
    if len(text) > 2 * _SHOWN_CHARS:
        # Both ends, since a reason or an error stands last, behind a title of any length.
        text = f"{text[:_SHOWN_CHARS]} … {text[-_SHOWN_CHARS:]}"
    return as_shown(text)


def _one_line(text: str) -> str:
    """`text`, a command or a note's name, where an escape would change what it is."""
    return " ".join(text.splitlines())


def _how(needing: Sequence[Finding], checkout: Path) -> list[str]:
    """What the commands below it are, where there are any."""
    commands = {f.command for f in needing} - {None}
    if not commands:
        return []
    lines = [f"Run a command from `{checkout}`."]
    if commands != {LOGIN}:
        lines.append(
            "It only takes the same thing again, so first clear the reason given beside it, "
            "as the skill named there says."
        )
    return [*lines, ""]


def _offered(end: Ended) -> list[str]:
    """The quizzes to answer, each with a box, and those that only the reader can let go of,
    each with the box that drops it."""
    lines: list[str] = []
    for e in (end.report or {}).get("quizzes", ()):
        if e["quiz_id"] is None or e["outcome"] not in _LISTED:
            continue
        # The title stands outside the link, whose text a bracket in it would end.
        link = f"[notebook]({_NOTEBOOK_URL.value(e['notebooklm_id'])})"
        quiz = f"{_text(e['title'])} ({link})"
        if e["outcome"] == Outcome.UNREAD:
            told = f"{quiz}, whose answers could not be read"
        elif e["outcome"] == Outcome.NOT_MADE:
            told = f"{quiz}, whose quiz failed"
        elif e["outcome"] == Outcome.BROKE:
            # The quiz itself may be sound.
            told = f"{quiz}, whose quiz met an error"
        else:
            grades = ", ".join(f"{n} {_text(grade)}" for grade, n in e["grades"].items())
            latest = f", its latest attempt {grades}" if grades else ""
            told = f"round {e['round']} of {quiz}{latest}"
        # A finding has the box of the others.
        box = "[ ] " if e["outcome"] in OFFERED else ""
        lines += [f"- {box}{_QUIZ}{told}", f"  - [ ] {DROP} `{e['quiz_id']}`"]
    return lines


def _listed(findings: Sequence[Finding]) -> list[str]:
    lines: list[str] = []
    for f in findings:
        lines += [f"- {'[ ] ' if f.needs_a_person else ''}{f.phase}: {_text(f.text)}"]
        if not f.needs_a_person:
            continue
        lines += [f"  - see {f.see}"]
        if f.command is not None:
            lines += ["", "```sh", _one_line(f.command), "```", ""]
    return lines if lines[-1] == "" else [*lines, ""]


def _phase(end: Ended) -> list[str]:
    report = end.report or {}
    how = end.broke or (f"exited {end.exit_code}" if end.exit_code else "done")
    log = f", log `{report['log']}`" if report.get("log") else ""
    told = (
        _DETAILS[end.phase](report) if end.phase in _DETAILS and report and not locked(end) else []
    )
    return [f"- {end.phase}: {_text(how)} in {end.seconds:.0f} s{log}", *(f"  - {t}" for t in told)]


def _counted(kind: str, entries: Sequence[dict[str, Any]], by: str = "outcome") -> list[str]:
    counts = Counter(e[by] for e in entries)
    return [f"{kind}: {', '.join(f'{n} {_text(k)}' for k, n in counts.items())}"] if counts else []


def _note(note_type: str, slug: str, title: object) -> str:
    link = f"[[{DIR_BY_TYPE[note_type]}/{_one_line(slug)}]]"
    return f"{link} {_text(title)}" if title else link


def _why(reason: object) -> str:
    return f": {_text(reason)}" if reason else ""


def _ingest(report: dict[str, Any]) -> list[str]:
    captures, repos = report["captures"], report["repos"]
    return [
        *_counted("captures", captures),
        *(
            _note("source", e["slug"], e["evidence"].get("title") or e["url"])
            + _why((e["evidence"].get("article") or {}).get("reason"))
            for e in captures
            if e["outcome"] == "ingested"
        ),
        *_counted("repositories", repos),
        *(
            _note("repo", e["slug"], e["url"])
            for e in repos
            if e["outcome"] in ("created", "updated")
        ),
        *_counted("old notes without a summary", report["backfill"]),
    ]


def _refresh(report: dict[str, Any]) -> list[str]:
    counts = report["counts"]
    told = f"{counts['updated']} of {counts['total']} refreshed, {counts['gone']} ticked `gone`"
    renamed = [
        f"renamed: {_text(a['was'])} to {_text(a['now'])} ({_text(a['to'])})"
        for a in report["adopted"]
    ]
    return [told, *renamed]


def _studio(report: dict[str, Any]) -> list[str]:
    quizzes = report["quizzes"]
    return [
        *_counted("quizzes", quizzes),
        *(
            f"notebook {_text(n['state'])}: {_note('source', e['slug'], e['title'])}"
            for e in quizzes
            if (n := e["notebook"]) is not None
        ),
    ]


def _distill(report: dict[str, Any]) -> list[str]:
    counts = report["lifecycle"]["counts"]
    dated = [
        f"{done} {n}"
        for done, key in (("stamped", "filed_stamped"), ("cleared", "filed_cleared"))
        if (n := counts.get(key))
    ]
    return [
        *([f"`filed_date`: {', '.join(dated)}"] if dated else []),
        *(
            f"{_text(e['outcome'])}: {_note(kind, e['slug'], e['title'])}"
            + "".join(
                f"\n    - {done}: {_text(n['title'])}{_why(n['why'])}"
                for done, written in (("created", "created"), ("appended to", "appended"))
                for n in e[written]
            )
            for key, kind in (("sources", "source"), ("books", "kindle"))
            for e in report[key]
        ),
        *_counted("dismissed notebooks", report["discards"], by="state"),
    ]


def _pick(report: dict[str, Any]) -> list[str]:
    # What the notes hold: a choice the vault did not take leaves an earlier day's there.
    written = (report["written"] or {}).get("picked", ())
    return [
        *(
            ("" if p["slug"] in written else "chosen, but not marked in its note: ")
            + f"{_note('source', p['slug'], p['title'])}: {_text(p['reason'])}"
            for p in report["picks"]
        ),
        *([] if report["picks"] or report["stopped"] else ["nothing picked"]),
    ]


def _notebooks(report: dict[str, Any]) -> list[str]:
    strays = report["unreferenced"]
    return [
        *_counted("notebooks", report["sources"]),
        *(
            f"restored: {_note('source', e['slug'], e['title'])}"
            + _why((e["evidence"].get("article") or {}).get("reason"))
            for e in report["sources"]
            if e["outcome"] == "restored"
        ),
        *([f"{len(strays)} notebooks no note references"] if strays is not None else []),
    ]


def _validate(report: dict[str, Any]) -> list[str]:
    return [f"{len(report['violations'])} violations"]


_DETAILS = {
    "ingest": _ingest,
    "refresh": _refresh,
    "studio": _studio,
    "distill": _distill,
    "pick": _pick,
    "notebooks": _notebooks,
    "validate": _validate,
}


def _warnings(end: Ended, ticks: Ticks) -> list[str]:
    """What is no finding, and yet is for a person to look at: nothing else tells of it."""
    report = end.report or {}
    read = end.phase == "distill" and (report.get("sources") or report.get("books"))
    # A guide the environment does not name is missed by nothing else: the phase takes none
    # for the reader's choice.
    unguided = read and not os.environ.get("KBOAT_WRITING_GUIDES")
    unlogged = "log" in report and not report["log"]
    unlisted = "unreferenced" in report and report["unreferenced"] is None
    strays = [n for n in report.get("unreferenced") or () if n["id"] not in ticks.ids]
    return [
        *([f"{end.phase}: log not written"] if unlogged else []),
        *([f"{end.phase}: no list of unreferenced notebooks"] if unlisted else []),
        *(["distill: `KBOAT_WRITING_GUIDES` names no writing guide"] if unguided else []),
        *(
            f"{end.phase}: {_text(e.get('slug') or e.get('url') or '')}: {_text(w)}"
            for e in each_entry(end)
            for w in e.get("warnings", ())
        ),
        *(f"{_STRAY} `{n['id']}` {_text(n['title'])}" for n in strays),
        # With none listed, no tick is missed.
        *(
            f"{end.phase}: a ticked notebook may be listed again, its review unread: {_text(why)}"
            for why in (ticks.unread if strays else ())
        ),
        *(
            f"{end.phase}: {_text(v['path'])}: {_text(v['field'])}: {_text(v['code'])}"
            + _why(v.get("detail"))
            for v in report.get("violations") or ()
        ),
    ]


def _backlog(end: Ended) -> list[str]:
    counts = (end.report or {}).get("stats", {})
    told = ", ".join(f"`{k}` {v}" for k, v in counts.items() if v)
    return [f"{end.phase}: backlog: {told}"] if told else []


def _call(phase: str, call: dict[str, Any]) -> str:
    error = f": {_text(call['error'])}" if call["error"] is not None else ""
    # One cut off before it answered has neither.
    session = f"`{call['session_id']}`" if call["session_id"] else "no session"
    model = f" ({call['model']})" if call.get("model") else ""
    return f"{phase}: {call['purpose']} {session}{model}{error}"
