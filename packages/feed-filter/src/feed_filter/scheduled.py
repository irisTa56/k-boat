"""What a scheduled run tells a human: one notification, or none.

``run-scheduled`` prints at most one line, for the scheduler to show as it is.
That line is fixed text, to which an anomaly at a site adds the site's id, the flag
its report entry raised and a count: the id is the one it is registered under in
``sites.toml``, so nothing a feed or a site supplied reaches a notification.

What lasts is notified by the run that first meets it and then once a day, since the
runs come far more often than a person acts on one. What has been told and has not been
seen to clear is kept with when it was last told (``told_store``).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

SETUP_BROKEN = "setup broken — fix env or vault path"
ARTICLES_FAILED = "run-articles failed — entries left unwritten"
FORUM_FAILED = "run-forum failed — candidates left unwritten"
ANOMALY = "anomaly — check the run reports"

# How long after it was last told a problem that lasts is told again. The run that tells
# it is the first to meet it past this, so the hour it comes at drifts later.
RETELL_SECONDS = 24 * 3600


# When a person was last told of each problem (epoch s), by its subject: one of the three
# below, a site with the flag it raised, or a note, the last two behind a prefix. One past
# its day that no run meets is forgotten, since it would be told by the next that does.
type Told = dict[str, int]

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


def after_broken_setup(told: Told, *, now: int) -> tuple[str | None, Told]:
    """``after_passes`` for a run whose setup let neither pass start."""
    if not _due(SETUP, told, now):
        return None, told
    return SETUP_BROKEN, {**told, SETUP: now}


def after_passes(
    told: Told, articles: PassResult, forum: PassResult, *, now: int
) -> tuple[str | None, Told]:
    """The one notification the passes' outcomes call for, if any, and what is now told.

    Where several are due, the one a human can act on most directly wins, and what its
    line leaves out stays due, for the next run to tell.
    """
    found = _found(articles, forum)
    lasting = {
        s: at
        for s, at in told.items()
        if s in found or not (_due(s, told, now) or _cleared(s, articles, forum))
    }
    line, named = _line([s for s in found if _due(s, told, now)])
    return line, lasting | dict.fromkeys(named, now)


def _due(subject: str, told: Told, now: int) -> bool:
    return subject not in told or now - told[subject] >= RETELL_SECONDS


def _found(articles: PassResult, forum: PassResult) -> list[str]:
    """Each subject these passes leave a person to act on."""
    reports = [p.report for p in (articles, forum) if p.report is not None]
    found = [s for s, p in ((ARTICLES, articles), (FORUM, forum)) if p.exit_code != 0]
    for site in (s for r in reports for s in r["sites"]):
        found += [f"{_SITE}{site['site_id']} {flag}" for flag in _flags(site)]
    # An entry that comes back every run until a person fixes its note.
    for entry in (e for r in reports for e in r["entries"]):
        if entry["outcome"] == "repeated_key":
            found.append(_NOTE + entry["write"]["path"])
    return found


def _flags(site: dict[str, Any]) -> list[str]:
    """The flags that make a site one no later run will clear by itself, each a problem.

    An ``unexpected_error`` site failed in a way the gather could not classify, which
    a forum's Rule-B gather can do every run without its site ever turning
    ``persistent``; a ``persistent`` one has failed run after run, and where it is
    both, that is the one failure lasting. A ``zero_links`` one answered and listed
    nothing on two reads a few seconds apart, which only a person can tell from a
    pattern that broke.
    """
    failing = [k for k in ("unexpected_error", "persistent") if site[k]][:1]
    return failing + (["zero_links"] if site["zero_links"] else [])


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
    if subject.startswith(_NOTE):
        # Its entry is missing as well where its site failed or the run's cap cut it, and
        # a repaired note's does not come back.
        return False
    site_id, _ = _site_and_flag(subject)
    reports = [p.report for p in (articles, forum)]
    for site in (s for r in reports if r is not None for s in r["sites"]):
        if site["site_id"] == site_id:
            return site["error"] is None
    # Gathered by neither pass: disabled or removed, where both say what they gathered.
    return None not in reports


def _site_and_flag(subject: str) -> tuple[str, str]:
    site_id, _, flag = subject.removeprefix(_SITE).rpartition(" ")
    return site_id, flag


def _line(due: list[str]) -> tuple[str | None, Iterable[str]]:
    """The line for what is due, and which of it that line tells."""
    for subject, line in ((ARTICLES, ARTICLES_FAILED), (FORUM, FORUM_FAILED)):
        if subject in due:
            return line, [subject]
    # One problem a site: a second one's flag would go unnamed, so it stays due.
    sites: dict[str, str] = {}
    for subject in (s for s in due if s.startswith(_SITE)):
        sites.setdefault(_site_and_flag(subject)[0], subject)
    if sites:
        site_id, flag = _site_and_flag(next(iter(sites.values())))
        more = f" and {len(sites) - 1} more" if len(sites) > 1 else ""
        return f"anomaly at {site_id} ({flag}){more} — check the run reports", sites.values()
    return (ANOMALY if due else None), due
