"""The quizzes the reader dropped."""

import re
from collections.abc import Set as AbstractSet
from pathlib import Path

from kboat.distill.review import ticked

# How the run's report words the box that drops a quiz, before the quiz's id, and how the
# phase finds in the reviews the ones the reader ticked, those already written included.
DROP = "drop this quiz and its remaining rounds"


def drop_box(mark: str) -> re.Pattern[str]:
    """What finds that box, marked with what the pattern `mark` matches, its group the id."""
    return re.compile(rf"\s*[-*+] \[{mark}\] {DROP} `([^`]+)`")


def dropped(vault: Path) -> tuple[AbstractSet[str], list[dict[str, str]]]:
    """The ids of the quizzes the reader dropped in any review, and what of the reviews could
    not be read, as `ticked` gives it."""
    return ticked(vault, drop_box(r"\S"))
