"""Behavior tests for the whole phase (`kboat.studio.phase`)."""

import contextlib
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from notebooklm import exceptions

from kboat.frontmatter import parse_frontmatter
from kboat.lock import vault_lock
from kboat.nblm import NotebookLM, NotebookLMUnavailableError, Output
from kboat.routine.verdict import Finding, judge
from kboat.studio.phase import run_phase

from ..distill.world import SLUG, TODAY, Account, World, source
from ..routine.world import ended
from .test_record import finished, record


class Studio(Account):
    """The account, with a Studio in its notebook."""

    def __init__(self) -> None:
        super().__init__()
        self.held: list[Output] = []
        self.asked: list[str] = []
        self.opened = 0

    def set_persona(self, notebook_id: str) -> None:
        self._try("persona")
        self.asked.append("persona")

    def make_quiz(self, notebook_id: str) -> str:
        if "quiz" in self.failing:
            # As over the account's limit.
            raise exceptions.RateLimitError("quiz refused")
        self.asked.append("quiz")
        return "new-quiz"

    def outputs(self, notebook_id: str) -> tuple[Output, ...]:
        self._try("outputs")
        return tuple(self.held)

    def answered(self, *attempts: dict[str, Any], status: str = "completed") -> None:
        kept = record(attemptHistory=list(attempts)) if attempts else None
        self.held = [Output("quiz-1", status, kept)]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def studio() -> Studio:
    return Studio()


def phase(world: World, studio: Studio, **fields: str) -> tuple[dict[str, Any], bool]:
    if fields:
        world.note.write_text(source(**fields), encoding="utf-8")

    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        studio.opened += 1
        studio._try("open")
        yield studio

    return run_phase(vault=world.vault, today=TODAY, open_nblm=opened)


def only(done: tuple[dict[str, Any], bool]) -> dict[str, Any]:
    report, unread = done
    assert (report["stopped"], unread) == (None, False)
    [entry] = report["quizzes"]
    return entry


def held(world: World) -> dict[str, Any]:
    return parse_frontmatter(world.note.read_text(encoding="utf-8"))


def test_a_source_marked_distill_gets_a_quiz_the_same_day(world: World, studio: Studio) -> None:
    entry = only(phase(world, studio, filed_date=""))

    assert (entry["slug"], entry["outcome"], entry["round"]) == (SLUG, "made", 1)
    assert studio.asked == ["persona", "quiz"]
    assert held(world)["quiz_id"] == entry["quiz_id"] == "new-quiz"
    assert entry["warnings"] == []


@pytest.mark.parametrize(
    "fields",
    [
        {"distill": "false"},
        {"dismiss": "true"},
        {"blocked": "true"},
        {"notebooklm_id": ""},
        {"distilled_date": TODAY},
        {"dismiss": "true", "quiz_id": "quiz-1"},
        {"distill": "false", "quiz_id": "quiz-1"},
    ],
)
def test_no_other_source_gets_one_and_notebooklm_is_not_even_opened(
    world: World, studio: Studio, fields: dict[str, str]
) -> None:
    report, _ = phase(world, studio, **fields)

    assert (report["quizzes"], studio.asked, studio.opened) == ([], [], 0)


def test_a_quiz_that_was_refused_is_left_to_the_next_run(world: World, studio: Studio) -> None:
    studio.failing.add("quiz")

    entry = only(phase(world, studio))

    assert (entry["outcome"], entry["quiz_id"]) == ("not_made", None)
    assert "quiz refused" in entry["reason"]
    assert "quiz_id" not in held(world)


def quiz_raising(studio: Studio, error: Exception) -> None:
    def refuse(notebook_id: str) -> str:
        raise error

    studio.make_quiz = refuse


def notified_by_the_daily_run(done: tuple[dict[str, Any], bool]) -> list[Finding]:
    report, _ = done
    return [f for f in judge(ended("studio", **report)) if f.phase == "studio" and f.notify]


def rpc_error(rpc_code: int | None, name: str) -> Any:
    """A bare `RPCError`, which says by its code alone whether it passes."""
    return pytest.param(exceptions.RPCError(name, rpc_code=rpc_code), id=name)


