"""Whether a source's quiz is one its reader can answer."""

import re
from collections.abc import Set as AbstractSet
from pathlib import Path

from kboat.distill.review import ticked
from kboat.lifecycle.core import Source
from kboat.nblm import NotebookLM, NotebookLMError

# How the run's report words the box that drops a quiz, before the quiz's id, and how the
# phase finds in the reviews the ones the reader ticked, those already written included.
DROP = "drop this quiz and its remaining rounds"
_DROPPED = re.compile(rf"\s*[-*+] \[\S\] {DROP} `([^`]+)`")


def dropped(vault: Path) -> tuple[AbstractSet[str], list[dict[str, str]]]:
    """The ids of the quizzes the reader dropped in any review, and what of the reviews could
    not be read, as `ticked` gives it."""
    return ticked(vault, _DROPPED)


def answerable(vault: Path, nblm: NotebookLM, source: Source) -> bool:
    """Whether the source has a quiz to be reviewed by. One that cannot be looked into is not
    counted on."""
    if source.quiz_id is None or source.quiz_id in dropped(vault)[0]:
        return False
    try:
        held = nblm.outputs(source.notebooklm_id or "")
    except NotebookLMError:
        return False
    return any(o.id == source.quiz_id and o.status != "failed" for o in held)
