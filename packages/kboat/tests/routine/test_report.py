"""The day's report: what its note holds, and what becomes of it where the vault refuses it."""

import json
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import kboat
from kboat import lock
from kboat.frontmatter import parse_frontmatter
from kboat.lock import vault_lock
from kboat.routine import run as routine_run
from kboat.routine.order import SECONDS
from kboat.routine.phase import Ended
from kboat.routine.run import run
from kboat.routine.verdict import ANOMALY, LOGIN
from kboat.studio.quiz import dropped

from ..distill.world import SLUG, source
from .world import (
    CALL,
    LOCKED,
    QUIET,
    Launcher,
    broken,
    capture,
    checked,
    distilled,
    ended,
    filled,
    phases_of,
    quizzed,
    repo,
    stats,
)

TODAY = "2026-12-25"
ORDER = ["doctor", "auth", "ingest", "refresh", "studio", "distill"]
ORDER += ["pick", "notebooks", "validate"]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    made = tmp_path / "vault"
    (made / "Reviews").mkdir(parents=True)
    return made


def _run(vault: Path, launch: Launcher) -> str | None:
    return run(vault, TODAY, launch, wait_s=0.01, retry_s=0)


def _note(vault: Path) -> str:
    return (vault / "Reviews" / f"{TODAY}.md").read_text(encoding="utf-8")


def test_a_quiet_day_runs_every_phase_once_in_order_and_notifies_nothing(vault: Path) -> None:
    launch = Launcher()
    assert _run(vault, launch) is None
    assert launch.phases == ORDER
    note = _note(vault)
    assert note.startswith(f"---\ntype: review\ndate: {TODAY}\ndone: false\n---\n\n## Run ")
    assert "#### Needs a person" not in note
    assert "nothing picked" in note
    for unsaid in ("Not run:", "no list of unreferenced notebooks", "backlog:"):
        assert unsaid not in note


def test_only_what_a_person_acts_on_stands_unfolded_above_the_distillation(vault: Path) -> None:
    _run(vault, Launcher(ended("ingest", captures=[capture("needs_human"), capture("ingested")])))
    run = _note(vault).partition("\n## Distillation")[0].partition("\n## Run ")[2]
    unfolded = [line for line in run.splitlines()[1:] if line and not line.startswith("> ")]
    assert any("why needs_human" in line for line in unfolded)
    assert not any(
        line.startswith(tuple(f"- {phase}: done" for phase in SECONDS)) for line in unfolded
    )
    assert f"\n> [!info]- Phases ({len(SECONDS)})\n" in _note(vault)
    phases = phases_of(_note(vault)).splitlines()
    assert [p for p in SECONDS if any(line.startswith(f"- {p}: ") for line in phases)] == [*SECONDS]
    assert any(line.startswith("- log of the run: ") for line in phases)


def test_each_phase_is_said_to_be_done_to_have_exited_or_how_it_broke(vault: Path) -> None:
    launch = Launcher(
        Ended("pick", "kboat-pick run", None, None, "", "ran past its limit", 1.0),
        ended("validate", 1),
    )
    _run(vault, launch)
    lines = phases_of(_note(vault)).splitlines()
    for told in ("ingest: done", "pick: ran past its limit", "validate: exited 1"):
        assert [line for line in lines if line.startswith(f"- {told} in 1 s")], told


@pytest.mark.parametrize(
    ("end", "line", "ran"),
    [
        (broken("doctor"), ANOMALY, 1),
        (broken("auth"), LOGIN, 2),
        (
            broken("refresh", stderr="vault lock unavailable: cannot take the vault lock: x"),
            ANOMALY,
            4,
        ),
    ],
)
def test_a_run_that_cannot_go_on_ends_there_and_says_what_did_not_run(
    vault: Path, end, line: str, ran: int
) -> None:
    launch = Launcher(end)
    assert _run(vault, launch) == line
    assert list(dict.fromkeys(launch.phases)) == ORDER[:ran]
    assert f"Not run: {', '.join(ORDER[ran:])}" in _note(vault)


def test_the_report_goes_above_the_day_s_distillation_which_stays_as_it_was(vault: Path) -> None:
    path = vault / "Reviews" / f"{TODAY}.md"
    sections = "### Read\n\nSource: https://example.com/d\n\n#### Summary\n\n- a\n"
    path.write_text(f"---\ntype: review\ndate: {TODAY}\ndone: false\n---\n\n{sections}")
    _run(vault, Launcher())
    note = _note(vault)
    assert note.index("## Run ") < note.index("## Distillation") < note.index("### Read")
    assert note.endswith(sections)
    _run(vault, Launcher())
    again = _note(vault)
    assert again.count("## Run ") == 2
    assert again.count("## Distillation") == 1
    assert again.endswith(sections)


# Lines that would open a reading's section and a fence, and what starts an Obsidian comment.
_HOSTILE = "wrote-this\n### Read\nSource: https://example.com/d\n```\n%% hidden"


def _adopted(**name: str) -> Ended:
    renamed = {"from": "Repos/a.md", "to": "Repos/b.md", "was": "o/a", "now": "o/b"}
    return ended("refresh", adopted=[renamed | name])


def _wrote(**note: str) -> Ended:
    created = [{"title": "A concept", "why": None} | note]
    return ended("distill", sources=[distilled("distilled", created=created)])


