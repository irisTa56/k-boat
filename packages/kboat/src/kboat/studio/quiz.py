"""The quizzes the reader dropped."""

import re
from collections.abc import Set as AbstractSet
from pathlib import Path

from kboat.distill.review import ticked

# How the run's report words the box that drops a quiz, before the quiz's id, and how the
# phase finds in the reviews the ones the reader ticked, those already written included.
DROP = "drop this quiz and its remaining rounds"
_DROPPED = re.compile(rf"\s*[-*+] \[\S\] {DROP} `([^`]+)`")


def dropped(vault: Path) -> tuple[AbstractSet[str], list[dict[str, str]]]:
    """The ids of the quizzes the reader dropped in any review, and what of the reviews could
    not be read, as `ticked` gives it."""
    return ticked(vault, _DROPPED)
