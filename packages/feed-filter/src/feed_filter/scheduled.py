"""What a scheduled run tells a human: one fixed notification, or none.

``run-scheduled`` prints at most one line, for the scheduler to show as it is, and
that line is always one of the fixed strings below: nothing a feed or a site
supplied reaches a notification.
"""

from dataclasses import dataclass
from typing import Any

SETUP_BROKEN = "setup broken — fix env or vault path"
ARTICLES_FAILED = "run-articles failed — entries left unwritten"
FORUM_FAILED = "run-forum failed — candidates left unwritten"
ANOMALY = "anomaly — check the run reports"


@dataclass(frozen=True)
class PassResult:
    """How one pass ended: its exit status, and its report where it printed one."""

    exit_code: int
    report: dict[str, Any] | None


def notification(articles: PassResult, forum: PassResult) -> str | None:
    """The one notification the passes' outcomes call for, or ``None``.

    Where several apply, the one a human can act on most directly wins.
    """
    if articles.exit_code != 0:
        return ARTICLES_FAILED
    if forum.exit_code != 0:
        return FORUM_FAILED
    if _anomalous(articles.report) or _anomalous(forum.report):
        return ANOMALY
    return None


def _anomalous(report: dict[str, Any] | None) -> bool:
    """Whether a pass that finished left something no later run will clear by itself.

    A ``persistent`` site has failed run after run; an ``unexpected_error`` one
    failed in a way the gather could not classify, which a forum's Rule-B gather
    can do every run without its site ever turning ``persistent``; a
    ``zero_links`` one answered and listed nothing on two reads a few seconds
    apart, which only a person can tell from a pattern that broke; a
    ``repeated_key`` entry comes back every run until a person fixes its note.
    """
    if report is None:
        return False
    if any(s["persistent"] or s["unexpected_error"] or s["zero_links"] for s in report["sites"]):
        return True
    return any(e["outcome"] == "repeated_key" for e in report["entries"])
