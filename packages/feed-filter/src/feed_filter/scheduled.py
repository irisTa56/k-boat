"""What a scheduled run tells a human: one notification, or none.

``run-scheduled`` prints at most one line, for the scheduler to show as it is.
That line is fixed text, to which an anomaly at a site adds the site's id, the flag
its report entry raised and a count: the id is the one it is registered under in
``sites.toml``, so nothing a feed or a site supplied reaches a notification.

A problem is told by the run that meets it, unless a run of the past day told the same
one, since the runs come far more often than a person acts on one. Whether it is over is
never judged: a run that does not meet it may have been unable to look, and one that
comes and goes would be told at each return. So what was told is kept for its day
(``told_store``), and a problem repaired and back within it waits for the day to end.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

SETUP_BROKEN = "setup broken — fix env or vault path"
ARTICLES_FAILED = "run-articles failed — entries left unwritten"
FORUM_FAILED = "run-forum failed — candidates left unwritten"
ANOMALY = "anomaly — check the run reports"

# How long a problem is not told again for. The run that does is the first to meet it past
# this, so the hour it comes at drifts later.
RETELL_SECONDS = 24 * 3600


# When a person was last told of each problem (epoch s), by its subject: one of the three
# below, a site with the flag it raised, or a note, the last two behind a prefix.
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
    line, named = _line([s for s in _found(articles, forum) if _due(s, told, now)])
    within_day = {s: at for s, at in told.items() if not _due(s, told, now)}
    return line, within_day | dict.fromkeys(named, now)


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
