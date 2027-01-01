"""What a scheduled run tells a human: one notification, or none.

``run-scheduled`` prints at most one line, for the scheduler to show as it is.
That line is fixed text, to which an anomaly at a site adds the site's id, the flag
its report entry raised and a count: the id is the one it is registered under in
``sites.toml``, so nothing a feed or a site supplied reaches a notification. An
anomaly is notified every run until it is cleared, and the id is what tells a new
one from one already known.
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
    reports = [p.report for p in (articles, forum) if p.report is not None]
    sites = [
        (s["site_id"], kind) for r in reports for s in r["sites"] if (kind := _kind(s)) is not None
    ]
    if sites:
        site_id, kind = sites[0]
        more = f" and {len(sites) - 1} more" if len(sites) > 1 else ""
        return f"anomaly at {site_id} ({kind}){more} — check the run reports"
    # An entry that comes back every run until a person fixes its note.
    if any(e["outcome"] == "repeated_key" for r in reports for e in r["entries"]):
        return ANOMALY
    return None


def _kind(site: dict[str, Any]) -> str | None:
    """The flag that makes a site one no later run will clear by itself, or ``None``.

    An ``unexpected_error`` site failed in a way the gather could not classify, which
    a forum's Rule-B gather can do every run without its site ever turning
    ``persistent``; a ``persistent`` one has failed run after run; a ``zero_links``
    one answered and listed nothing on two reads a few seconds apart, which only a
    person can tell from a pattern that broke. Where several hold, the first is named.
    """
    return next((k for k in ("unexpected_error", "persistent", "zero_links") if site[k]), None)
