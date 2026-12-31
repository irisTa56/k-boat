"""A look for errors in a quiz before its reader takes it.

The model that looks did not make the quiz, and is shown the quiz with its answers and
every text the notebook holds. What it finds is told to the reader and changes nothing in
the quiz. The policy is the `kboat-notes` skill's, "Checking the quiz for errors".
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from kboat.judgement import STRING, UNTRUSTED, Calls, answer_schema, one_line
from kboat.lifecycle.core import Source
from kboat.model_call import Runner
from kboat.nblm import NotebookLM, NotebookLMError, Output
from kboat.notebooks.original import Identity, Look, is_original, seen
from kboat.notebooks.restore import broke

from .record import UnreadRecordError, read

CHECKING_MODEL = "sonnet"
CHECKING_EFFORT = "high"
# How long the call may take. One took well under a minute.
CALL_SECONDS = 300
# How long a quiz may take to be ready, which was under a minute where it was timed, and how
# long to wait between two looks.
READY_WITHIN_SECONDS = 300
_LOOK_SECONDS = 10
# How far into the phase a check may still begin, so that the last ends inside its limit.
START_WITHIN_SECONDS = 1080

_CHECK = (
    """You check a quiz before its reader takes it to fix an article in memory. Another model made \
it from the article and from the dialogues the reader had about it, and it is graded by the answers \
it gives. You did not make it.

Read each question as its reader will, taking its text, its options, its rationales and its hint \
together for what they mean. It is at fault only where, read so, one of these follows:

- a reader who understands the article gives another answer than the one it accepts;
- a reader who believes it is wrong afterwards about what it is there to teach.

The fault may lie in an answer taken for right or for wrong, in a right one left out, or in what the \
question's text, a rationale or a hint says. Take each sentence for the point it makes in the \
question: where that point is true, an exception to its wording, an example that does not quite fit, \
or something more that could be read into it is no fault.

Hold it to the article first, and then to what is known beside it: an article or a dialogue can be \
wrong itself, and a question that repeats that is at fault too. Say which of the two shows the fault.
Wording, difficulty, and an answer that is right though the article does not give it are no faults.

Work through every question. Give in `faults` each that is at fault, by its `question` number, with \
`what` in one or two sentences: what is wrong, and what is right instead. Write `what` in the \
language of the quiz. Give only what you are sure of: an empty list is a good answer.
"""
    + UNTRUSTED
)

_SCHEMA = answer_schema(
    faults={"type": "array", "items": answer_schema(question={"type": "integer"}, what=STRING)}
)


class State(StrEnum):
    """What a check of a quiz came to."""

    SOUND = "sound"
    FAULTY = "faulty"
    # Left to the next run that offers the quiz.
    NOT_CHECKED = "not_checked"


class _NotCheckedError(Exception):
    """Why the quiz was not checked."""


class _NoOriginalError(_NotCheckedError):
    """The notebook does not show the original the quiz was made from."""

    def __init__(self, look: Look) -> None:
        super().__init__(f"the notebook does not show the original: {look.reason}")
        self.look = look


class QuizFailedError(Exception):
    """NotebookLM could not make the quiz."""


@dataclass(frozen=True)
class Checking:
    """What the checks of one run share."""

    nblm: NotebookLM
    runner: Runner
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    started: float

    def check(self, source: Source, entry: dict[str, Any]) -> None:
        """Put in `entry` what a check of its quiz came to.

        Raises `QuizFailedError` where there is no quiz to check.
        """
        calls = Calls(self.runner)
        try:
            faults = self._faults(calls, source, entry["quiz_id"])
        except QuizFailedError:
            raise
        except (NotebookLMError, httpx.HTTPError, UnreadRecordError, _NotCheckedError) as exc:
            # `httpx`'s own is a login the library could not renew.
            entry["check"] = _result(State.NOT_CHECKED, reason=str(exc))
            if isinstance(exc, _NoOriginalError):
                entry["notebook"] = exc.look.shown()
        except Exception as exc:  # noqa: BLE001
            entry["check"] = _result(State.NOT_CHECKED, reason=broke(exc))
            entry["warnings"].append(f"the check for errors broke: {broke(exc)}")
        else:
            entry["check"] = _result(State.FAULTY if faults else State.SOUND, faults=faults)
        entry["calls"] = calls.records

    def _faults(self, calls: Calls, source: Source, quiz_id: str) -> list[dict[str, Any]]:
        notebook_id = source.notebooklm_id or ""
        if self.clock() - self.started >= START_WITHIN_SECONDS:
            raise _NotCheckedError("the run had no time left for it")
        hidden = read(self._ready(notebook_id, quiz_id).record).hidden
        # As the quiz numbers them, which leaves out those its reader hid.
        whole = self.nblm.questions(notebook_id, quiz_id)
        questions = [question for i, question in enumerate(whole) if i not in hidden]
        shown = "\n".join(
            json.dumps({"question": n, **_named(q)}, ensure_ascii=False)
            for n, q in enumerate(questions, 1)
        )
        got = calls.ask(
            "check_quiz",
            system_prompt=_CHECK,
            prompt=f"{self._sources(source, notebook_id)}<quiz>\n{shown}\n</quiz>",
            schema=_SCHEMA,
        )
        if isinstance(got, str):
            raise _NotCheckedError(got)
        faults: list[dict[str, Any]] = []
        astray: list[str] = []
        for fault in got["faults"]:
            n, what = fault["question"], one_line(fault["what"])
            if not 1 <= n <= len(questions) or not what:
                astray.append(f"a fault that tells of no question: {n}: {what!r}")
                continue
            asks = one_line(questions[n - 1].get("question"))
            faults.append({"question": n, "asks": asks, "what": what})
        if astray:
            calls.refused(astray)
            if not faults:
                # The review shows why unfolded, and what a fault says gives an answer away.
                raise _NotCheckedError("the faults the model gave tell of no question")
        return faults

    def _ready(self, notebook_id: str, quiz_id: str) -> Output:
        """The quiz, once it is made."""
        until = self.clock() + READY_WITHIN_SECONDS
        while True:
            held = self.nblm.outputs(notebook_id)
            quiz = next((o for o in held if o.id == quiz_id), None)
            if quiz is not None and quiz.status == "completed":
                return quiz
            if quiz is not None and quiz.status == "failed":
                raise QuizFailedError("NotebookLM could not make it")
            if self.clock() >= until:
                raise _NotCheckedError("it was not ready in time")
            self.sleep(_LOOK_SECONDS)

    def _sources(self, source: Source, notebook_id: str) -> str:
        """Every text the quiz was made from."""
        identity = Identity(source.title or "", source.source_type, source.url)
        told = ""
        holding = self.nblm.sources(notebook_id)
        # One NotebookLM could not process has no text, and gave the quiz none.
        sources = [h for h in holding if not h.failed]
        if not any(is_original(h, identity) for h in sources):
            # What the quiz rightly takes from the article would be taken for made up.
            raise _NoOriginalError(seen(holding, identity))
        for held in sources:
            text = self.nblm.fulltext(notebook_id, held.id)
            if not text.strip():
                raise _NotCheckedError(f"{held.title!r} in the notebook came back with no text")
            tag = "article" if is_original(held, identity) else "dialogue"
            told += f"<{tag}>\n{text}\n</{tag}>\n"
        return told


def _named(question: Mapping[str, Any]) -> dict[str, Any]:
    """The question as the model is shown it, `question` being its number there."""
    return {("asks" if key == "question" else key): value for key, value in question.items()}


def _result(
    state: State,
    *,
    reason: str | None = None,
    faults: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {"state": state, "reason": reason, "faults": faults or []}
