"""Behavior tests for the whole phase (`kboat.studio.phase`)."""

import contextlib
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pytest
from notebooklm import exceptions

from kboat.frontmatter import parse_frontmatter
from kboat.lock import vault_lock
from kboat.model_call import RunOutput
from kboat.nblm import Held, NotebookLM, NotebookLMUnavailableError, Output
from kboat.routine.order import SECONDS
from kboat.routine.verdict import Finding, judge
from kboat.schema import review_link
from kboat.studio import check
from kboat.studio.phase import run_phase
from kboat.studio.quiz import DROP
from kboat.studio.review import section

from ..distill.world import SLUG, TODAY, URL, Account, World, source
from ..fake_runner import FakeRunner
from ..routine.world import ended
from .test_record import finished, record

QUESTIONS = (
    {"type": "multiple_choice", "question": "How large is a page?"},
    {"type": "short_answer", "question": "What does the translation cache hold, and why?"},
)


class Studio(Account):
    """The account, with a Studio in its notebook."""

    def __init__(self) -> None:
        super().__init__()
        self.held: list[Output] = []
        self.asked: list[str] = []
        self.opened = 0
        # How the quiz just asked for stands at each look, the last from then on.
        self.making = ["completed"]
        self.quiz: tuple[dict[str, Any], ...] = QUESTIONS
        self.clock = Clock()
        # How long it takes to answer a request for a quiz.
        self.asking = 0.0

    def set_persona(self, notebook_id: str) -> None:
        self._try("persona")
        self.asked.append("persona")

    def make_quiz(self, notebook_id: str) -> str:
        if "quiz" in self.failing:
            # As over the account's limit.
            raise exceptions.RateLimitError("quiz refused")
        self.clock.sleep(self.asking)
        self.asked.append("quiz")
        self.held.append(Output("new-quiz", "pending"))
        return "new-quiz"

    def make_infographic(self, notebook_id: str) -> None:
        if notebook_id not in self.holding:
            raise exceptions.NotebookLMError("Not found")
        if "infographic cookies" in self.failing:
            raise ValueError("Missing required cookies for downloads")
        self._try("infographic")
        self.asked.append("infographic")

    def outputs(self, notebook_id: str) -> tuple[Output, ...]:
        self._try("outputs")
        if self.held and self.held[-1].id == "new-quiz":
            status = self.making.pop(0) if len(self.making) > 1 else self.making[0]
            self.held[-1] = Output("new-quiz", status)
        return tuple(self.held)

    def questions(self, notebook_id: str, quiz_id: str) -> tuple[dict[str, Any], ...]:
        self._try("questions")
        return self.quiz

    def answered(self, *attempts: dict[str, Any], status: str = "completed") -> None:
        kept = record(attemptHistory=list(attempts)) if attempts else None
        self.held = [Output("quiz-1", status, kept)]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def studio() -> Studio:
    return Studio()


