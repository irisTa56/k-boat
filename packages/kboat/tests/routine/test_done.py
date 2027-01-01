"""Which reviews a run takes off the reader's list, and what puts one back."""

import re
from pathlib import Path

import pytest

from kboat.lock import vault_lock
from kboat.routine.phase import Ended
from kboat.routine.run import run

from .world import QUIET, Launcher, broken, distilled, ended, failed, quizzed, stats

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


def _day_after(vault: Path) -> str:
    """What the day's review holds after the next day's run."""
    run(vault, "2026-12-26", Launcher(), wait_s=0.01, retry_s=0)
    return _review(vault, TODAY).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("- [x] distill: a\n- [X] distill: b\n- [-] distill: c\n", id="all ticked"),
        pytest.param("no box, `- [ ] ` in its words alone\n", id="none"),
    ],
)
def test_a_review_with_nothing_left_to_tick_is_done(vault: Path, body: str) -> None:
    assert _after(vault, _held(body)) == _held(body, "done: true\n")


@pytest.mark.parametrize(
    "line",
    [
        "- [ ] distill: b",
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
    held = _held(f"- [x] distill: a\n{line}\n- [x] distill: c\n")
    assert _after(vault, held) == held


def _candidate(merge: str, keep: str) -> str:
    return f"- `merge candidate:` A and B\n  - [{merge}] merge\n  - [{keep}] keep separate\n"


@pytest.mark.parametrize(("merge", "keep"), [("x", " "), (" ", "x"), ("X", " "), (" ", "-")])
def test_a_merge_candidate_waits_for_one_of_its_two_boxes(
    vault: Path, merge: str, keep: str
) -> None:
    body = f"{_candidate(merge, keep)}- [x] distill: a\n"
    assert _after(vault, _held(body)) == _held(body, "done: true\n")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(_candidate(" ", " "), id="neither"),
        pytest.param(_candidate("x", "x"), id="both"),
        pytest.param(f"{_candidate('x', ' ')}- [ ] distill: a\n", id="another box below"),
        pytest.param(_candidate("x", " ") + _candidate(" ", " "), id="another candidate"),
        pytest.param("- [x] merge\n- [ ] keep separate\n", id="boxes of no candidate"),
    ],
)
def test_a_merge_candidate_not_settled_keeps_its_review_on_the_list(vault: Path, body: str) -> None:
    assert _after(vault, _held(body)) == _held(body)


def _written(first: str = "", merge: str = "", between: str = "", keep: str = "") -> str:
    """A candidate with what its reader wrote: `merge` and `keep` after a box's label, `first`
    and `between` as lines of their own above each box, and `{m}` and `{k}` for the two ticks.
    """
    return (
        f"- `merge candidate:` A and B\n{first}"
        f"  - [{{m}}] merge{merge}\n{between}"
        f"  - [{{k}}] keep separate{keep}\n"
    )


_WRITTEN = [
    pytest.param(_written(merge=" (keep the title A)"), id="words after merge"),
    pytest.param(_written(merge="（A を残す）"), id="japanese directly after merge"),  # noqa: RUF001
    pytest.param(_written(keep=" (not this)"), id="words after keep separate"),
    pytest.param(_written(keep="（これではない）"), id="japanese directly after keep separate"),  # noqa: RUF001
    pytest.param(_written(first="  - A is the older one\n"), id="an item under the first line"),
    pytest.param(_written(first="  A is the older one\n"), id="a line under the first line"),
    pytest.param(_written(between="    - keep the title A\n"), id="an item under a box"),
    pytest.param(_written(between="  keep the title A\n"), id="a line between the boxes"),
    pytest.param(_written(between="\n"), id="a blank line between the boxes"),
    pytest.param(_written(first="A is the older one\n"), id="an unindented line above the boxes"),
    pytest.param(_written(first="- A is the older one\n"), id="an unindented item above the boxes"),
    pytest.param(_written(between="keep the title A\n"), id="an unindented line between the boxes"),
    pytest.param(_written(between="\nkeep the title A\n\n"), id="a paragraph between the boxes"),
    pytest.param(_written() + "    - keep the title A\n", id="an item under the last box"),
]


@pytest.mark.parametrize("shape", _WRITTEN)
@pytest.mark.parametrize(("merge", "keep"), [("x", " "), (" ", "x")], ids=["merge", "keep"])
def test_a_merge_candidate_its_reader_wrote_in_is_settled_by_one_tick(
    vault: Path, shape: str, merge: str, keep: str
) -> None:
    body = f"{shape.format(m=merge, k=keep)}- [x] distill: a\n"
    assert _after(vault, _held(body)) == _held(body, "done: true\n")