LASTING_RPC_ERRORS = [
    rpc_error(3, "invalid-argument"),
    rpc_error(9, "failed-precondition"),
    rpc_error(400, "bad-request"),
    rpc_error(None, "unreadable-answer"),
]


@pytest.mark.parametrize(
    "error",
    [
        exceptions.DecodingError("another format"),
        exceptions.ClientError("no such notebook"),
        *LASTING_RPC_ERRORS,
    ],
)
def test_a_quiz_no_later_run_would_get_made_is_notified(
    world: World, studio: Studio, error: Exception
) -> None:
    quiz_raising(studio, error)

    notified = notified_by_the_daily_run(phase(world, studio))

    assert any(str(error) in f.text for f in notified)
    assert "quiz_id" not in held(world)


@pytest.mark.parametrize(
    "error",
    [
        exceptions.ServerError("unwell"),
        exceptions.RateLimitError("slow down"),
        rpc_error(8, "resource-exhausted"),
        rpc_error(13, "internal"),
        rpc_error(14, "unavailable"),
        rpc_error(503, "service-unavailable"),
    ],
)
def test_a_quiz_a_later_run_may_get_made_is_not_notified(
    world: World, studio: Studio, error: Exception
) -> None:
    quiz_raising(studio, error)

    assert notified_by_the_daily_run(phase(world, studio)) == []
    assert "quiz_id" not in held(world)


def test_no_quiz_is_made_from_a_notebook_that_lost_its_original(
    world: World, studio: Studio
) -> None:
    studio.holding["nb"] = [h for h in studio.holding["nb"] if h.kind == "gemini_chat"]

    entry = only(phase(world, studio))

    assert (entry["outcome"], "quiz" in studio.asked) == ("not_made", False)
    assert entry["reason"]
    assert "quiz_id" not in held(world)


def test_a_quiz_stands_where_the_persona_was_refused(world: World, studio: Studio) -> None:
    studio.failing.add("persona")

    entry = only(phase(world, studio))

    assert (entry["outcome"], held(world)["quiz_id"]) == ("made", "new-quiz")
    [warning] = entry["warnings"]
    assert "persona refused" in warning


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_quiz_the_vault_did_not_take_the_id_of_is_not_said_to_be_made(
    world: World, studio: Studio
) -> None:
    with vault_lock(world.vault):
        entry = only(phase(world, studio))
    assert (entry["outcome"], entry["quiz_id"]) == ("not_made", None)


def test_a_note_the_writer_would_refuse_has_no_quiz_asked_for(world: World, studio: Studio) -> None:
    text = source().replace("title: How", "title: Twice\ntitle: How")
    world.note.write_text(text, encoding="utf-8")
    assert only(phase(world, studio))["outcome"] == "not_made"
    assert studio.asked == []


def test_a_quiz_that_failed_is_made_again(world: World, studio: Studio) -> None:
    studio.answered(status="failed")

    entry = only(phase(world, studio, quiz_id="quiz-1"))

    assert (entry["outcome"], held(world)["quiz_id"]) == ("made", "new-quiz")


def test_a_quiz_made_again_for_one_that_failed_is_told(world: World, studio: Studio) -> None:
    studio.answered(status="failed")

    entry = only(phase(world, studio, quiz_id="quiz-1"))

    assert entry["outcome"] == "made"
    assert entry["warnings"]


@pytest.mark.parametrize("distilled_date", ["", "2026-06-09"])
def test_a_quiz_that_failed_and_is_refused_again_is_asked_for_on_a_later_run(
    world: World, studio: Studio, distilled_date: str
) -> None:
    studio.answered(status="failed")
    studio.failing.add("quiz")

    first = only(phase(world, studio, quiz_id="quiz-1", distilled_date=distilled_date))
    assert (first["outcome"], studio.deleted) == ("not_made", [])
    studio.failing.clear()
    later = only(phase(world, studio))

    assert (later["outcome"], held(world)["quiz_id"], studio.deleted) == ("made", "new-quiz", [])