class Clock:
    """Time that passes only while the phase sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def faults(*found: tuple[int, str]) -> dict[str, Any]:
    return {"faults": [{"question": n, "what": what} for n, what in found]}


def phase(
    world: World, studio: Studio, runner: FakeRunner | None = None, /, **fields: str
) -> tuple[dict[str, Any], bool]:
    if fields:
        world.note.write_text(source(**fields), encoding="utf-8")

    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        studio.opened += 1
        studio._try("open")
        yield studio

    clock = studio.clock
    return run_phase(
        vault=world.vault,
        today=TODAY,
        open_nblm=opened,
        runner=runner or FakeRunner(*[faults()] * 5),
        clock=clock,
        sleep=clock.sleep,
    )


def only(done: tuple[dict[str, Any], bool]) -> dict[str, Any]:
    report, unread = done
    assert (report["stopped"], unread) == (None, False)
    [entry] = report["quizzes"]
    return entry


def held(world: World) -> dict[str, Any]:
    return parse_frontmatter(world.note.read_text(encoding="utf-8"))


def test_a_source_marked_distill_gets_a_quiz_and_an_infographic_the_same_day(
    world: World, studio: Studio
) -> None:
    entry = only(phase(world, studio, filed_date=""))

    assert (entry["slug"], entry["outcome"], entry["round"]) == (SLUG, "made", 1)
    assert studio.asked == ["persona", "quiz", "infographic"]
    assert held(world)["quiz_id"] == entry["quiz_id"] == "new-quiz"
    assert entry["warnings"] == []


@pytest.mark.parametrize(
    "fields",
    [
        {"distill": "false"},
        {"dismiss": "true"},
        {"blocked": "true"},
        {"notebooklm_id": ""},
        {"distilled_in": f'"{review_link(TODAY)}"'},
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
    assert entry["notebook"] == {"state": "lost", "reason": entry["reason"]}
    assert "quiz_id" not in held(world)


def test_a_lost_original_the_quiz_is_kept_from_by_is_notified(world: World, studio: Studio) -> None:
    studio.holding["nb"] = []

    [found] = notified_by_the_daily_run(phase(world, studio))

    assert found.command == f"kboat-notebooks restore {SLUG}"


def test_a_look_that_failed_is_no_loss(world: World, studio: Studio) -> None:
    studio.failing.add("sources")

    done = phase(world, studio)

    assert only(done)["notebook"] is None
    assert notified_by_the_daily_run(done) == []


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


@pytest.mark.parametrize("distilled_in", ["", '"[[Reviews/2026-06-09]]"'])
def test_a_quiz_that_failed_and_is_refused_again_is_asked_for_on_a_later_run(
    world: World, studio: Studio, distilled_in: str
) -> None:
    studio.answered(status="failed")
    studio.failing.add("quiz")

    first = only(phase(world, studio, quiz_id="quiz-1", distilled_in=distilled_in))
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

    entry = only(phase(world, studio, distilled_in='"[[Reviews/2026-06-09]]"', **fields))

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
    world.note.write_text(
        source(quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'), encoding="utf-8"
    )
    with vault_lock(world.vault):
        entry = only(phase(world, studio))
    assert (entry["outcome"], studio.deleted) == ("retry", [])
    assert only(phase(world, studio))["outcome"] == "finished"


THREE_ROUNDS = [finished(day, "correct") for day in ("2026-04-01", "2026-04-10", "2026-05-10")]


def test_the_notebook_goes_once_the_source_is_distilled_and_the_rounds_are_complete(
    world: World, studio: Studio
) -> None:
    studio.answered(*THREE_ROUNDS)

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'))

    assert entry["outcome"] == "finished"
    assert entry["notebook"] == {"state": "discarded", "reason": None}
    assert studio.deleted == ["nb"]
    assert not held(world).get("quiz_id")
    assert not held(world).get("quiz_completed_dates")
    assert not held(world).get("notebooklm_id")


@pytest.mark.parametrize("fields", [{"distilled_in": ""}, {"keep": "true"}])
def test_the_notebook_stays_where_it_is_still_to_be_read_or_to_be_kept(
    world: World, studio: Studio, fields: dict[str, str]
) -> None:
    studio.answered(*THREE_ROUNDS)
    held_so_far = {"quiz_id": "quiz-1", "distilled_in": '"[[Reviews/2026-06-09]]"'} | fields

    entry = only(phase(world, studio, **held_so_far))

    assert (entry["outcome"], studio.deleted) == ("finished", [])


@pytest.mark.parametrize("dropped_in_a_review", [False, True], ids=["finished", "dropped"])
def test_a_distilled_in_cleared_while_the_phase_runs_keeps_the_notebook(
    world: World, studio: Studio, dropped_in_a_review: bool
) -> None:
    studio.answered(*THREE_ROUNDS)
    if dropped_in_a_review:
        ticked(world, "  - [x] drop this quiz and its remaining rounds `quiz-1`")

    # NotebookLM is opened once the notes are listed, and before any notebook is discarded.
    def clear_distilled_in(call: str) -> None:
        if call == "open":
            text = world.note.read_text(encoding="utf-8")
            cleared = text.replace('distilled_in: "[[Reviews/2026-06-09]]"', "distilled_in:")
            world.note.write_text(cleared, encoding="utf-8")

    studio._try = clear_distilled_in

    phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"')

    assert (studio.deleted, held(world).get("notebooklm_id")) == ([], "nb")


def test_a_note_that_says_keep_and_then_not_keeps_its_notebook(
    world: World, studio: Studio
) -> None:
    # With every round on the note, no other write comes before the discard to be refused.
    complete = dates("2026-04-01", "2026-04-10", "2026-05-10")
    fields = {"quiz_id": "quiz-1", "quiz_completed_dates": complete}
    text = source(distilled_in='"[[Reviews/2026-06-09]]"', keep="true", **fields)
    world.note.write_text(text.replace("keep: true", "keep: true\nkeep: false"), encoding="utf-8")

    phase(world, studio)

    assert studio.deleted == []


def test_a_kept_source_whose_quiz_is_complete_lets_its_notebook_go_once_keep_is_taken_off(
    world: World, studio: Studio
) -> None:
    studio.answered(*THREE_ROUNDS)

    entry = only(
        phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"', keep="true")
    )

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

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'))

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
    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'))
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
    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'))
    assert (entry["outcome"], studio.deleted) == ("unread", [])


def test_a_quiz_that_failed_after_all_is_made_again_for_a_distilled_source(
    world: World, studio: Studio
) -> None:
    studio.answered(status="failed")

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'))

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

    entry = only(phase(world, studio, quiz_id="quiz-1", distilled_in='"[[Reviews/2026-06-09]]"'))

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


def test_a_quiz_just_made_is_checked_against_what_the_notebook_holds(
    world: World, studio: Studio
) -> None:
    studio.making = ["pending", "in_progress", "completed"]
    runner = FakeRunner(faults((2, "It holds mappings, not pages.")))

    entry = only(phase(world, studio, runner))

    assert entry["outcome"] == "made"
    assert entry["check"] == {
        "state": "faulty",
        "reason": None,
        "faults": [
            {
                "question": 2,
                "asks": "What does the translation cache hold, and why?",
                "what": "It holds mappings, not pages.",
            }
        ],
    }
    [call] = runner.calls
    prompt = call["prompt"]
    assert f"<article>\n{studio.texts['page']}\n</article>" in prompt
    assert f"<dialogue>\n{studio.texts['chat']}\n</dialogue>" in prompt
    assert '"question": 1, "type": "multiple_choice", "asks": "How large is a page?"' in prompt
    assert [c["purpose"] for c in entry["calls"]] == ["check_quiz"]


def test_a_quiz_with_no_error_is_said_to_have_none(world: World, studio: Studio) -> None:
    entry = only(phase(world, studio))

    assert (entry["check"]["state"], entry["check"]["faults"]) == ("sound", [])


def test_a_quiz_checked_before_is_not_checked_again(world: World, studio: Studio) -> None:
    studio.answered()
    runner = FakeRunner()

    entry = only(phase(world, studio, runner, quiz_id="quiz-1", quiz_checked_date="2026-06-05"))

    assert (entry["outcome"], entry["check"], runner.calls) == ("due", None, [])


def test_a_quiz_due_that_the_note_gives_no_check_of_is_checked_and_left_to_the_review_to_note(
    world: World, studio: Studio
) -> None:
    studio.answered()

    entry = only(phase(world, studio, quiz_id="quiz-1"))

    assert entry["check"]["state"] == "sound"
    assert "quiz_checked_date" not in held(world)


class FaultsEveryQuestionShown(FakeRunner):
    """A model that finds each question it is shown at fault, by the number it is shown under."""

    def run(self, **kw: Any) -> RunOutput:
        quiz = kw["prompt"].split("<quiz>\n")[-1].split("\n</quiz>")[0]
        shown = [json.loads(line)["question"] for line in quiz.splitlines()]
        self.answers.append(faults(*((n, "It is wrong.") for n in shown)))
        return super().run(**kw)


def test_no_fault_is_told_on_a_question_the_reader_hid(world: World, studio: Studio) -> None:
    after = {"type": "short_answer", "question": "When is the cache flushed?"}
    studio.quiz = (*QUESTIONS, after)
    kept = record(attemptHistory=[], hiddenQuestionIndices=[1])
    studio.held = [Output("quiz-1", "completed", kept)]

    entry = only(phase(world, studio, FaultsEveryQuestionShown(), quiz_id="quiz-1"))

    # The app numbers what is left anew, without the hidden one.
    told = [(f["question"], f["asks"]) for f in entry["check"]["faults"]]
    assert told == [(1, QUESTIONS[0]["question"]), (2, after["question"])]


def test_a_quiz_made_anew_is_checked_anew(world: World, studio: Studio) -> None:
    studio.answered(status="failed")
    runner = FakeRunner(faults())

    entry = only(phase(world, studio, runner, quiz_id="quiz-1", quiz_checked_date="2026-06-05"))

    assert (entry["outcome"], entry["check"]["state"]) == ("made", "sound")
    assert not held(world).get("quiz_checked_date")


def test_the_day_of_the_check_goes_with_the_notebook(world: World, studio: Studio) -> None:
    fields = {"quiz_id": "quiz-1", "distilled_in": '"[[Reviews/2026-06-09]]"'}
    studio.answered(*THREE_ROUNDS)

    phase(world, studio, quiz_checked_date="2026-06-05", **fields)

    assert (studio.deleted, held(world).get("quiz_checked_date")) == (["nb"], None)


@pytest.mark.parametrize(
    ("page", "state"),
    [
        pytest.param([], "lost", id="gone"),
        pytest.param(
            [Held("page", "web_page", URL, "How paging works", failed=True)],
            "ambiguous",
            id="failed to process",
        ),
    ],
)
def test_a_quiz_made_before_is_not_checked_without_its_original(
    world: World, studio: Studio, page: list[Held], state: str
) -> None:
    dialogues = [h for h in studio.holding["nb"] if h.kind == "gemini_chat"]
    studio.holding["nb"] = [*page, *dialogues]
    studio.answered()
    runner = FakeRunner(faults())

    done = phase(world, studio, runner, quiz_id="quiz-1")

    entry = only(done)
    assert runner.calls == []
    assert entry["outcome"] == "due"
    assert entry["check"]["state"] == "not_checked"
    assert entry["check"]["reason"]
    assert entry["notebook"]["state"] == state
    assert len(notified_by_the_daily_run(done)) == 1


def test_a_quiz_the_reader_is_not_offered_is_not_checked(world: World, studio: Studio) -> None:
    studio.answered(finished("2026-06-11", "correct"))
    runner = FakeRunner()

    entry = only(phase(world, studio, runner, quiz_id="quiz-1"))

    assert (entry["outcome"], entry["check"], runner.calls) == ("waiting", None, [])


def test_a_quiz_not_ready_in_time_is_offered_unchecked(world: World, studio: Studio) -> None:
    studio.making = ["in_progress"]
    runner = FakeRunner()

    entry = only(phase(world, studio, runner))

    assert (entry["outcome"], entry["check"]["state"]) == ("made", "not_checked")
    assert "not ready" in entry["check"]["reason"]
    assert (runner.calls, held(world)["quiz_id"]) == ([], "new-quiz")


def test_a_quiz_that_failed_while_the_run_waited_for_it_is_not_said_to_be_made(
    world: World, studio: Studio
) -> None:
    studio.making = ["failed"]
    runner = FakeRunner()

    entry = only(phase(world, studio, runner))

    assert entry["outcome"] == "retry"
    assert entry["reason"]
    assert entry["quiz_id"] == held(world)["quiz_id"] == "new-quiz"
    assert runner.calls == []


def asked_of_the_reader(done: tuple[dict[str, Any], bool]) -> tuple[list[Finding], list[str]]:
    """What the daily run leaves for a person, and what its review offers, of the quizzes."""
    report, _ = done
    found = judge(ended("studio", **report))
    return [f for f in found if f.needs_a_person], section(report["quizzes"])


def test_a_first_quiz_that_failed_while_the_run_waited_asks_nothing_of_the_reader(
    world: World, studio: Studio
) -> None:
    studio.making = ["failed"]

    done = phase(world, studio)

    assert asked_of_the_reader(done) == ([], [])
    assert held(world)["quiz_id"] == "new-quiz"
    # The quiz still stands as failed, by which the next run has one made again.
    phase(world, studio)
    assert studio.asked.count("quiz") == 2


def test_a_replacement_quiz_that_failed_while_the_run_waited_is_left_to_the_reader(
    world: World, studio: Studio
) -> None:
    studio.answered(status="failed")
    studio.making = ["failed"]

    done = phase(world, studio, quiz_id="quiz-1")

    needing, review = asked_of_the_reader(done)
    assert needing
    assert f"- [ ] {DROP} `new-quiz`" in review
    assert held(world)["quiz_id"] == "new-quiz"


def test_a_replacement_quiz_that_failed_while_the_run_waited_is_not_said_to_be_the_only_one(
    world: World, studio: Studio
) -> None:
    studio.answered(status="failed")
    studio.making = ["failed"]

    done = phase(world, studio, quiz_id="quiz-1")

    assert studio.asked.count("quiz") == 1
    _, review = asked_of_the_reader(done)
    said = " ".join(line for line in review if line.startswith("- ") and DROP not in line)
    assert "failed" in said
    assert "no other was made" not in said


@pytest.mark.parametrize("failing", ["questions", "fulltext page", "fulltext chat"])
def test_a_check_that_could_not_be_made_leaves_the_quiz_offered(
    world: World, studio: Studio, failing: str
) -> None:
    studio.failing.add(failing)
    runner = FakeRunner()

    entry = only(phase(world, studio, runner))

    assert (entry["outcome"], entry["check"]["state"]) == ("made", "not_checked")
    assert "refused" in entry["check"]["reason"]
    assert runner.calls == []


@pytest.mark.parametrize("failing", ["outputs", "questions", "fulltext page", "fulltext chat"])
def test_a_check_that_could_not_renew_the_login_is_told_as_a_passing_failure(
    world: World, studio: Studio, failing: str
) -> None:
    def refuse(call: str) -> None:
        # The library lets httpx's own error through where it could not renew the login.
        if call == failing:
            raise httpx.ConnectError("connection refused")

    studio._try = refuse
    runner = FakeRunner()

    entry = only(phase(world, studio, runner))

    assert (entry["outcome"], entry["check"]["state"]) == ("made", "not_checked")
    assert (entry["check"]["reason"], entry["warnings"]) == ("connection refused", [])
    assert runner.calls == []


@pytest.mark.parametrize("source_id", ["page", "chat"])
def test_a_text_that_came_back_empty_is_not_checked_against(
    world: World, studio: Studio, source_id: str
) -> None:
    studio.texts[source_id] = " \n"

    entry = only(phase(world, studio))

    assert entry["check"]["state"] == "not_checked"


@pytest.mark.parametrize("unreadable", ["no text", "text refused"])
def test_a_source_notebooklm_could_not_process_is_left_out_of_the_check(
    world: World, studio: Studio, unreadable: str
) -> None:
    url = "https://example.com/other"
    studio.holding["nb"].append(Held("broken", "web_page", url, "Another page", failed=True))
    if unreadable == "no text":
        studio.texts["broken"] = " \n"
    else:
        studio.failing.add("fulltext broken")
    asked: list[str] = []
    fulltext = studio.fulltext

    def recording(notebook_id: str, source_id: str) -> str:
        asked.append(source_id)
        return fulltext(notebook_id, source_id)

    studio.fulltext = recording
    runner = FakeRunner(faults())

    entry = only(phase(world, studio, runner))

    assert (entry["check"]["state"], entry["check"]["reason"]) == ("sound", None)
    assert asked == ["page", "chat"]
    [call] = runner.calls
    prompt = call["prompt"]
    assert f"<article>\n{studio.texts['page']}\n</article>" in prompt
    assert f"<dialogue>\n{studio.texts['chat']}\n</dialogue>" in prompt
    assert (prompt.count("<article>"), prompt.count("<dialogue>")) == (1, 1)


def test_a_model_that_gave_no_answer_leaves_the_quiz_unchecked(
    world: World, studio: Studio
) -> None:
    entry = only(phase(world, studio, FakeRunner("overloaded")))

    assert (entry["check"]["state"], entry["check"]["reason"]) == ("not_checked", "overloaded")
    assert [(c["purpose"], c["error"]) for c in entry["calls"]] == [("check_quiz", "overloaded")]


@pytest.mark.parametrize("fault", [(0, "x"), (3, "x"), (1, " ")])
def test_a_fault_that_tells_of_no_question_is_left_out_and_on_record(
    world: World, studio: Studio, fault: tuple[int, str]
) -> None:
    entry = only(phase(world, studio, FakeRunner(faults(fault, (1, "Four, not two.")))))

    assert [f["what"] for f in entry["check"]["faults"]] == ["Four, not two."]
    assert entry["calls"][0]["refused"]


def test_a_check_whose_every_fault_tells_of_no_question_found_nothing_out(
    world: World, studio: Studio
) -> None:
    entry = only(phase(world, studio, FakeRunner(faults((7, "x")))))

    assert entry["check"]["state"] == "not_checked"


def test_the_reason_a_check_found_nothing_out_gives_none_of_the_models_words(
    world: World, studio: Studio
) -> None:
    # The review prints the reason before the quiz is taken, and a fault tells an answer.
    what = "It holds mappings, not pages."

    entry = only(phase(world, studio, FakeRunner(faults((7, what)))))

    assert entry["check"]["reason"]
    assert what not in entry["check"]["reason"]
    [call] = entry["calls"]
    assert any(what in problem for problem in call["refused"])


def test_an_error_nobody_foresaw_in_a_check_costs_the_quiz_nothing(
    world: World, studio: Studio
) -> None:
    studio.quiz = ({"type": "new"},)
    studio.quiz[0]["question"] = {"odd"}

    entry = only(phase(world, studio))

    assert (entry["outcome"], entry["check"]["state"]) == ("made", "not_checked")
    assert any("check" in w for w in entry["warnings"])


@pytest.mark.parametrize(("early", "state", "made"), [(0, "not_checked", 0), (1, "sound", 1)])
def test_no_check_is_begun_late_in_the_phase(
    world: World, studio: Studio, early: int, state: str, made: int
) -> None:
    studio.asking = check.START_WITHIN_SECONDS - early
    runner = FakeRunner(faults())

    entry = only(phase(world, studio, runner))

    assert (entry["check"]["state"], len(runner.calls)) == (state, made)


def test_the_last_check_begun_ends_within_the_phases_limit() -> None:
    last = check.START_WITHIN_SECONDS + check.READY_WITHIN_SECONDS + check.CALL_SECONDS
    assert last <= SECONDS["studio"] * 0.95


@pytest.mark.parametrize("failing", ["infographic", "infographic cookies"])
def test_an_infographic_that_is_refused_costs_the_quiz_nothing(
    world: World, studio: Studio, failing: str
) -> None:
    studio.failing.add(failing)
    entry = only(phase(world, studio))
    assert (entry["outcome"], entry["quiz_id"]) == ("made", "new-quiz")
    [warning] = entry["warnings"]
    assert "infographic" in warning


def test_a_quiz_made_for_one_that_failed_brings_no_second_infographic(
    world: World, studio: Studio
) -> None:
    studio.held = [Output("quiz-1", "failed")]
    entry = only(phase(world, studio, quiz_id="quiz-1"))
    assert (entry["outcome"], studio.asked) == ("made", ["persona", "quiz"])


def test_no_infographic_is_asked_for_where_the_quiz_is_refused(
    world: World, studio: Studio
) -> None:
    studio.failing.add("quiz")
    phase(world, studio)
    assert studio.asked == ["persona"]