def _every_place(text: str) -> list[Any]:
    """A report for each place a phase's text reaches the note, holding `text` there."""
    return [
        pytest.param(
            ended("ingest", captures=[capture("needs_human", reason=text)]), id="a finding"
        ),
        pytest.param(
            Ended("pick", "kboat-pick run", 1, None, "", text, 1.0), id="how a phase ended"
        ),
        pytest.param(ended("ingest", captures=[capture(text)]), id="a counted outcome"),
        pytest.param(
            ended("ingest", captures=[capture("ingested", evidence={"title": text})]),
            id="a note's title",
        ),
        pytest.param(
            ended(
                "ingest",
                captures=[capture("ingested", evidence={"article": {"reason": text}})],
            ),
            id="why a note's text is its article",
        ),
        pytest.param(_adopted(was=text), id="a name before a rename"),
        pytest.param(_adopted(now=text), id="a name after a rename"),
        pytest.param(_adopted(to=text), id="a note renamed to"),
        pytest.param(ended("distill", sources=[distilled(text)]), id="a reading's outcome"),
        pytest.param(_wrote(title=text), id="a concept note's title"),
        pytest.param(_wrote(why=text), id="why a concept note was written"),
        pytest.param(
            ended("pick", picks=[{"slug": "f" * 12, "title": "Pick", "reason": text}]),
            id="why a source was picked",
        ),
        pytest.param(
            ended("notebooks", unreferenced=[{"id": "nb", "title": text}]),
            id="an unreferenced notebook's title",
        ),
        pytest.param(
            ended("validate", violations=[{"path": text, "field": "f", "code": "c"}]),
            id="a violation",
        ),
        pytest.param(
            ended("ingest", captures=[capture("ingested", calls=[CALL | {"error": text}])]),
            id="a model call's error",
        ),
        pytest.param(
            ended("ingest", captures=[capture("retry", slug="", url=text, warnings=["w"])]),
            id="what a warning is about",
        ),
        pytest.param(
            ended("ingest", captures=[capture("ingested", warnings=[text])]), id="a warning"
        ),
    ]


@pytest.mark.parametrize("end", _every_place(_HOSTILE))
def test_what_a_page_wrote_cannot_pass_for_a_part_of_the_note(vault: Path, end: Ended) -> None:
    _run(vault, Launcher(end))
    note = _note(vault)
    assert "wrote-this" in note
    assert "%%" not in note
    lines = note.splitlines()
    assert [line for line in lines if line.startswith(("### ", "Source: "))] == []
    assert len([line for line in lines if line.startswith("```")]) % 2 == 0


# Two of them on live open math in Obsidian, up to the next two, however far off. One is live
# where an even number of backslashes stands before it.
_MATH = re.compile(r"(?<!\\)(?:\\\\)*\$\$")


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(*place.values, id=f"{place.id}, {dollars}")
        for dollars in ("$$", "$$$", r"\$$")
        for place in _every_place(f"wrote-this {dollars} after")
    ],
)
def test_a_page_s_text_cannot_turn_the_rest_of_the_note_into_math(vault: Path, end: Ended) -> None:
    _run(vault, Launcher(end))
    note = _note(vault)
    assert "wrote-this" in note
    assert _MATH.findall(note) == []


def test_a_report_waits_for_a_held_vault_and_then_is_kept_with_the_logs(vault: Path) -> None:
    with vault_lock(vault):
        assert _run(vault, Launcher()) == ANOMALY
    assert not list((vault / "Reviews").iterdir())
    assert list((vault.parent / "logs").glob("routine-*.md"))


def test_the_note_names_each_model_call_by_its_session(vault: Path) -> None:
    _run(vault, Launcher(ended("ingest", captures=[capture("ingested")])))
    assert "`s-1`" in _note(vault)
    assert "model-1" in _note(vault)


def test_every_kind_of_entry_has_its_model_calls_in_the_note(vault: Path) -> None:
    def by(session: str) -> list[dict[str, Any]]:
        return [CALL | {"session_id": session}]

    launch = Launcher(
        ended(
            "ingest",
            captures=[capture("ingested", calls=by("of-a-capture"))],
            repos=[repo("created", calls=by("of-a-repo"))],
            backfill=[filled("filled") | {"calls": by("of-a-backfill")}],
        ),
        ended(
            "distill",
            sources=[distilled("distilled", calls=by("of-a-reading"))],
            books=[distilled("distilled", slug="B0ABCDEFGH", calls=by("of-a-book"))],
        ),
        ended("pick", calls=by("of-the-pick")),
        ended("notebooks", sources=[checked("healthy", calls=by("of-a-check"))]),
    )
    _run(vault, launch)
    note = _note(vault)
    sessions = [
        *("of-a-capture", "of-a-repo", "of-a-backfill", "of-a-reading", "of-a-book"),
        *("of-the-pick", "of-a-check"),
    ]
    assert [s for s in sessions if f"`{s}`" not in note] == []


def test_what_was_done_is_linked_to_its_note(vault: Path) -> None:
    pick = {"slug": "f" * 12, "title": "Pick", "reason": "short"}
    launch = Launcher(
        ended(
            "ingest",
            captures=[capture("ingested"), capture("needs_human", slug="1" * 12)],
            repos=[
                repo("created"),
                repo("updated") | {"slug": "3" * 12},
                repo("needs_human") | {"slug": "2" * 12},
            ],
        ),
        ended("distill", books=[distilled("distilled", slug="B0ABCDEFGH")]),
        ended("pick", picks=[pick], written=QUIET["pick"]["written"] | {"picked": ["f" * 12]}),
        ended("notebooks", sources=[checked("healthy")]),
    )
    _run(vault, launch)
    note = _note(vault)
    for link in ("Sources/aaaaaaaaaaaa", "Repos/bbbbbbbbbbbb", "Kindles/B0ABCDEFGH"):
        assert f"[[{link}]]" in note
    assert f"[[Repos/{'3' * 12}]]" in note
    assert f"[[Sources/{'f' * 12}]] Pick: short" in note
    assert f"[[Sources/{'1' * 12}]]" not in note
    assert f"[[Repos/{'2' * 12}]]" not in note
    assert "[[Sources/eeeeeeeeeeee]]" not in note
    assert "restored:" not in note
    assert "nothing picked" not in note


@pytest.mark.parametrize(
    "end",
    [
        # Read by the note, a first call that was answered having satisfied the count
        pytest.param(
            ended("ingest", captures=[capture("ingested", warnings=None)]),
            id="note: no list of warnings",
        ),
        pytest.param(ended("pick", calls=[CALL, {}]), id="note: a later call without keys"),
        pytest.param(ended("pick", calls=[CALL, "x"]), id="note: a later call that is a string"),
        pytest.param(
            ended("pick", calls=[{"error": None}]), id="note: a call that only has its error"
        ),
    ],
)
def test_a_report_of_any_shape_leaves_the_day_s_report_written_and_notified(
    vault: Path, end: Ended
) -> None:
    assert _run(vault, Launcher(end)) == ANOMALY
    assert "## Run " in _note(vault)


