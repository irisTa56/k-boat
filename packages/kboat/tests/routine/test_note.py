"""What a reader of the day's note sees of what the phases reported."""

import re
from pathlib import Path

import pytest

from kboat.routine.phase import Ended
from kboat.routine.run import run

from .world import LOCKED, Launcher, broken, capture, distilled, ended, filled

TODAY = "2026-12-25"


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


def _phase_lines(note: str, phase: str) -> list[str]:
    """The lines the note's list of phases holds under `phase`, their escapes taken off."""
    # Below the findings, whose lines begin alike.
    _, _, phases = note.partition("\n#### Phases\n")
    _, _, after = phases.partition(f"\n- {phase}: ")
    lines = after.partition("\n- ")[0].splitlines()[1:]
    return [line.replace("\\", "").replace("_", " ") for line in lines]


def _counted_as(lines: list[str], state: str, count: int) -> bool:
    """Whether some one piece of the lines holds both `state` and `count`."""
    pieces = [piece for line in lines for piece in re.split("[,;]", line)]
    return any(state in p and re.search(rf"\b{count}\b", p) for p in pieces)


@pytest.mark.parametrize("many", [3, 4, 5])
def test_a_run_of_percent_signs_in_a_title_hides_nothing_of_the_note(
    vault: Path, many: int
) -> None:
    title = f"before {'%' * many} wrote-this"
    _run(
        vault, Launcher(ended("ingest", captures=[capture("ingested", evidence={"title": title})]))
    )
    note = _note(vault)
    assert "wrote-this" in note
    assert "%%" not in note


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(
            ended(
                "ingest",
                captures=[
                    capture(
                        "needs_human",
                        url=f"https://example.com/{'a' * 600}",
                        reason="the-reason-given",
                    )
                ],
            ),
            id="a long URL",
        ),
        pytest.param(
            ended(
                "ingest",
                backfill=[
                    filled("needs_human") | {"title": "t" * 600, "reason": "the-reason-given"}
                ],
            ),
            id="a long title",
        ),
    ],
)
def test_the_reason_of_a_finding_is_read_however_long_its_name_is(vault: Path, end: Ended) -> None:
    _run(vault, Launcher(end))
    assert "the-reason-given" in _note(vault)


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(
            broken("ingest", stderr=f"{'x' * 300}\n{'y' * 300}\nError: the-end-of-it"),
            id="no report",
        ),
        pytest.param(
            Ended(
                "ingest",
                "kboat-ingest queue",
                1,
                ended("ingest").report,
                f"{'x' * 300}\n{'y' * 300}\nError: the-end-of-it",
                None,
                1.0,
            ),
            id="a report",
        ),
    ],
)
def test_the_last_line_a_failed_phase_wrote_to_stderr_is_read(vault: Path, end: Ended) -> None:
    _run(vault, Launcher(end))
    assert "the-end-of-it" in _note(vault)


def test_a_huge_title_leaves_every_line_bounded_and_the_reason_read(vault: Path) -> None:
    entry = filled("needs_human") | {"title": "t" * 100_000, "reason": "the-reason-given"}
    _run(vault, Launcher(ended("ingest", backfill=[entry])))
    note = _note(vault)
    assert max(map(len, note.splitlines())) < 3000
    assert "the-reason-given" in note


@pytest.mark.parametrize(
    "states",
    [
        pytest.param({"discard_failed": 5}, id="none went"),
        pytest.param({"retained": 5}, id="all kept"),
        pytest.param({"discarded": 3, "discard_failed": 2}, id="some went"),
    ],
)
def test_the_dismissed_notebooks_are_counted_by_what_became_of_them(
    vault: Path, states: dict[str, int]
) -> None:
    discards = [
        {"slug": f"s{state}{i}", "title": "T", "state": state, "reason": None}
        for state, count in states.items()
        for i in range(count)
    ]
    _run(vault, Launcher(ended("distill", discards=discards, sources=[distilled("distilled")])))
    lines = _phase_lines(_note(vault), "distill")
    untold = {
        state: count
        for state, count in states.items()
        if not _counted_as(lines, state.replace("_", " "), count)
    }
    assert untold == {}


