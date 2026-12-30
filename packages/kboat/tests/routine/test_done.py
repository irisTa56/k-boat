"""Which reviews a run takes off the reader's list, and what puts one back."""

import re
from pathlib import Path

import pytest

from kboat.lock import vault_lock
from kboat.routine.phase import Ended
from kboat.routine.run import run

from .world import QUIET, Launcher, broken, capture, distilled, ended, failed, quizzed, repo, stats

TODAY = "2026-12-25"
EARLIER = "2026-12-20"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    made = tmp_path / "vault"
    (made / "Reviews").mkdir(parents=True)
    return made


def _run(vault: Path, launch: Launcher) -> str | None:
    return run(vault, TODAY, launch, wait_s=0.01, retry_s=0)


def _review(vault: Path, day: str) -> Path:
    return vault / "Reviews" / f"{day}.md"


def _held(body: str, done: str = "done: false\n") -> str:
    return f"---\ntype: review\ndate: {EARLIER}\n{done}mine: kept\n---\n\n{body}"


def _after(vault: Path, held: str) -> str:
    """What an earlier day's review that held `held` holds after a run."""
    _review(vault, EARLIER).write_text(held, encoding="utf-8")
    _run(vault, Launcher())
    return _review(vault, EARLIER).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("- [x] ingest: a\n- [X] ingest: b\n- [-] ingest: c\n", id="all ticked"),
        pytest.param("no box, `- [ ] ` in its words alone\n", id="none"),
    ],
)
def test_a_review_with_nothing_left_to_tick_is_done(vault: Path, body: str) -> None:
    assert _after(vault, _held(body)) == _held(body, "done: true\n")


@pytest.mark.parametrize(
    "line",
    [
        "- [ ] ingest: b",
        "  - [ ] nested",
        "* [ ] mine",
        "-  [ ] two spaces",
        "-\t[ ] a tab",
        "+ [ ] mine",
        "1. [ ] mine",
        "> - [ ] quoted",
        "- [ ] notebooks: no note references the notebook `nb` T",
    ],
)
def test_a_review_with_a_box_left_unticked_is_not_done(vault: Path, line: str) -> None:
    held = _held(f"- [x] ingest: a\n{line}\n- [x] ingest: c\n")
    assert _after(vault, held) == held


def test_a_quiz_to_answer_keeps_the_newest_review_alone_on_the_list(vault: Path) -> None:
    """Each run lists it anew, so an older review's box for it asks for nothing more."""
    due = Launcher(ended("studio", quizzes=[quizzed("due")]))
    _run(vault, due)
    first = _review(vault, TODAY)
    assert "\ndone: false\n" in first.read_text(encoding="utf-8")
    first.rename(_review(vault, EARLIER))
    _run(vault, due)
    assert "\ndone: true\n" in _review(vault, EARLIER).read_text(encoding="utf-8")
    assert "\ndone: false\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_an_older_review_with_a_quiz_and_another_box_stays_on_the_list(vault: Path) -> None:
    held = _held("- [ ] quiz: round 1 of A\n- [ ] ingest: b\n")
    assert _after(vault, held) == held


def test_the_box_that_drops_a_quiz_keeps_no_review_on_the_list(vault: Path) -> None:
    # Written into the day's own review, where a box for the quiz itself would count.
    body = "- quiz: A\n  - [ ] drop this quiz and its remaining rounds `quiz-9`\n"
    _review(vault, TODAY).write_text(_held(body), encoding="utf-8")
    _run(vault, Launcher())
    assert "\ndone: true\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_a_quiz_that_failed_and_was_not_made_again_waits_for_a_person(vault: Path) -> None:
    why = "NotebookLM refused another"
    again = quizzed("not_made", round=None, grades={}, reason=why)
    assert _run(vault, Launcher(ended("studio", quizzes=[again]))) is None
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "\ndone: false\n" in note
    _, _, needs = note.partition("#### Needs a person\n")
    needs = needs.partition("\n#### ")[0].partition("\n> [!")[0]
    # Each box with the lines indented under it.
    items = re.findall(r"^- \[ \] .*(?:\n(?:  .*)?)*", needs, flags=re.MULTILINE)
    assert [item for item in items if "Quizzed" in item and why in item]