@pytest.mark.parametrize(
    ("phase", "key"), [("notebooks", "unreferenced"), ("validate", "violations")]
)
def test_a_report_without_what_the_note_warns_of_is_notified(
    vault: Path, phase: str, key: str
) -> None:
    report = {k: v for k, v in QUIET[phase].items() if k != key}
    assert _run(vault, Launcher(replace(ended(phase), report=report))) == ANOMALY
    assert key in _needs_a_person(_note(vault))


def _needs_a_person(note: str) -> str:
    """The part of the note that asks a person to act, or nothing where it has none."""
    _, _, after = note.partition("#### Needs a person\n")
    return re.split("\n(?:#### |> |Not run:)", after)[0]


def _not_utf_8(vault: Path) -> None:
    (vault / "Reviews" / f"{TODAY}.md").write_bytes(b"\xff\n")


def _no_reviews(vault: Path) -> None:
    (vault / "Reviews").rmdir()


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        pytest.param(_not_utf_8, "decode byte", id="a note that is not UTF-8"),
        pytest.param(_no_reviews, "No such file or directory", id="no folder of reviews"),
    ],
)
def test_the_copy_kept_with_the_logs_says_why_the_vault_refused_the_report(
    vault: Path, spoil, why: str
) -> None:
    spoil(vault)
    assert _run(vault, Launcher()) == ANOMALY
    [kept] = (vault.parent / "logs").glob("routine-*.md")
    note = kept.read_text(encoding="utf-8")
    assert why in _needs_a_person(note)


def test_the_kept_copy_tells_of_the_refusal_beside_what_the_phases_left(vault: Path) -> None:
    _no_reviews(vault)
    launch = Launcher(ended("ingest", captures=[capture("needs_human", reason="a page's words")]))
    assert _run(vault, launch) == ANOMALY
    [kept] = (vault.parent / "logs").glob("routine-*.md")
    section = _needs_a_person(kept.read_text(encoding="utf-8"))
    assert "a page's words" in section
    assert "No such file or directory" in section


def _distill_phase(note: str) -> list[str]:
    """The lines the note's list of phases holds under the distillation."""
    _, _, after = phases_of(note).partition("\n- distill: ")
    return after.partition("\n- ")[0].splitlines()[1:]


def test_the_dates_the_distillation_stamped_and_cleared_are_counted(vault: Path) -> None:
    lifecycle = {
        "counts": {"filed_stamped": 7, "filed_cleared": 4},
        "anomalies": [],
        "ambiguous": [],
    }
    assert _run(vault, Launcher(ended("distill", lifecycle=lifecycle))) is None
    told = "\n".join(_distill_phase(_note(vault))).lower()
    assert "stamp" in told
    assert "clear" in told
    assert "7" in told
    assert "4" in told


@pytest.mark.parametrize(
    "counts",
    [
        pytest.param({"filed_stamped": 0, "filed_cleared": 0}, id="none"),
        pytest.param({}, id="not counted"),
    ],
)
def test_no_date_stamped_or_cleared_goes_unsaid(vault: Path, counts: dict[str, int]) -> None:
    lifecycle = {"counts": counts, "anomalies": [], "ambiguous": []}
    assert _run(vault, Launcher(ended("distill", lifecycle=lifecycle))) is None
    assert _distill_phase(_note(vault)) == []