# The reading of 2026-06-02 is not yet distilled on `TODAY`, 2026-06-12.
@pytest.mark.parametrize(
    ("attempts", "outcome", "number", "completed"),
    [
        ([], "due", 1, None),
        ([finished("2026-06-10", "correct", "incorrect")], "due", 1, None),
        ([finished("2026-06-10", "correct")], "waiting", 2, ["2026-06-10"]),
        ([finished("2026-06-05", "correct")], "due", 2, ["2026-06-05"]),
    ],
)
def test_a_quiz_made_before_is_told_by_where_its_rounds_stand(
    world: World,
    studio: Studio,
    attempts: list[dict[str, Any]],
    outcome: str,
    number: int,
    completed: list[str] | None,
) -> None:
    studio.answered(*attempts)

    entry = only(phase(world, studio, quiz_id="quiz-1"))

    assert (entry["outcome"], entry["round"]) == (outcome, number)
    assert held(world).get("quiz_completed_dates") == completed
    assert studio.asked == []


def dates(*days: str) -> str:
    return "".join(f"\n  - {day}" for day in days)


def test_a_round_completed_before_stands_though_notebooklm_lost_its_attempts(
    world: World, studio: Studio
) -> None:
    studio.answered()
    fields = {"quiz_id": "quiz-1", "quiz_completed_dates": dates("2026-06-05")}

    entry = only(phase(world, studio, **fields))

    assert (entry["outcome"], entry["round"]) == ("due", 2)
    assert held(world)["quiz_completed_dates"] == ["2026-06-05"]


def test_a_quiz_whose_next_round_is_not_due_is_not_asked_after(
    world: World, studio: Studio
) -> None:
    studio.failing.add("outputs")
    fields = {"quiz_id": "quiz-1", "quiz_completed_dates": dates("2026-06-10")}

    entry = only(phase(world, studio, **fields))

    assert (entry["outcome"], entry["round"]) == ("waiting", 2)


def test_completed_dates_that_are_none_are_told_and_keep_the_notebook(
    world: World, studio: Studio
) -> None:
    studio.answered(*THREE_ROUNDS)
    fields = {"quiz_id": "quiz-1", "quiz_completed_dates": dates("soon")}

    entry = only(phase(world, studio, distilled_date="2026-06-09", **fields))

    assert (entry["outcome"], studio.deleted) == ("broke", [])
    assert "quiz_completed_dates" in entry["reason"]
    assert held(world)["quiz_completed_dates"] == ["soon"]


def test_a_quiz_made_anew_starts_with_no_round_complete(world: World, studio: Studio) -> None:
    studio.answered(status="failed")
    fields = {"quiz_id": "quiz-1", "quiz_completed_dates": dates("2026-06-01")}

    assert only(phase(world, studio, **fields))["outcome"] == "made"
    assert not held(world).get("quiz_completed_dates")


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_round_the_vault_did_not_take_is_left_to_the_next_run(
    world: World, studio: Studio
) -> None:
    studio.answered(*THREE_ROUNDS)
    world.note.write_text(source(quiz_id="quiz-1", distilled_date="2026-06-09"), encoding="utf-8")
    with vault_lock(world.vault):
        entry = only(phase(world, studio))
    assert (entry["outcome"], studio.deleted) == ("retry", [])
    assert only(phase(world, studio))["outcome"] == "finished"


THREE_ROUNDS = [finished(day, "correct") for day in ("2026-04-01", "2026-04-10", "2026-05-10")]


def test_the_notebook_goes_once_the_source_is_distilled_and_the_rounds_are_complete(
    world: World, studio: Studio
) -> None:
    studio.answered(*THREE_ROUNDS)

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09"))

    assert entry["outcome"] == "finished"
    assert entry["notebook"] == {"state": "discarded", "reason": None}
    assert studio.deleted == ["nb"]
    assert not held(world).get("quiz_id")
    assert not held(world).get("quiz_completed_dates")
    assert not held(world).get("notebooklm_id")


