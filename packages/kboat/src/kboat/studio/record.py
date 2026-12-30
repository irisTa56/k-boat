"""What the quiz's own app keeps of the reader's answers.

NotebookLM documents no format for it: this is the one its web app was seen to write. So
whatever does not read as that raises, since a quiz taken for unanswered, or for answered,
would be offered or discarded by mistake.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .rounds import Attempt

# Where each kind of value that holds others stands in the list a value is packed in, a
# protobuf `Struct` value whose place gives its type.
_STRUCT, _LIST = 4, 5


class UnreadRecordError(ValueError):
    """The record is not in the shape known."""


@dataclass(frozen=True)
class Answers:
    """The finished attempts at a quiz, oldest first, and the questions the reader hid."""

    attempts: tuple[Attempt, ...]
    hidden: frozenset[int]


def read(record: object) -> Answers:
    """The answers `record` holds, which is None where NotebookLM keeps none."""
    if record is None:
        return Answers((), frozenset())
    try:
        return _read(record)
    except (LookupError, TypeError, ValueError, AttributeError, OverflowError, OSError) as exc:
        raise UnreadRecordError(f"{type(exc).__name__}: {exc}") from exc


def _read(record: Any) -> Answers:
    if record[2] is None:
        return Answers((), frozenset())
    state = _struct(record[2][0][0])
    if "attemptHistory" not in state and state.get("latestCompletion"):
        raise ValueError("the quiz was finished, and no attempt is kept")
    kept = sorted(_held(state, "attemptHistory"), key=lambda a: a["completedAtMs"])
    attempts = tuple(
        Attempt(
            datetime.fromtimestamp(a["completedAtMs"] / 1000).astimezone().date(),
            not a.get("isSubset"),
            {int(q["questionIndex"]): str(q["decision"]) for q in a["questions"]},
        )
        for a in kept
    )
    return Answers(attempts, frozenset(int(i) for i in _held(state, "hiddenQuestionIndices")))


def _held(state: dict[str, Any], key: str) -> list[Any]:
    held = state.get(key) or []
    if not isinstance(held, list):
        raise TypeError(f"{key} is no list")
    return held


def _struct(pairs: Any) -> dict[str, Any]:
    return {key: _value(packed) for key, packed in pairs}


def _value(packed: list[Any]) -> Any:
    for place, held in enumerate(packed):
        if held is None:
            continue
        if place == _STRUCT:
            return _struct(held[0]) if held else {}
        if place == _LIST:
            return [_value(v) for v in held[0]] if held else []
        # The first place is that of null.
        return held if place else None
    return None