def test_the_report_waits_for_the_vault_as_long_as_the_run_is_told_to(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No wait but the run's own, so that the report gets in only if that one reaches the lock.
    monkeypatch.setattr(lock, "DEFAULT_WAIT_S", 0.0)
    held = vault_lock(vault)
    held.__enter__()
    waited: list[float] = []

    def released_while_waiting(seconds: float) -> None:
        if not waited:
            held.__exit__(None, None, None)
        waited.append(seconds)

    monkeypatch.setattr(time, "sleep", released_while_waiting)
    assert run(vault, TODAY, Launcher(), wait_s=1, retry_s=0) is None
    assert waited
    assert "## Run " in _note(vault)


def _body_read(slug: str, outcome: str, why: str | None) -> dict[str, object]:
    """One entry of the pick's `reads`."""
    read = outcome == "read"
    return {
        "slug": slug,
        "outcome": outcome,
        "why": why,
        "body_chars": 1200 if read else None,
        "act_early": False if read else None,
        "relevance": "high" if read else None,
        "matched": "a question" if read else None,
        "reason": "it answers it" if read else None,
    }


_NO_NOTEBOOK = "the note names no notebook"
_UNOPENED = "NotebookLM could not be opened: no login"


@pytest.mark.parametrize(
    ("stopped", "notebooklm", "reads"),
    [
        pytest.param(
            "a body was not judged: 123456789abc: overloaded",
            None,
            [
                _body_read("123456789abc", "not_read", None),
                _body_read("abcdef012345", "read", None),
                _body_read("fedcba987654", "no_body", "the text holds no body"),
            ],
            id="a body not judged",
        ),
        pytest.param(
            "the final choice was not judged: overloaded",
            None,
            [
                _body_read("abcdef012345", "read", None),
                _body_read("fedcba987654", "not_read", _NO_NOTEBOOK),
            ],
            id="the final choice not judged",
        ),
        pytest.param(
            "the final choice was not judged: overloaded",
            _UNOPENED,
            [_body_read("fedcba987654", "not_read", _UNOPENED)],
            id="no bodies at all",
        ),
    ],
)
def test_a_day_the_pick_stopped_claims_no_pick_and_gives_no_empty_reason(
    vault: Path, stopped: str, notebooklm: str | None, reads: list[dict[str, Any]]
) -> None:
    end = ended(
        "pick",
        1,
        stopped=stopped,
        notebooklm=notebooklm,
        reads=reads,
        calls=[CALL, {**CALL, "error": "overloaded"}],
        written=None,
    )
    assert _run(vault, Launcher(end)) is None
    # The log's path is left out, holding this test's own name.
    lines = [line for line in _note(vault).splitlines() if str(vault.parent) not in line]
    assert [line for line in lines if "nothing was picked" in line]
    claims = [line for line in lines if "picked" in line and "nothing was picked" not in line]
    assert claims == []
    assert [line for line in lines if "None" in line] == []
    for entry in reads:
        if (why := entry["why"]) is not None:
            assert [line for line in lines if entry["slug"] in line and why in line]


def _phase_lines(note: str, phase: str) -> list[str]:
    """The lines the newest run's list of phases holds under `phase`."""
    _, _, after = phases_of(note).partition(f"\n- {phase}: ")
    return after.partition("\n- ")[0].splitlines()[1:]


_FIRST, _SECOND = "123456789abc", "abcdef012345"
_NOTHING_WRITTEN = QUIET["pick"]["written"]


@pytest.mark.parametrize(
    ("exit_code", "written", "set_as_pick"),
    [
        pytest.param(1, dict(LOCKED), [], id="the vault held"),
        pytest.param(1, {"status": "lock_unavailable", "error": "e"}, [], id="no lock to take"),
        pytest.param(
            1,
            _NOTHING_WRITTEN | {"anomalies": [{"path": "Sources", "error": "refused"}]},
            [],
            id="Sources unread",
        ),
        pytest.param(
            0, _NOTHING_WRITTEN | {"missing": [_FIRST, _SECOND]}, [], id="the slugs missing"
        ),
        pytest.param(
            0,
            _NOTHING_WRITTEN
            | {
                "picked": [_SECOND],
                "anomalies": [
                    {"path": f"Sources/{_FIRST}.md", "error": "picked write failed: refused"}
                ],
            },
            [_SECOND],
            id="one note's write failing",
        ),
    ],
)
def test_a_choice_that_did_not_reach_its_note_is_not_listed_as_today_s_pick(
    vault: Path, exit_code: int, written: dict[str, Any], set_as_pick: list[str]
) -> None:
    picks = [
        {"slug": _FIRST, "title": "First", "reason": "short"},
        {"slug": _SECOND, "title": "Second", "reason": "timely"},
    ]
    _run(vault, Launcher(ended("pick", exit_code, picks=picks, written=written)))
    lines = _phase_lines(_note(vault), "pick")
    for pick in picks:
        slug = pick["slug"]
        as_picked = f"  - [[Sources/{slug}]] {pick['title']}: {pick['reason']}"
        assert [line for line in lines if slug in line], f"{slug} is left out"
        if slug in set_as_pick:
            assert as_picked in lines
        else:
            assert as_picked not in lines


def _entry_of(note: str, slug: str) -> str:
    """Each line naming `slug`, with the lines indented under it."""
    lines = [line.removeprefix("> ") for line in note.splitlines()]
    found: list[str] = []
    for at, line in enumerate(lines):
        if slug not in line:
            continue
        depth = len(line) - len(line.lstrip())
        found.append(line)
        for under in lines[at + 1 :]:
            if len(under) - len(under.lstrip()) <= depth:
                break
            found.append(under)
    return "\n".join(found)


def test_a_restored_source_is_shown_with_why_the_text_was_taken_for_its_article(
    vault: Path,
) -> None:
    pages = {_FIRST: "consecutive prose", _SECOND: "headings and argument"}
    pdf = "999999999999"
    restored = [
        checked(
            "restored",
            slug=slug,
            reason="empty",
            evidence={
                "lost": "empty",
                "article": {"is_article": True, "quote": "q", "reason": why},
            },
        )
        for slug, why in pages.items()
    ]
    restored.append(
        checked(
            "restored",
            slug=pdf,
            reason="empty",
            evidence={"lost": "empty", "extraction": "readable"},
        )
    )
    _run(vault, Launcher(ended("notebooks", sources=restored)))
    note = _note(vault)
    for slug, why in pages.items():
        assert why in _entry_of(note, slug)
        assert [other for other in pages.values() if other in _entry_of(note, slug)] == [why]
    shown = _entry_of(note, pdf).splitlines()
    assert shown
    for line in shown:
        assert "None" not in line
        assert not line.rstrip().endswith((":", ",", ";", "(", "\u2014", "\u2013", "-", "|"))


def test_a_reading_with_no_title_is_shown_without_one(vault: Path) -> None:
    _run(vault, Launcher(ended("distill", sources=[distilled("not_distilled", title=None)])))
    lines = phases_of(_note(vault)).splitlines()
    assert "  - not_distilled: [[Sources/dddddddddddd]]" in lines


# Obsidian's comment marker


@pytest.mark.parametrize("where", ["title", "reason"])
def test_a_page_s_text_cannot_hide_part_of_the_note_as_a_comment(vault: Path, where: str) -> None:
    entry = checked("walled", **{where: "before %% between %% after"})
    _run(vault, Launcher(ended("notebooks", sources=[entry])))
    note = _note(vault)
    assert "between" in note
    assert "%%" not in note


# Where a command is run from


def test_the_commands_are_run_from_the_checkout_wherever_the_run_was_started(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = next(p for p in Path(kboat.__file__).resolve().parents if (p / "uv.lock").is_file())
    monkeypatch.chdir(tmp_path)
    _run(vault, Launcher(ended("ingest", captures=[capture("needs_human")])))
    [told] = [line for line in _note(vault).splitlines() if "Run a command from" in line]
    assert f"`{checkout}`" in told


# What the note lists


def test_the_note_lists_an_entry_s_warnings(vault: Path) -> None:
    entry = capture("ingested", warnings=["the title was guessed"])
    unnamed = capture("retry", slug="", warnings=["the page was slow"])
    _run(vault, Launcher(ended("ingest", captures=[entry, unnamed])))
    _, heading, warned = _note(vault).partition("#### Warnings\n")
    assert heading
    lines = warned.splitlines()
    assert "- [ ] ingest: aaaaaaaaaaaa: the title was guessed" in lines
    assert "- [ ] ingest: https://example.com/a: the page was slow" in lines


def test_the_note_lists_an_ending_that_is_quiet(vault: Path) -> None:
    assert _run(vault, Launcher(ended("ingest", captures=[capture("retry")]))) is None
    _, heading, left = _note(vault).partition("#### Left as designed, or to the next run\n")
    assert heading
    assert "why retry" in left.partition("Phases (")[0]


def _unfolded(note: str) -> list[str]:
    return [line for line in note.splitlines() if not line.startswith("> ")]


def test_the_model_calls_are_folded_apart_from_the_phases(vault: Path) -> None:
    """Obsidian takes a callout right under another for more of that one."""
    _run(vault, Launcher(ended("ingest", captures=[capture("ingested")])))
    note = _note(vault)
    assert "#### Warnings" not in note
    assert "\n\n> [!info]- Phases (" in note
    assert "\n\n> [!info]- Model calls (" in note


def test_what_only_the_note_tells_a_person_of_is_not_folded(vault: Path) -> None:
    """Neither is a finding, so the day would read as one that left nothing to look at."""
    violation = {"path": "Sources/abc.md", "field": "title", "code": "missing"}
    stray = {"id": "nb-stray", "title": "Nobody's"}
    ends = [
        ended("validate", violations=[violation], stats=stats(summary_unrecoverable=3)),
        ended("notebooks", unreferenced=[stray]),
    ]
    _run(vault, Launcher(*ends))
    lines = _unfolded(_note(vault))
    assert [ln for ln in lines if all(t in ln for t in ("Sources/abc.md", "title", "missing"))]
    assert [ln for ln in lines if "nb-stray" in ln and "Nobody's" in ln]
    assert "- validate: backlog: `summary_unrecoverable` 3" in lines
    assert "  - 1 notebooks no note references" in _phase_lines(_note(vault), "notebooks")


def test_the_note_lists_a_validation_violation(vault: Path) -> None:
    violation = {"path": "Sources/abc.md", "field": "title", "code": "missing"}
    _run(vault, Launcher(ended("validate", violations=[violation])))
    assert "Sources/abc.md: title: missing" in _note(vault)


def test_the_note_lists_an_unreferenced_notebook(vault: Path) -> None:
    stray = {"id": "nb-stray", "title": "Nobody's notebook"}
    _run(vault, Launcher(ended("notebooks", unreferenced=[stray])))
    note = _note(vault)
    assert "`nb-stray`" in note
    assert "Nobody's notebook" in note


_STRAY = {"id": "nb-stray", "title": "Nobody's"}


def _stray_lines(note: str) -> list[str]:
    return [line for line in note.splitlines() if "`nb-stray`" in line]


def _reviewed(vault: Path, day: str, mark: str) -> Path:
    """An earlier day's review that lists the notebook, its box holding `mark`."""
    _run(vault, Launcher(ended("notebooks", unreferenced=[_STRAY])))
    (line,) = _stray_lines(_note(vault))
    assert line.startswith("- [ ] ")
    today = vault / "Reviews" / f"{TODAY}.md"
    path = vault / "Reviews" / f"{day}.md"
    path.write_text(_note(vault).replace(line, line.replace("[ ]", f"[{mark}]", 1)))
    today.unlink()
    return path


def test_a_notebook_ticked_in_an_earlier_review_is_counted_and_not_listed(vault: Path) -> None:
    _reviewed(vault, "2026-12-20", "x")
    other = {"id": "nb-other", "title": "Another"}
    _run(vault, Launcher(ended("notebooks", unreferenced=[_STRAY, other])))
    note = _note(vault)
    assert _stray_lines(note) == []
    assert [line for line in _unfolded(note) if "`nb-other`" in line]
    assert "  - 2 notebooks no note references" in _phase_lines(note, "notebooks")


def test_a_tick_in_a_review_written_before_still_counts(vault: Path) -> None:
    """Spelled out, since the line's wording is how the ticks in old reviews are found."""
    line = "- [x] notebooks: no note references the notebook `nb-stray` Nobody's\n"
    (vault / "Reviews" / "2026-12-20.md").write_text(line)
    _run(vault, Launcher(ended("notebooks", unreferenced=[_STRAY])))
    assert _stray_lines(_note(vault)) == []


def test_a_notebook_left_unticked_is_listed_again(vault: Path) -> None:
    _reviewed(vault, "2026-12-20", " ")
    _run(vault, Launcher(ended("notebooks", unreferenced=[_STRAY])))
    assert _stray_lines(_note(vault))


def test_a_tick_in_the_day_s_own_review_holds_for_a_second_run(vault: Path) -> None:
    _reviewed(vault, "2026-12-20", "x").rename(vault / "Reviews" / f"{TODAY}.md")
    _run(vault, Launcher(ended("notebooks", unreferenced=[_STRAY])))
    (line,) = _stray_lines(_note(vault))
    assert line.startswith("- [x] ")


def test_a_review_that_cannot_be_read_costs_its_own_ticks_alone_and_is_told(vault: Path) -> None:
    _reviewed(vault, "2026-12-20", "x")
    (vault / "Reviews" / "2026-12-19.md").write_bytes(b"\xff\n")
    other = {"id": "nb-other", "title": "Another"}
    _run(vault, Launcher(ended("notebooks", unreferenced=[_STRAY, other])))
    lines = _unfolded(_note(vault))
    assert not [line for line in lines if "`nb-stray`" in line]
    assert [line for line in lines if "`nb-other`" in line]
    assert [line for line in lines if "2026-12-19" in line and "decode byte" in line]


def test_an_unread_review_is_not_told_of_where_no_notebook_is_listed(vault: Path) -> None:
    (vault / "Reviews" / "2026-12-19.md").write_bytes(b"\xff\n")
    _run(vault, Launcher())
    assert "2026-12-19" not in _note(vault)


def test_the_note_lists_the_warnings_of_every_kind_of_entry(vault: Path) -> None:
    def warned(kind: str) -> list[str]:
        return [f"warned of the {kind}"]

    ends = [
        ended(
            "ingest",
            captures=[capture("ingested", warnings=warned("capture"))],
            repos=[repo("created", warnings=warned("repository"))],
        ),
        ended(
            "distill",
            sources=[distilled("distilled", warnings=warned("source"))],
            books=[distilled("distilled", slug="B0ABCDEFGH", warnings=warned("book"))],
        ),
        ended("notebooks", sources=[checked("healthy", warnings=warned("look"))]),
    ]
    _run(vault, Launcher(*ends))
    _, _, after = _note(vault).partition("#### Warnings\n")
    listing = after.partition("\n> [!info]")[0]
    for kind in ("capture", "repository", "source", "book", "look"):
        assert f"warned of the {kind}" in listing


def test_the_note_names_each_rename_the_refresh_adopted(vault: Path) -> None:
    renames = [
        {"from": "Repos/a.md", "to": "Repos/b.md", "was": "old/one", "now": "new/one"},
        {"from": "Repos/c.md", "to": "Repos/d.md", "was": "old/two", "now": "new/two"},
    ]
    _run(vault, Launcher(ended("refresh", adopted=renames)))
    lines = _note(vault).splitlines()
    for rename in renames:
        told = (rename["was"], rename["now"], rename["to"])
        assert [line for line in lines if all(part in line for part in told)]


@pytest.mark.parametrize(
    ("kind", "guides", "said"),
    [
        pytest.param("sources", None, True, id="a source, unset"),
        pytest.param("books", "", True, id="a book, empty"),
        pytest.param("sources", "/guides/a.md", False, id="a source, named"),
        pytest.param("books", "/guides/a.md", False, id="a book, named"),
        pytest.param(None, None, False, id="nothing read"),
    ],
)
def test_the_note_says_that_a_reading_was_distilled_with_no_writing_guide_named(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str | None,
    guides: str | None,
    said: bool,
) -> None:
    if guides is None:
        monkeypatch.delenv("KBOAT_WRITING_GUIDES", raising=False)
    else:
        monkeypatch.setenv("KBOAT_WRITING_GUIDES", guides)
    read: dict[str, Any] = {} if kind is None else {kind: [distilled("distilled")]}
    # The check of the notebooks lists `sources` too, none of which was distilled.
    looked = ended("notebooks", sources=[checked("healthy")])
    _run(vault, Launcher(ended("distill", **read), looked))
    # Unfolded, since nothing else tells the reader, whose choice of a guide it is.
    told = [
        line
        for line in _unfolded(_note(vault))
        if "`KBOAT_WRITING_GUIDES` names no writing guide" in line
    ]
    assert len(told) == said


# The grounds of a judgment that succeeded


def test_the_note_says_why_each_concept_note_was_written(vault: Path) -> None:
    entry = distilled(
        "distilled",
        created=[{"title": "Made", "why": "no note covers it"}],
        appended=[{"title": "Grown", "why": "adds a limit"}],
    )
    _run(vault, Launcher(ended("distill", sources=[entry])))
    note = _note(vault)
    for told in ("Made", "no note covers it", "Grown", "adds a limit"):
        assert told in note
    # Each under the reading it was written for, in the callout as the phases after it are.
    phases = phases_of(note)
    assert "\n    - created: Made: no note covers it\n" in phases
    assert "\n    - appended to: Grown: adds a limit\n" in phases
    assert "\n- validate: " in phases


def test_the_note_says_why_a_page_was_taken_for_its_article(vault: Path) -> None:
    article = {"is_article": True, "quote": "q", "reason": "consecutive prose"}
    page = capture("ingested", evidence={"article": article})
    pdf = capture("ingested", slug="999999999999", url="https://example.com/p.pdf")
    _run(vault, Launcher(ended("ingest", captures=[page, pdf])))
    note = _note(vault)
    assert "999999999999" in note
    assert "consecutive prose" in note


# A review note the report cannot go into


def test_a_refused_login_is_still_the_line_where_the_vault_refuses_the_report(
    vault: Path,
) -> None:
    (vault / "Reviews").rmdir()
    assert _run(vault, Launcher(broken("auth"))) == LOGIN


def _kept(tmp_path: Path) -> list[Path]:
    return list((tmp_path / "logs").glob("routine-*.md"))


def test_a_dangling_link_at_the_review_note_is_not_replaced(vault: Path, tmp_path: Path) -> None:
    path = vault / "Reviews" / f"{TODAY}.md"
    path.symlink_to(tmp_path / "nowhere.md")
    assert _run(vault, Launcher()) == ANOMALY
    assert path.is_symlink()
    assert _kept(tmp_path)


def test_a_review_note_that_is_not_utf_8_is_left_as_it_was(vault: Path, tmp_path: Path) -> None:
    path = vault / "Reviews" / f"{TODAY}.md"
    held = b"---\ntype: review\n---\n\n\xff\xfe\n"
    path.write_bytes(held)
    assert _run(vault, Launcher()) == ANOMALY
    assert path.read_bytes() == held
    assert _kept(tmp_path)


# The log beside the report


def _logged(tmp_path: Path) -> dict[str, Any]:
    [log] = (tmp_path / "logs").glob("routine-*.json")
    return json.loads(log.read_text(encoding="utf-8"))


def test_the_log_says_what_was_notified_where_the_vault_refused_the_report(
    vault: Path, tmp_path: Path
) -> None:
    _no_reviews(vault)
    assert _run(vault, Launcher()) == ANOMALY
    kept = _logged(tmp_path)
    assert kept["notified"] == ANOMALY
    [found] = kept["findings"]
    assert "No such file or directory" in found["text"]


def test_the_note_names_the_log(vault: Path, tmp_path: Path) -> None:
    _run(vault, Launcher())
    [log] = (tmp_path / "logs").glob("routine-*.json")
    assert f"- log of the run: `{log}`" in _note(vault)


def test_a_run_that_could_not_be_logged_says_so_in_its_note(vault: Path, tmp_path: Path) -> None:
    (tmp_path / "logs").write_text("")
    assert _run(vault, Launcher()) is None
    assert "- [ ] log of the run: not written" in _note(vault).splitlines()


# What the note asks of a person


def _asks(vault: Path, *ends: Ended) -> str:
    _run(vault, Launcher(*ends))
    return _needs_a_person(_note(vault))


def test_a_finding_that_is_notified_says_what_to_read_and_what_takes_it_again(
    vault: Path,
) -> None:
    captures = [capture("needs_human"), capture("retry", slug="999999999999")]
    section = _asks(vault, ended("ingest", captures=captures))
    assert '\n  - see `kboat-notes`, "How an ingest ends"\n' in section
    assert "\n```sh\nkboat-ingest queue\n```\n" in section
    assert "It only takes the same thing again" in section
    _, _, left = _note(vault).partition("#### Left as designed, or to the next run\n")
    left = re.split("\n(?:#### |> )", left)[0]
    assert "999999999999" in left
    assert "see `kboat-" not in left


def test_the_note_says_nothing_of_commands_where_it_has_none(vault: Path) -> None:
    section = _asks(vault, ended("ingest", captures=[capture("rejected")]))
    assert section
    assert "Run a command from" not in section
    assert "same thing again" not in section


def test_the_login_is_not_said_to_take_the_same_thing_again(vault: Path) -> None:
    section = _asks(vault, broken("auth"))
    assert f"\n```sh\n{LOGIN}\n```\n" in section
    assert "Run a command from" in section
    assert "same thing again" not in section


def test_the_report_waits_minutes_for_a_vault_another_run_holds(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float | None] = []

    def taken(where: Path, *, wait_s: float | None = None) -> Any:
        waited.append(wait_s)
        return vault_lock(where, wait_s=wait_s)

    monkeypatch.setattr("kboat.routine.run.vault_lock", taken)
    run(vault, TODAY, Launcher(), retry_s=0)
    assert waited == [300.0]


@pytest.mark.parametrize(
    "held",
    [
        pytest.param("my own words\n\nand more of them\n", id="plain text"),
        pytest.param("my own words\n\n---\n\nbelow a rule\n", id="a rule further down"),
        pytest.param("---\n\nbelow a rule that nothing closes\n", id="a rule at the top"),
    ],
)
def test_a_review_note_with_no_frontmatter_keeps_all_it_held(vault: Path, held: str) -> None:
    (vault / "Reviews" / f"{TODAY}.md").write_text(held, encoding="utf-8")
    _run(vault, Launcher())
    note = _note(vault)
    assert "## Run " in note
    assert note.endswith(held)


def test_the_line_is_returned_where_neither_the_vault_nor_the_logs_take_the_report(
    vault: Path, tmp_path: Path
) -> None:
    _no_reviews(vault)
    (tmp_path / "logs").write_text("")
    assert _run(vault, Launcher()) == ANOMALY


def test_a_list_of_unreferenced_notebooks_that_was_not_made_is_said_to_be_none(
    vault: Path,
) -> None:
    _run(vault, Launcher(ended("notebooks", unreferenced=None)))
    assert "- [ ] notebooks: no list of unreferenced notebooks" in _note(vault).splitlines()


@pytest.mark.parametrize(
    ("outcome", "first"),
    [
        ("needs_human", "#### Needs a person"),
        ("retry", "#### Left as designed, or to the next run"),
    ],
)
def test_what_needs_a_person_stands_first_under_the_run_s_heading(
    vault: Path, outcome: str, first: str
) -> None:
    # With something for each of the other parts to hold.
    entry = capture(outcome, warnings=["a warning"])
    quiet = capture("retry", slug="999999999999")
    stop = broken("refresh", stderr="vault lock unavailable: cannot take the vault lock: x")
    # A run that stops is always notified, so only the notified one does.
    stops = [stop] if outcome == "needs_human" else []
    _run(vault, Launcher(ended("ingest", captures=[entry, quiet]), *stops))
    _, _, under = _note(vault).partition("## Run ")
    assert next(line for line in under.splitlines()[1:] if line) == first


def _quizzes(note: str) -> str:
    _, _, after = note.partition("## Quizzes\n\n")
    return after.partition("\n## ")[0]


def test_the_quizzes_that_wait_for_the_reader_stand_above_the_run(vault: Path) -> None:
    entries = [
        quizzed("due"),
        quizzed("made", quiz_id="quiz-8", round=1, title="New [one]"),
        quizzed("unread", quiz_id="quiz-7", round=None),
        *(quizzed(o) for o in ("waiting", "finished", "dropped", "retry")),
        quizzed("not_made", quiz_id=None),
    ]
    _run(vault, Launcher(ended("studio", quizzes=entries)))
    url = "https://notebooklm.google.com/notebook/nb-9?artifactId=quiz-"
    drop = "drop this quiz and its remaining rounds"
    _, _, body = _note(vault).partition("\n---\n\n")
    assert body.partition("## Run ")[0] == (
        "## Quizzes\n\n"
        f"### [Quizzed]({url}9) — Round 2\n\n- [ ] {drop} `quiz-9`\n\n"
        f"### [New \\[one\\]]({url}8) — Round 1\n\n- [ ] {drop} `quiz-8`\n\n"
        f"### [Quizzed]({url}7)\n\n- its answers could not be read\n- [ ] {drop} `quiz-7`\n\n"
    )


def test_a_quiz_that_failed_and_was_not_made_again_can_be_dropped(vault: Path) -> None:
    failed_again = quizzed("not_made", round=None, title="Failed")
    unmade = quizzed("not_made", quiz_id=None, round=None, title="Unmade")
    _run(vault, Launcher(ended("studio", quizzes=[failed_again, unmade])))
    part = _quizzes(_note(vault))
    assert "- [ ] drop this quiz and its remaining rounds `quiz-9`" in part
    assert "### [Failed](" in part
    assert "Unmade" not in part


def test_a_quiz_met_by_an_unforeseen_error_can_be_dropped(vault: Path) -> None:
    # Dropping it may be the only way to let its notebook go, though the quiz may be sound.
    met = quizzed("broke", round=None, title="Broken")
    unmade = quizzed("broke", quiz_id=None, round=None, title="Unmade")
    _run(vault, Launcher(ended("studio", quizzes=[met, unmade])))
    part = _quizzes(_note(vault))
    assert "- [ ] drop this quiz and its remaining rounds `quiz-9`" in part
    assert "### [Broken](" in part
    assert "failed" not in part
    assert "Unmade" not in part


def test_a_day_with_no_quiz_to_answer_says_nothing_of_them(vault: Path) -> None:
    _run(vault, Launcher(ended("studio", quizzes=[quizzed("waiting")])))
    assert "## Quizzes" not in _note(vault)


def test_a_notebook_discarded_once_its_quiz_was_done_is_told_under_the_phase(vault: Path) -> None:
    entry = quizzed("finished", notebook={"state": "discarded", "reason": None})
    _run(vault, Launcher(ended("studio", quizzes=[entry])))
    lines = _phase_lines(_note(vault), "studio")
    assert [line for line in lines if "Quizzed" in line and "discarded" in line]
    assert "  - quizzes: 1 finished" in lines


def test_a_box_ticked_in_the_report_drops_the_quiz(vault: Path) -> None:
    _run(vault, Launcher(ended("studio", quizzes=[quizzed("due")])))
    path = vault / "Reviews" / f"{TODAY}.md"
    text = path.read_text(encoding="utf-8")
    assert dropped(vault)[0] == frozenset()
    path.write_text(text.replace("- [ ] drop", "- [x] drop"), encoding="utf-8")
    assert dropped(vault)[0] == {"quiz-9"}


def _check(state: str, *faults: tuple[int, str, str], reason: str | None = None) -> dict[str, Any]:
    found = [{"question": n, "asks": asks, "what": what} for n, asks, what in faults]
    return {"state": state, "reason": reason, "faults": found}


def test_each_question_at_fault_has_a_box_and_why_folded_right_below_it(vault: Path) -> None:
    check = _check(
        "faulty",
        (4, "What does ![it](u) hold?", "Mappings, ![not](u) pages."),
        (7, "Why four?", "Because of history."),
        (4, "What does ![it](u) hold?", "Two are right, not one."),
    )
    _run(vault, Launcher(ended("studio", quizzes=[quizzed("made", round=1, check=check)])))
    way_out = (
        "> Where the answer the quiz accepts is the wrong one, hide the question in the quiz, "
        "and it no longer counts.\n"
    )
    _, _, after = _quizzes(_note(vault)).partition("remaining rounds `quiz-9`\n\n")
    assert after.rstrip("\n") + "\n" == (
        "#### Question 4\n\n- [ ] may be wrong: What does !\\[it](u) hold?\n\n"
        "> [!warning]- Why (gives the answer away)\n"
        "> - Mappings, !\\[not](u) pages.\n> - Two are right, not one.\n>\n"
        f"{way_out}\n"
        "#### Question 7\n\n- [ ] may be wrong: Why four?\n\n"
        "> [!warning]- Why (gives the answer away)\n> - Because of history.\n>\n"
        f"{way_out}"
    )


def test_a_quiz_not_checked_says_why_and_one_found_sound_says_nothing(vault: Path) -> None:
    entries = [
        quizzed("due", check=_check("not_checked", reason="'![x](u)'\nhas no text")),
        quizzed("due", quiz_id="quiz-8", check=_check("sound")),
        quizzed("due", quiz_id="quiz-7"),
    ]
    _run(vault, Launcher(ended("studio", quizzes=entries)))
    drop = "- [ ] drop this quiz and its remaining rounds"
    part = _quizzes(_note(vault))
    assert f"{drop} `quiz-9`\n- not checked for errors yet: '!\\[x](u)' has no text\n\n" in part
    assert f"{drop} `quiz-8`\n\n" in part
    assert "Question" not in part


def _checked_date(vault: Path) -> object:
    note = vault / "Sources" / f"{SLUG}.md"
    return parse_frontmatter(note.read_text(encoding="utf-8")).get("quiz_checked_date")


@pytest.fixture
def quizzed_source(vault: Path) -> Path:
    note = vault / "Sources" / f"{SLUG}.md"
    note.parent.mkdir()
    note.write_text(source(quiz_id="quiz-9"), encoding="utf-8")
    return note


@pytest.mark.usefixtures("quizzed_source")
@pytest.mark.parametrize(
    ("check", "day"),
    [
        (_check("sound"), TODAY),
        (_check("faulty", (1, "Why?", "Because.")), TODAY),
        (_check("not_checked", reason="overloaded"), None),
        (None, None),
    ],
)
def test_a_check_is_noted_on_the_source_once_the_review_tells_of_it(
    vault: Path, check: dict[str, Any] | None, day: str | None
) -> None:
    _run(vault, Launcher(ended("studio", quizzes=[quizzed("due", slug=SLUG, check=check)])))
    assert _checked_date(vault) == day


@pytest.mark.usefixtures("quizzed_source")
def test_a_check_no_review_tells_of_is_not_noted(vault: Path) -> None:
    entry = quizzed("due", slug=SLUG, check=_check("faulty", (1, "Why?", "Because.")))
    with vault_lock(vault):
        _run(vault, Launcher(ended("studio", quizzes=[entry])))
    assert _checked_date(vault) is None


def test_a_check_is_not_noted_where_the_vault_took_no_review(
    vault: Path, quizzed_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object) -> None:
        raise OSError("the disk fell over")

    monkeypatch.setattr(routine_run, "put", refuse)
    before = quizzed_source.read_text(encoding="utf-8")
    entry = quizzed("due", slug=SLUG, check=_check("faulty", (1, "Why?", "Because.")))
    _run(vault, Launcher(ended("studio", quizzes=[entry])))
    assert quizzed_source.read_text(encoding="utf-8") == before


def test_a_check_on_a_note_that_cannot_be_read_costs_the_report_and_the_other_checks_nothing(
    vault: Path, quizzed_source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unread = quizzed_source.with_name("bad000000000.md")
    unread.write_bytes(b"---\ntype: source\ntitle: \xff\n---\n")
    entries = [quizzed("due", slug=s, check=_check("sound")) for s in (unread.stem, SLUG)]
    assert _run(vault, Launcher(ended("studio", quizzes=entries))) is None
    assert "bad000000000: `quiz_checked_date` not set" in capsys.readouterr().err
    assert _checked_date(vault) == TODAY


def test_a_check_the_note_would_not_take_costs_the_report_nothing(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = quizzed("due", check=_check("sound"))
    assert _run(vault, Launcher(ended("studio", quizzes=[entry]))) is None
    assert "## Quizzes" in _note(vault)
    assert "999999999999: `quiz_checked_date` not set" in capsys.readouterr().err