@pytest.mark.parametrize("fields", [{"distilled_date": ""}, {"keep": "true"}])
def test_the_notebook_stays_where_it_is_still_to_be_read_or_to_be_kept(
    world: World, studio: Studio, fields: dict[str, str]
) -> None:
    studio.answered(*THREE_ROUNDS)
    held_so_far = {"quiz_id": "quiz-1", "distilled_date": "2026-06-09"} | fields

    entry = only(phase(world, studio, **held_so_far))

    assert (entry["outcome"], studio.deleted) == ("finished", [])


@pytest.mark.parametrize("dropped_in_a_review", [False, True], ids=["finished", "dropped"])
def test_a_distilled_date_cleared_while_the_phase_runs_keeps_the_notebook(
    world: World, studio: Studio, dropped_in_a_review: bool
) -> None:
    studio.answered(*THREE_ROUNDS)
    if dropped_in_a_review:
        ticked(world, "  - [x] drop this quiz and its remaining rounds `quiz-1`")

    # NotebookLM is opened once the notes are listed, and before any notebook is discarded.
    def clear_distilled_date(call: str) -> None:
        if call == "open":
            text = world.note.read_text(encoding="utf-8")
            cleared = text.replace("distilled_date: 2026-06-09", "distilled_date:")
            world.note.write_text(cleared, encoding="utf-8")

    studio._try = clear_distilled_date

    phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09")

    assert (studio.deleted, held(world).get("notebooklm_id")) == ([], "nb")


def test_a_note_that_says_keep_and_then_not_keeps_its_notebook(
    world: World, studio: Studio
) -> None:
    # With every round on the note, no other write comes before the discard to be refused.
    complete = dates("2026-04-01", "2026-04-10", "2026-05-10")
    fields = {"quiz_id": "quiz-1", "quiz_completed_dates": complete}
    text = source(distilled_date="2026-06-09", keep="true", **fields)
    world.note.write_text(text.replace("keep: true", "keep: true\nkeep: false"), encoding="utf-8")

    phase(world, studio)

    assert studio.deleted == []


def test_a_kept_source_whose_quiz_is_complete_lets_its_notebook_go_once_keep_is_taken_off(
    world: World, studio: Studio
) -> None:
    studio.answered(*THREE_ROUNDS)

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09", keep="true"))

    assert (entry["outcome"], studio.deleted) == ("finished", [])
    assert (held(world)["notebooklm_id"], held(world)["quiz_id"]) == ("nb", "quiz-1")
    assert len(held(world)["quiz_completed_dates"]) == 3
    text = world.note.read_text(encoding="utf-8")
    world.note.write_text(text.replace("keep: true", "keep: false"), encoding="utf-8")
    phase(world, studio)
    assert (studio.deleted, held(world).get("quiz_id")) == (["nb"], None)


@pytest.mark.parametrize("kept", [record(attemptHistory="another shape"), "no such quiz"])
def test_a_quiz_whose_answers_cannot_be_read_keeps_the_notebook_and_is_told(
    world: World, studio: Studio, kept: object
) -> None:
    quiz_id = "another" if kept == "no such quiz" else "quiz-1"
    studio.held = [Output(quiz_id, "completed", kept)]

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09"))

    assert (entry["outcome"], studio.deleted) == ("unread", [])
    assert entry["reason"]


def outputs_raising(studio: Studio, error: Exception) -> None:
    def refuse(notebook_id: str) -> tuple[Output, ...]:
        raise error

    studio.outputs = refuse


@pytest.mark.parametrize(
    "error",
    [
        exceptions.NetworkError("unreachable"),
        exceptions.RateLimitError("slow down"),
        exceptions.ServerError("unwell"),
        rpc_error(4, "deadline-exceeded"),
        rpc_error(10, "aborted"),
        rpc_error(13, "internal"),
        rpc_error(429, "too-many-requests"),
        rpc_error(500, "server-error"),
        exceptions.AuthError("expired"),
    ],
)
def test_a_quiz_that_could_not_be_asked_after_is_left_to_the_next_run(
    world: World, studio: Studio, error: Exception
) -> None:
    outputs_raising(studio, error)
    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09"))
    assert (entry["outcome"], studio.deleted) == ("retry", [])