def test_a_quiz_that_was_never_made_waits_for_no_one(vault: Path) -> None:
    unmade = quizzed("not_made", quiz_id=None, round=None, grades={})
    assert _run(vault, Launcher(ended("studio", quizzes=[unmade]))) is None
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "Nothing needs a person." in note
    assert "\ndone: true\n" in note


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(ended("studio", quizzes=[quizzed("retry")]), id="a quiz left to retry"),
        pytest.param(ended("studio", 1, stopped="NotebookLM could not be opened: x"), id="stopped"),
        pytest.param(broken("studio"), id="no report"),
        pytest.param(
            ended("studio", anomalies=[{"path": "Sources/abc.md", "error": "not UTF-8"}]),
            id="a source note not read",
        ),
        pytest.param(
            ended(
                "studio",
                quizzes=[quizzed("broke", round=None, grades={}, reason="an unexpected error: x")],
            ),
            id="a quiz that broke",
        ),
    ],
)
def test_an_older_quiz_stays_on_the_list_where_the_quizzes_were_not_listed(
    vault: Path, end: Ended
) -> None:
    _review(vault, EARLIER).write_text(_held("- [ ] quiz: round 2 of A\n"), encoding="utf-8")
    _run(vault, Launcher(end))
    assert "\ndone: false\n" in _review(vault, EARLIER).read_text(encoding="utf-8")


def test_a_review_the_reader_took_off_the_list_stays_off(vault: Path) -> None:
    held = _held("- [ ] ingest: a\n", "done: true\n")
    assert _after(vault, held) == held


@pytest.mark.parametrize(
    "held",
    [
        pytest.param(_held("a\n", ""), id="no done"),
        pytest.param(_held("a\n", "done: false\ndone: false\n"), id="two of them"),
        pytest.param("a\n", id="no frontmatter"),
        pytest.param("---\ndone: false\n", id="no end to it"),
    ],
)
def test_a_review_with_no_done_to_set_is_left_as_it_is(vault: Path, held: str) -> None:
    assert _after(vault, held) == held


def test_a_review_that_cannot_be_read_costs_no_other_its_flag(vault: Path) -> None:
    _review(vault, "2026-12-19").write_bytes(b"\xff\n")
    assert "\ndone: true\n" in _after(vault, _held("a\n"))
    assert "\ndone: true\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_a_review_that_cannot_be_written_costs_no_other_its_flag(
    vault: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kboat.routine import report

    write = report.atomic_write_text

    def refusing(path: Path, text: str) -> None:
        if path.stem == "2026-12-19":
            raise PermissionError(f"refused: {path.name}")
        write(path, text)

    monkeypatch.setattr(report, "atomic_write_text", refusing)
    _review(vault, "2026-12-19").write_text(_held("a\n"), encoding="utf-8")
    assert "\ndone: true\n" in _after(vault, _held("a\n"))
    assert "refused: 2026-12-19.md" in capsys.readouterr().err


def test_a_second_run_with_something_to_check_puts_the_day_back_on_the_list(vault: Path) -> None:
    _run(vault, Launcher())
    assert "\ndone: true\n" in _review(vault, TODAY).read_text(encoding="utf-8")
    _run(vault, Launcher(ended("ingest", captures=[capture("needs_human")])))
    assert "\ndone: false\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_a_second_run_with_nothing_to_check_leaves_the_day_off_the_list(vault: Path) -> None:
    held = f"---\ntype: review\ndate: {TODAY}\ndone: true\n---\n\n- [ ] ingest: a\n"
    _review(vault, TODAY).write_text(held, encoding="utf-8")
    _run(vault, Launcher())
    assert "\ndone: true\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_a_run_shut_out_of_the_vault_sets_no_review_done(vault: Path) -> None:
    held = _held("a\n")
    _review(vault, EARLIER).write_text(held, encoding="utf-8")
    with vault_lock(vault):
        _run(vault, Launcher())
    assert _review(vault, EARLIER).read_text(encoding="utf-8") == held


_ABSENT = {"name": "root", "status": "failed", "detail": "absent", "paths": []}