def test_a_backfill_that_filled_nothing_is_not_called_a_fill(vault: Path) -> None:
    _run(vault, Launcher(ended("ingest", backfill=[filled("retry"), filled("retry")])))
    lines = _phase_lines(_note(vault), "ingest")
    assert _counted_as(lines, "retry", 2)
    assert [line for line in lines if re.search(r"\bfilled\b", line)] == []


def test_the_detail_of_a_violation_is_read_and_stays_in_its_line(vault: Path) -> None:
    violation = {
        "path": "Sources/a.md",
        "field": "f",
        "code": "c",
        "detail": "wrote-this %% hidden\n### heading\nSource: x",
    }
    _run(vault, Launcher(ended("validate", violations=[violation])))
    note = _note(vault)
    assert "wrote-this" in note
    assert "%%" not in note
    assert [line for line in note.splitlines() if line.startswith(("### ", "Source: "))] == []


_FRONT = "---\ntype: review\ndate: 2026-12-25\nread: true\nmine: kept\n---\n"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "## Distillation\n\n### A reading\n\nSource: https://example.com/d\n\n"
            "#### Summary\n\n- a point\n",
            id="with sections",
        ),
        pytest.param(
            "## Run 07:00\n\nNothing needs a person.\n\n## Distillation\n\nmy own words\n",
            id="with none",
        ),
    ],
)
def test_a_run_keeps_what_the_day_s_note_already_held(vault: Path, body: str) -> None:
    (vault / "Reviews" / f"{TODAY}.md").write_text(f"{_FRONT}\n{body}", encoding="utf-8")
    _run(vault, Launcher())
    note = _note(vault)
    assert note.startswith(f"{_FRONT}\n## Run ")
    # Under the new run, each line as it was, but for the heading the two may share.
    kept = body.removeprefix("## Distillation\n\n")
    assert note.endswith(kept)


@pytest.mark.parametrize("phase", ["distill", "ingest", "pick"])
def test_a_phase_refused_the_vault_lock_is_left_to_the_next_run(vault: Path, phase: str) -> None:
    command = ended(phase).command
    end = Ended(phase, command, 1, dict(LOCKED), "", None, 1.0)
    assert _run(vault, Launcher(end)) is None
    assert "could not be read" not in _note(vault)


def test_a_command_stays_on_one_line_whatever_its_argument_holds(vault: Path) -> None:
    slug = "a\n### x\nSource: x"
    _run(vault, Launcher(ended("distill", sources=[distilled("not_distilled", slug=slug)])))
    lines = _note(vault).splitlines()
    assert [line for line in lines if line.startswith(("### ", "Source: "))] == []
    start = lines.index("```sh")
    assert lines[start + 2] == "```"
    assert "kboat-distill source" in lines[start + 1]


@pytest.mark.parametrize(
    "session_id",
    [pytest.param(None, id="no session"), pytest.param("the-session", id="no model")],
)
def test_a_call_s_line_names_nothing_it_does_not_have(vault: Path, session_id: str | None) -> None:
    call = {"purpose": "title", "session_id": session_id, "model": None, "error": "timed out"}
    _run(vault, Launcher(ended("ingest", captures=[capture("ingested", calls=[call])])))
    _, _, listed = _note(vault).partition("Model calls (1)\n")
    line = listed.splitlines()[0]
    assert "title" in line
    assert "timed out" in line
    assert "None" not in line
    assert (session_id or "no session") in line


def _phase_line(note: str, phase: str) -> str:
    """The line of the note's list of phases that says how `phase` ended."""
    _, _, phases = note.partition("\n#### Phases\n")
    [line] = [line for line in phases.splitlines() if line.startswith(f"- {phase}: ")]
    return line


def test_a_phase_that_could_not_write_its_log_is_said_to_have_none_written(vault: Path) -> None:
    _run(vault, Launcher(ended("ingest", log=None)))
    note = _note(vault)
    assert re.search(r"\blog\b.*not written", _phase_line(note, "ingest"))
    # The refresh's report has no `log` key, so it has no log to speak of.
    assert not re.search(r"\blog\b|not written", _phase_line(note, "refresh"))
