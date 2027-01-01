"""What a scheduled run tells a human: one notification, or none.

``run-scheduled`` prints at most one line, for the scheduler to show as it is.
That line is fixed text, to which an anomaly at a site adds the site's id, the flag
its report entry raised and a count: the id is the one it is registered under in
``sites.toml``, so nothing a feed or a site supplied reaches a notification.

What lasts is notified once, by the run that first meets it, since the runs come far
more often than a person acts on one. What has been told and has not been seen to
clear is kept (``told_store``), and ``remind`` tells it again in one line.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

SETUP_BROKEN = "setup broken — fix env or vault path"
ARTICLES_FAILED = "run-articles failed — entries left unwritten"
FORUM_FAILED = "run-forum failed — candidates left unwritten"
ANOMALY = "anomaly — check the run reports"

# What a person is told of, each by its subject: one of the three below, or a site or a
# note behind its prefix. The value is the flag a site raised when it was told of, and
# empty for the others.
type Told = dict[str, str]

SETUP = "setup"
ARTICLES = "run-articles"
FORUM = "run-forum"
_SITE = "site "
_NOTE = "note "


@dataclass(frozen=True)
class PassResult:
    """How one pass ended: its exit status, and its report where it printed one."""

    exit_code: int
    report: dict[str, Any] | None


def after_broken_setup(told: Told) -> tuple[str | None, Told]:
    """``after_passes`` for a run whose setup let neither pass start."""
    return (None if SETUP in told else SETUP_BROKEN), {**told, SETUP: ""}


def after_passes(told: Told, articles: PassResult, forum: PassResult) -> tuple[str | None, Told]:
    """The one notification the passes' outcomes call for, if any, and what is now told.

    Where several are new, the one a human can act on most directly wins, and what its
    line leaves out stays untold, for the next run to tell.
    """
    found = _found(articles, forum)
    lasting = {s: k for s, k in told.items() if s in found or not _cleared(s, articles, forum)}
    new = {s: k for s, k in found.items() if s not in told}
    line, named = _line(new)
    return line, lasting | {s: new[s] for s in named}


def reminder(told: Told) -> str | None:
    """One line naming what was told and has not cleared, or ``None`` where nothing is."""
    if not told:
        return None
    first = _label(*next(iter(told.items())))
    return f"still unresolved: {first}{_more(told)} — run `feed-filter remind` for the list"


def _found(articles: PassResult, forum: PassResult) -> Told:
    """Everything these passes ended with that a person has to act on."""
    reports = [p.report for p in (articles, forum) if p.report is not None]
    found = {s: "" for s, p in ((ARTICLES, articles), (FORUM, forum)) if p.exit_code != 0}
    for site in (s for r in reports for s in r["sites"]):
        if (kind := _kind(site)) is not None:
            found[_SITE + site["site_id"]] = kind
    # An entry that comes back every run until a person fixes its note.
    for entry in (e for r in reports for e in r["entries"]):
        if entry["outcome"] == "repeated_key":
            found[_NOTE + entry["write"]["path"]] = ""
    return found


def _kind(site: dict[str, Any]) -> str | None:
    """The flag that makes a site one no later run will clear by itself, or ``None``.

    An ``unexpected_error`` site failed in a way the gather could not classify, which
    a forum's Rule-B gather can do every run without its site ever turning
    ``persistent``; a ``persistent`` one has failed run after run; a ``zero_links``
    one answered and listed nothing on two reads a few seconds apart, which only a
    person can tell from a pattern that broke. Where several hold, the first is named.
    """
    return next((k for k in ("unexpected_error", "persistent", "zero_links") if site[k]), None)


def _cleared(subject: str, articles: PassResult, forum: PassResult) -> bool:
    """Whether these passes, which did not find ``subject``, show that it is over.

    A run that could not look at it says nothing of it, and taking that for the end
    would have the next run tell it again as new.
    """
    if subject == SETUP:
        return True
    if subject in (ARTICLES, FORUM):
        # A pass with nothing to judge exits 0 under a login no judgment would get past.
        report = (articles if subject == ARTICLES else forum).report
        return report is not None and bool(report["entries"])
    if subject.startswith(_SITE):
        reports = [p.report for p in (articles, forum)]
        for site in (s for r in reports if r is not None for s in r["sites"]):
            if site["site_id"] == subject.removeprefix(_SITE):
                return site["consecutive_failures"] == 0
        # Gathered by neither pass: disabled or removed, where both say what they gathered.
        return None not in reports
    return articles.exit_code == forum.exit_code == 0


def _line(new: Told) -> tuple[str | None, Iterable[str]]:
    """The line for what is new, and which of it that line tells."""
    for subject, line in ((ARTICLES, ARTICLES_FAILED), (FORUM, FORUM_FAILED)):
        if subject in new:
            return line, [subject]
    sites = {s: k for s, k in new.items() if s.startswith(_SITE)}
    if sites:
        first = _label(*next(iter(sites.items())))
        return f"anomaly at {first}{_more(sites)} — check the run reports", sites
    return (ANOMALY if new else None), new


def _label(subject: str, kind: str) -> str:
    """What a line calls it: a note is not named, its path being no help in one."""
    if subject.startswith(_SITE):
        return f"{subject.removeprefix(_SITE)} ({kind})"
    if subject.startswith(_NOTE):
        return "a note naming a key twice"
    return "setup broken" if subject == SETUP else f"{subject} failed"


def _more(told: Told) -> str:
    return f" and {len(told) - 1} more" if len(told) > 1 else ""