@pytest.mark.parametrize("shape", _WRITTEN)
@pytest.mark.parametrize(("merge", "keep"), [(" ", " "), ("x", "x")], ids=["neither", "both"])
def test_a_merge_candidate_its_reader_wrote_in_still_waits_without_one_answer(
    vault: Path, shape: str, merge: str, keep: str
) -> None:
    body = shape.format(m=merge, k=keep)
    assert _after(vault, _held(body)) == _held(body)


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(_written(first="  - [ ] ask Bob\n"), id="under the first line"),
        pytest.param(_written(between="  - [ ] ask Bob\n"), id="between the boxes"),
        pytest.param(_written(between="    - [ ] ask Bob\n"), id="under a box"),
        pytest.param(_written() + "  - [ ] ask Bob\n", id="under the last box"),
    ],
)
@pytest.mark.parametrize(("merge", "keep"), [("x", " "), (" ", "x")], ids=["merge", "keep"])
def test_a_task_of_the_reader_s_own_in_a_candidate_still_waits(
    vault: Path, shape: str, merge: str, keep: str
) -> None:
    body = shape.format(m=merge, k=keep)
    assert _after(vault, _held(body)) == _held(body)


@pytest.mark.parametrize("shape", [pytest.param(_written(), id="as offered"), *_WRITTEN])
@pytest.mark.parametrize("at", [0, 1, 2], ids=["first", "middle", "last"])
def test_a_merge_candidate_is_not_answered_by_the_ticks_of_its_neighbours(
    vault: Path, shape: str, at: int
) -> None:
    body = "".join(shape.format(m=" " if i == at else "x", k=" ") for i in range(3))
    assert _after(vault, _held(body)) == _held(body)


def test_the_day_s_own_review_stays_on_the_list_whatever_it_holds(vault: Path) -> None:
    _run(vault, Launcher())
    assert "\ndone: false\n" in _review(vault, TODAY).read_text(encoding="utf-8")
    assert "\ndone: true\n" in _day_after(vault)


def test_a_quiz_to_answer_keeps_no_review_on_the_list_past_its_day(vault: Path) -> None:
    """Each run offers it anew."""
    _run(vault, Launcher(ended("studio", quizzes=[quizzed("due")])))
    assert "## Quizzes" in _review(vault, TODAY).read_text(encoding="utf-8")
    assert "\ndone: true\n" in _day_after(vault)


def test_a_question_that_may_be_wrong_keeps_no_review_on_the_list_past_its_day(vault: Path) -> None:
    """Each review that lists the quiz links to it until it is done with."""
    _run(vault, Launcher(ended("studio", quizzes=[quizzed("due", open_errors=[1])])))
    assert "Question 1" in _review(vault, TODAY).read_text(encoding="utf-8")
    assert "\ndone: true\n" in _day_after(vault)


def test_a_quiz_that_failed_and_was_not_made_again_waits_for_a_person(vault: Path) -> None:
    why = "NotebookLM refused another"
    again = quizzed("not_made", round=None, reason=why)
    assert _run(vault, Launcher(ended("studio", quizzes=[again]))) is None
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "\ndone: false\n" in note
    _, _, needs = note.partition("#### Needs a person\n")
    needs = needs.partition("\n#### ")[0].partition("\n> [!")[0]
    # Each box with the lines indented under it.
    items = re.findall(r"^- \[ \] .*(?:\n(?:  .*)?)*", needs, flags=re.MULTILINE)
    assert [item for item in items if "Quizzed" in item and why in item]


def test_a_quiz_that_was_never_made_waits_for_no_one(vault: Path) -> None:
    unmade = quizzed("not_made", quiz_id=None, round=None)
    assert _run(vault, Launcher(ended("studio", quizzes=[unmade]))) is None
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "#### Needs a person" not in note
    assert "\ndone: true\n" in _day_after(vault)


def test_a_review_the_reader_took_off_the_list_stays_off(vault: Path) -> None:
    held = _held("- [ ] distill: a\n", "done: true\n")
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
    held = f"---\ntype: review\ndate: {TODAY}\ndone: true\n---\n"
    _review(vault, TODAY).write_text(held, encoding="utf-8")
    _run(vault, Launcher(ended("distill", sources=[distilled("not_distilled")])))
    assert "\ndone: false\n" in _review(vault, TODAY).read_text(encoding="utf-8")


def test_a_second_run_with_nothing_to_check_leaves_the_day_off_the_list(vault: Path) -> None:
    held = f"---\ntype: review\ndate: {TODAY}\ndone: true\n---\n\n- [ ] distill: a\n"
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


def test_what_is_left_to_the_next_run_keeps_no_review_on_the_list(vault: Path) -> None:
    kept = ended("studio", quizzes=[quizzed("retry")])
    _run(vault, Launcher(kept, ended("validate", stats=stats(queued_count=1))))
    note = _review(vault, TODAY).read_text(encoding="utf-8")
    assert "#### Needs a person" not in note
    assert "\n- studio: retry" in note
    assert "\n- validate: backlog: `queued_count` 1\n" in note
    assert "\ndone: true\n" in _day_after(vault)


def test_a_review_already_done_is_not_written_again(vault: Path) -> None:
    path = _review(vault, EARLIER)
    path.write_text(_held("a\n", "done: true\n"), encoding="utf-8")
    # A write puts a new file in its place.
    before = path.stat().st_ino
    _run(vault, Launcher())
    assert path.stat().st_ino == before