@pytest.mark.parametrize(
    ("end", "settled"),
    [
        pytest.param(ended("doctor", 1, checks=[_ABSENT]), False, id="a precondition not met"),
        pytest.param(broken("doctor"), False, id="no precondition checked"),
        pytest.param(broken("auth"), True, id="a login no longer good"),
    ],
)
def test_a_run_whose_preconditions_do_not_hold_writes_its_report_alone(
    vault: Path, end: Ended, settled: bool
) -> None:
    _review(vault, EARLIER).write_text(_held("a\n"), encoding="utf-8")
    _run(vault, Launcher(end))
    assert "## Run " in _review(vault, TODAY).read_text(encoding="utf-8")
    done = "done: true\n" if settled else "done: false\n"
    assert _review(vault, EARLIER).read_text(encoding="utf-8") == _held("a\n", done)


def test_whatever_waits_for_a_person_has_a_box(vault: Path) -> None:
    entry = distilled("not_distilled", warnings=["a warning"])
    _run(vault, Launcher(ended("distill", sources=[entry])))
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "\n- [ ] distill: not_distilled" in note
    assert "\n- [ ] distill: dddddddddddd: a warning" in note


_PROVENANCE = {"title": "Some concept", "action": "provenance", "why": "refused"}
_EVICTED = {"name": "evicted_files", "status": "warning", "detail": "1 file", "paths": ["/v/a.md"]}
_BOTH = {"slug": "ffffffffffff", "title": "Both ticked"}


@pytest.mark.parametrize(
    ("end", "told"),
    [
        (ended("ingest", captures=[capture("blocked")]), "ingest: blocked"),
        (ended("ingest", captures=[capture("already_blocked")]), "ingest: already_blocked"),
        (ended("ingest", captures=[capture("already_dismissed")]), "ingest: already_dismissed"),
        (ended("ingest", captures=[capture("already_distilled")]), "ingest: already_distilled"),
        (
            ended("distill", sources=[distilled("distilled", not_made=[_PROVENANCE])]),
            "distill: Some concept does not say",
        ),
        (
            ended("validate", stats=stats(summary_unrecoverable=3)),
            "backlog: summary_unrecoverable is 3",
        ),
        (ended("doctor", checks=[_EVICTED]), "doctor: evicted_files"),
        (ended("refresh", failed=[failed("no_such_repo")]), "refresh: no_such_repo"),
        (ended("ingest", repos=[repo("not_a_repository")]), "ingest: not_a_repository"),
    ],
)
def test_what_no_run_mends_has_a_box_though_it_notifies_nothing(
    vault: Path, end: Ended, told: str
) -> None:
    assert _run(vault, Launcher(end)) is None
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    _, _, needs = note.partition("#### Needs a person\n")
    lines = needs.partition("\n> [!info]")[0].splitlines()
    [at] = [i for i, line in enumerate(lines) if line.startswith(f"- [ ] {told}")]
    assert lines[at + 1].startswith("  - see `kboat-")
    assert "\ndone: false\n" in note


def test_dispositions_that_contradict_have_one_box_between_two_phases(vault: Path) -> None:
    lifecycle = QUIET["distill"]["lifecycle"] | {"ambiguous": [_BOTH]}
    violation = {"path": "Sources/f.md", "field": "_dispositions", "code": "ambiguous"}
    ends = [ended("distill", lifecycle=lifecycle), ended("validate", violations=[violation])]
    _run(vault, Launcher(*ends))
    lines = _review(vault, TODAY).read_text(encoding="utf-8").splitlines()
    [box] = [line for line in lines if line.startswith("- [ ] ")]
    assert box.startswith("- [ ] validate: Sources/f.md")


def test_a_capture_of_what_is_there_to_read_keeps_no_review_on_the_list(vault: Path) -> None:
    _run(vault, Launcher(ended("ingest", captures=[capture("already_ingested")])))
    assert "\ndone: true\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_what_is_left_to_the_next_run_keeps_no_review_on_the_list(vault: Path) -> None:
    kept = ended("ingest", captures=[capture("retry", capture="kept")])
    _run(vault, Launcher(kept, ended("validate", stats=stats(queued_count=1))))
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "Nothing needs a person." in note
    assert "\n- ingest: retry" in note
    assert "\n- validate: backlog: `queued_count` 1\n" in note
    assert "\ndone: true\n" in note


def test_a_review_already_done_is_not_written_again(vault: Path) -> None:
    path = _review(vault, EARLIER)
    path.write_text(_held("a\n", "done: true\n"), encoding="utf-8")
    # A write puts a new file in its place.
    before = path.stat().st_ino
    _run(vault, Launcher())
    assert path.stat().st_ino == before