@pytest.mark.parametrize(
    "error",
    [
        exceptions.ClientError("no such notebook"),
        exceptions.DecodingError("another format"),
        *LASTING_RPC_ERRORS,
    ],
)
def test_a_listing_no_later_run_would_get_is_told(
    world: World, studio: Studio, error: Exception
) -> None:
    outputs_raising(studio, error)
    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09"))
    assert (entry["outcome"], studio.deleted) == ("unread", [])


def test_a_quiz_that_failed_after_all_is_made_again_for_a_distilled_source(
    world: World, studio: Studio
) -> None:
    studio.answered(status="failed")

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09"))

    assert (entry["outcome"], held(world)["quiz_id"], studio.deleted) == ("made", "new-quiz", [])


def test_notebooklm_that_does_not_open_stops_the_phase(world: World, studio: Studio) -> None:
    def refuse(call: str) -> None:
        raise NotebookLMUnavailableError(f"no {call}")

    studio._try = refuse
    report, unread = phase(world, studio)
    assert unread
    assert "no open" in report["stopped"]
    assert report["quizzes"] == []


def test_an_error_nobody_foresaw_costs_its_source_alone(world: World, studio: Studio) -> None:
    other = world.vault / "Sources" / "aaaaaaaaaaaa.md"
    other.write_text(source(notebooklm_id="nb-2", quiz_id="quiz-1"), encoding="utf-8")
    studio.answered()

    def refuse(notebook_id: str) -> str:
        raise RuntimeError("a surprise")

    studio.make_quiz = refuse
    report, _ = phase(world, studio)
    assert [(e["slug"], e["outcome"]) for e in report["quizzes"]] == [
        (SLUG, "broke"),
        ("aaaaaaaaaaaa", "due"),
    ]


def ticked(world: World, line: str) -> None:
    (world.vault / "Reviews" / "2026-06-05.md").write_text(f"## Run\n\n{line}\n", encoding="utf-8")


def test_a_quiz_ticked_as_dropped_in_any_review_is_offered_no_more_and_holds_no_notebook(
    world: World, studio: Studio
) -> None:
    ticked(world, "  - [x] drop this quiz and its remaining rounds `quiz-1`")
    # Whatever its answers say, or whether they can be read at all.
    studio.held = []

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_date="2026-06-09"))

    assert (entry["outcome"], studio.deleted) == ("dropped", ["nb"])


@pytest.mark.parametrize(
    "line",
    [
        "  - [ ] drop this quiz and its remaining rounds `quiz-1`",
        "  - [x] drop this quiz and its remaining rounds `quiz-0`",
        "- [x] round 1 of a page: drop this quiz and its remaining rounds `quiz-1`",
    ],
)
def test_no_other_line_drops_a_quiz(world: World, studio: Studio, line: str) -> None:
    ticked(world, line)
    studio.answered()
    assert only(phase(world, studio, quiz_id="quiz-1"))["outcome"] == "due"


def test_a_review_that_cannot_be_read_is_told_and_drops_nothing(
    world: World, studio: Studio
) -> None:
    (world.vault / "Reviews" / "2026-06-05.md").write_bytes(b"\xff")
    studio.answered()

    report, _ = phase(world, studio, quiz_id="quiz-1")

    assert [e["outcome"] for e in report["quizzes"]] == ["due"]
    assert [a["path"] for a in report["anomalies"]] == ["Reviews/2026-06-05.md"]


def test_a_vault_whose_lock_cannot_be_taken_is_no_matter_for_the_next_run(
    world: World, studio: Studio, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    taken = tmp_path / "a-file"
    taken.write_text("", encoding="utf-8")
    monkeypatch.setenv("KBOAT_LOCK_DIR", str(taken))
    entry = only(phase(world, studio))
    assert entry["outcome"] == "broke"
    assert "cannot take the vault lock" in entry["reason"]


def test_a_question_the_reader_hid_is_not_waited_for(world: World, studio: Studio) -> None:
    kept = record(
        attemptHistory=[finished("2026-06-10", "correct", "incorrect")], hiddenQuestionIndices=[1]
    )
    studio.held = [Output("quiz-1", "completed", kept)]
    entry = only(phase(world, studio, quiz_id="quiz-1"))
    assert entry["round"] == 2
