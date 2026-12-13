"""The ``feed-filter`` subcommand surface — the sole contract with the skills.

Every subcommand emits one JSON object/array on stdout and returns an exit code;
the skills never reach into the Python internals, they parse this JSON. The
deterministic core (discover, gather, the seen-store, the vault writer) does the
work — the skills supply only the fuzzy judgments, among them cluster pick at
registration and keep/drop at run time.

Ordering invariants enforced here, not in the skills:

- **add-site**: snapshot the back-catalog as seen *first* (durable), write
  ``sites.toml`` *last* — a site in config without a snapshot would
  flood the back-catalog on its first run.
- **remind**: write the ``Feeds/`` note *then* ``seen.record`` in one process,
  record only on a successful write — never records an entry whose note could
  not be written. The note is hash-named by the canonical URL, so writing it
  again is idempotent (no duplicate), which is why there is no dedupe window.
- **run-articles**: ``remind``'s write-then-record order for each keep, kept in
  ``article_run``, which this command drives after the ``new-entries`` gather.
- **new-entries**: interleave entries round-robin across sites *before* the global
  cap so a noisy site can't starve the others; truncated entries are
  omitted and left unseen, so they reappear next run.
- **forum-new**: only forum sites (``kind == "forum"``); **new-entries** only
  non-forum sites — neither path ever sees the other's sites.
- **forum-remind**: write the ``Feeds/`` note *then* ``record_post`` (and
  ``set_op_verdict`` for the OP), record only on a successful write. A
  re-reminded topic upserts the *same* hash-named note, so no suppression is
  needed: the re-write preserves the human's ``shelved`` and clears ``read`` and
  ``dismissed`` so the new activity has somewhere to surface (``vault.py``).
- **forum-poll-done**: must be the **last** call for a topic in a run, after every
  candidate post has been dispositioned.
- **run-forum**: ``forum-remind``'s write-then-record order for each keep, kept in
  ``forum_run``, which also holds ``forum-poll-done``'s rule by advancing a topic
  only once none of its units is left unwritten.
"""

import argparse
import contextlib
import errno
import json
import sqlite3
import stat
import sys
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlsplit

import httpx

from feed_filter import body_cache, site_health
from feed_filter.article_run import Candidate, run_articles
from feed_filter.browser import (
    BrowserFetchError,
    MissingPlaywrightError,
    close_browser,
    require_playwright_for,
    require_playwright_if_needed,
)
from feed_filter.config import (
    DEFAULT_GATHER_CONCURRENCY,
    DEFAULT_GLOBAL_CAP,
    DEFAULT_JUDGE_CONCURRENCY,
    DEFAULT_PERSISTENT_FAILURE_RUNS,
    DEFAULT_POLL_OFFSETS_DAYS,
    DEFAULT_QUERY_RESULTS,
    QUERY_SITE_ID,
    SUMMARY_PREVIEW_CHARS,
    MissingEnvError,
    db_path,
    log_dir,
    selection_path,
    sites_path,
    vault_path,
)
from feed_filter.discover import DiscoveryCandidate, discover
from feed_filter.exa import ExaError, search, usable_cost
from feed_filter.feeds import NotAFeedError
from feed_filter.fetch import FetchError, build_client
from feed_filter.forum_pipeline import (
    FetchTally,
    GatherForumResult,
    RuleACandidate,
    admit_from_feeds,
    gather_forum,
)
from feed_filter.forum_replay import (
    TopicCache,
    judge_forum_post,
    judge_forum_topic,
    latest_entries,
    replay_forum,
)
from feed_filter.forum_run import ForumUnit, Poll, run_forum
from feed_filter.forum_store import finalize_poll, record_post, set_op_verdict
from feed_filter.judge import Runner, SdkRunner
from feed_filter.pipeline import FetchOutcome, fetch_entries, fetch_site, filter_gathered
from feed_filter.replay import feed_body, feed_entries, judge_entry, replay
from feed_filter.seen import is_environment_failure, is_seen, open_db, record, snapshot
from feed_filter.sites import (
    SiteConfig,
    SiteConfigError,
    UnknownSiteError,
    add_site,
    load_sites,
    set_enabled,
    update_pattern,
    validate_article_url_pattern,
)
from feed_filter.vault import (
    VaultError,
    VaultRepeatedKeyError,
    write_feed_note,
)
from kboat.canonical import CanonicalUrl, canonical_url
from kboat.cli import add_today_argument
from kboat.io_utils import unread_dir
from kboat.lock import VaultLockedError
from kboat.write import BadInputError, WriteStatus


class BadUrlError(ValueError):
    """A ``--url`` argument is not a URL ``canonical_url`` can parse."""


def _url_arg(raw: str) -> CanonicalUrl:
    try:
        return canonical_url(raw)
    except ValueError as exc:
        raise BadUrlError(f"--url is not a usable URL: {exc}") from exc


class BadArgvError(ValueError):
    """A CLI argument's text is not valid UTF-8."""


# discover's `url` is positional, while every other command's `url` dest is `--url`.
_POSITIONAL_ARG_COMMAND = {"url": "discover"}


def _reject_unencodable_args(args: argparse.Namespace) -> None:
    """Raise ``BadArgvError`` if any string argument holds an undecodable byte.

    POSIX decodes ``argv`` with ``surrogateescape``, so such a byte arrives as a lone
    surrogate and would fail only at a later UTF-8 encode, inside a handler. Run it
    before dispatch, so ``query-new`` sends no billed request when one query is bad.
    """
    for name, value in vars(args).items():
        items = value if isinstance(value, (list, tuple)) else (value,)
        for item in items:
            if not isinstance(item, str):
                continue
            try:
                item.encode("utf-8")
            except UnicodeEncodeError as exc:
                if _POSITIONAL_ARG_COMMAND.get(name) == args.command:
                    arg = name
                else:
                    arg = f"--{name.replace('_', '-')}"
                raise BadArgvError(f"{arg} is not valid text: {exc}") from exc


def _add_page_text(parser: argparse.ArgumentParser, *, summary: bool = False) -> None:
    """Add the page-derived text a recording command takes, as a flag or on stdin.

    A run held by a check that reads a command's text is denied a title that
    spells a word the check watches for; ``--fields-stdin`` lets the run put the
    text in a file and redirect it in, so the command line holds none of it.
    """
    text = parser.add_mutually_exclusive_group(required=True)
    text.add_argument("--title")
    text.add_argument(
        "--fields-stdin",
        dest="fields_stdin",
        action="store_true",
        help="read the text fields from a JSON object on stdin",
    )
    if summary:
        # None, not "", so main can tell a --summary given beside --fields-stdin.
        parser.add_argument(
            "--summary", default=None, help="short summary/snippet for the note (optional)"
        )


class BadStdinError(ValueError):
    """The text fields on stdin are not a JSON object this command can take."""


def _read_stdin_fields(args: argparse.Namespace) -> None:
    """Set ``args``' text fields from the JSON object on stdin.

    The object takes ``title``, and ``summary`` where the command has one; any
    other key is refused, so a misspelt one cannot leave a field silently unset.
    """
    try:
        fields = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise BadStdinError(f"stdin is not valid UTF-8: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise BadStdinError(f"stdin is not valid JSON: {exc}") from exc
    if not isinstance(fields, dict):
        raise BadStdinError("stdin is not a JSON object")
    allowed = {"title", "summary"} if hasattr(args, "summary") else {"title"}
    if unknown := sorted(set(fields) - allowed):
        raise BadStdinError(f"stdin has keys this command does not take: {unknown}")
    if "title" not in fields:
        raise BadStdinError("stdin has no title")
    for key, value in fields.items():
        if not isinstance(value, str):
            raise BadStdinError(f"stdin's {key} is not a string")
        setattr(args, key, value)


def _positive_int(value: str) -> int:
    """argparse type for a count that must be at least one.

    ``--num-results`` is the one flag that multiplies an Exa bill rather than
    bounding work already paid for, so a meaningless value should fail at parse
    time instead of being forwarded to a billed request. No upper bound: a larger
    value is the operator's own documented choice, and any ceiling would be made
    up.
    """
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {number}")
    return number


def _emit(obj: Any) -> None:
    """Write one JSON document to stdout (unicode preserved for readable titles)."""
    print(json.dumps(obj, ensure_ascii=False))


def _preview(text: str | None, limit: int) -> str | None:
    """First ``limit`` chars of ``text`` with an ellipsis when truncated, else
    ``text`` unchanged (``None`` passes through). What ``entry-body --preview``
    serves from a cached feed body, and the stdout ``summary`` of a ``query-new``
    entry, which nothing caches."""
    if text is None or len(text) <= limit:
        return text
    return text[:limit] + "…"


def _candidate_to_dict(c: DiscoveryCandidate) -> dict[str, Any]:
    return {
        "feed_url": c.feed_url,
        "feed_type": c.feed_type,
        "index_url": c.index_url,
        "article_url_pattern": c.article_url_pattern,
        "sample_urls": list(c.sample_urls),
        "entry_count": c.entry_count,
    }


def _site_to_dict(s: SiteConfig) -> dict[str, Any]:
    # list-sites is the JSON projection of the full model the skills read, so a
    # forum site must be as faithfully represented as a feed/scrape one. The
    # forum-run skill needs ``forum_subject`` to exclude the native subject from
    # the Rule-A judgment; it reaches it here, never by reading
    # sites.toml directly (the CLI is the only contract). The tuning fields are
    # included for the same faithful-projection reason (None when unset → the
    # config default applies at use time).
    return {
        "id": s.id,
        "name": s.name,
        "kind": s.kind,
        "feed_url": s.feed_url,
        "index_url": s.index_url,
        "article_url_pattern": s.article_url_pattern,
        "forum_url": s.forum_url,
        "forum_subject": s.forum_subject,
        "like_threshold": s.like_threshold,
        "interest_like_threshold": s.interest_like_threshold,
        "daily_watch_count": s.daily_watch_count,
        "weekly_watch_count": s.weekly_watch_count,
        "poll_offsets_days": (
            list(s.poll_offsets_days) if s.poll_offsets_days is not None else None
        ),
        "selection": s.selection,
        "requires_browser": s.requires_browser,
        "enabled": s.enabled,
    }


def _site_from_args(args: argparse.Namespace) -> SiteConfig:
    """Build (and shape-validate) a SiteConfig from add-site args.

    The pattern is checked here rather than left to ``add_site``'s own guard: the
    snapshot fetch runs first and would compile it, so without this the operator
    gets a raw ``re.error`` traceback instead of the CLI's ``error: …`` exit. Same
    reason ``cmd_heal_site`` validates before its re-scrape.
    """
    if args.article_url_pattern is not None:
        validate_article_url_pattern(args.article_url_pattern, args.id)
    return SiteConfig(
        id=args.id,
        name=args.name,
        feed_url=args.feed_url,
        index_url=args.index_url,
        article_url_pattern=args.article_url_pattern,
        selection=args.selection,
        requires_browser=args.requires_browser,
    )


def _select_sites(site_id: str | None) -> list[SiteConfig]:
    """Load the registry, optionally narrowing to one id (``UnknownSiteError`` if absent)."""
    sites = load_sites(sites_path())
    if site_id is None:
        return sites
    selected = [s for s in sites if s.id == site_id]
    if not selected:
        raise UnknownSiteError(f"no site with id {site_id!r}")
    return selected


def _round_robin(groups: list[list[Any]]) -> list[Any]:
    """Flatten per-site lists by interleaving one item from each in turn.

    With sites A=[a1,a2,a3] and B=[b1], yields [a1,b1,a2,a3]: a later global-cap
    truncation then trims the tail fairly instead of starving whichever site
    happened to sort last.
    """
    out: list[Any] = []
    for tier in zip_longest(*groups):
        out.extend(item for item in tier if item is not None)
    return out


def cmd_discover(args: argparse.Namespace) -> int:
    """Emit ``{candidates, rejection}``; a transport failure exits non-zero.

    The plain-HTTP fetch is load-bearing rather than incidental: the run path
    heals a scrape site only where discovery read the page the gather reads.
    Before changing this transport, read ARCHITECTURE's scrape self-heal invariant.
    """
    with build_client() as client:
        result = discover(args.url, client=client)  # FetchError propagates → exit 1
    _emit(
        {
            "candidates": [_candidate_to_dict(c) for c in result.candidates],
            "rejection": (
                {"reason": result.rejection.reason, "message": result.rejection.message}
                if result.rejection is not None
                else None
            ),
        }
    )
    return 0


def cmd_add_site(args: argparse.Namespace) -> int:
    """Register a site: snapshot its current entries seen, THEN write config."""
    site = _site_from_args(args)  # shape validation first
    # The on-disk gate can't see this site yet (config is written last), so check
    # the in-memory config before the snapshot — a flagged site on a Playwright-less
    # machine must fail with the friendly message, not a raw ModuleNotFoundError.
    require_playwright_for(site)
    try:
        with build_client() as client:
            entries = fetch_entries(site, client=client)  # full back-catalog (Fetch* → exit 1)
        with contextlib.closing(open_db(db_path())) as conn:
            snapshot(conn, site.id, [e.canonical_url for e in entries])  # durable, before config
        add_site(sites_path(), site)  # config last
    finally:
        close_browser()  # tear down a lazily-launched browser (no-op for httpx sites)
    _emit({"site_id": site.id, "kind": site.kind, "snapshotted": len(entries)})
    return 0


def cmd_list_sites(_args: argparse.Namespace) -> int:
    _emit([_site_to_dict(s) for s in load_sites(sites_path())])
    return 0


def cmd_selection_path(_args: argparse.Namespace) -> int:
    """Emit ``{path}``, the active keep/drop criteria file, for the judges to read.

    Each judging subagent reads the file itself rather than taking the criteria
    as restated in its task, so the run needs the path ``FEED_FILTER_SELECTION``
    selects, and cannot assume the package default.

    A missing file exits 1 — a run must not judge with no criteria — and still
    emits the path, which is where the report says to create it.
    """
    path = selection_path().absolute()
    _emit({"path": str(path)})
    if not path.is_file():
        print(f"error: no selection criteria at {path}", file=sys.stderr)
        return 1
    return 0


def _gather_host_key(site: SiteConfig) -> str:
    """The network host a gather fetch targets (``feed_url`` or ``index_url`` host).

    Sites sharing a host are grouped so they fetch **sequentially within one
    worker**, never concurrently — no host is ever hit by two simultaneous
    requests (crawler politeness); concurrency in ``cmd_new_entries`` is across
    hosts only. Falls back to the site id when the URL carries no netloc or does not
    parse, so a malformed entry becomes its own group, whose fetch then fails inside
    the per-site boundary rather than failing the whole gather here.
    """
    url = site.feed_url or site.index_url or ""
    try:
        netloc = urlsplit(url).netloc
    except ValueError:
        netloc = ""
    return netloc.lower() or site.id


def _fetch_all(sites: list[SiteConfig], *, client: httpx.Client) -> dict[str, FetchOutcome]:
    """Fetch every site's entries, returning ``{site_id: FetchOutcome}``.

    httpx sites are grouped by host (``_gather_host_key``) and fetched concurrently
    across hosts through a pool bounded at ``DEFAULT_GATHER_CONCURRENCY``; each
    worker fetches its host's sites in turn, so a host is never hit concurrently.
    ``requires_browser`` sites are fetched on the main thread because Playwright's
    sync API is not thread-safe. ``fetch_site`` absorbs a fetch failure into the
    outcome's ``error``; an *unexpected* exception is absorbed the same way, per
    site, so one bad site costs its own entries and nothing else — the rest of its
    host group and every other group still complete. That keeps the failure in the
    run summary (``sites[].error``, and the site-health counter it increments)
    instead of aborting the gather, and records nothing seen for the failed site,
    so the next run retries it. It is flagged ``unexpected`` so the summary can tell
    it from a classified fetch failure without parsing the message.

    What is *not* absorbed is a failure of the run rather than of a site: a
    ``MissingPlaywrightError`` means no browser site can be fetched at all, so
    absorbing it would report the same environment problem as N separate site
    outages. ``BaseException`` (an interrupt, a ``SystemExit``) propagates for the
    same reason.
    """
    outcomes: dict[str, FetchOutcome] = {}

    host_groups: dict[str, list[SiteConfig]] = {}
    for site in sites:
        if site.requires_browser:
            continue
        host_groups.setdefault(_gather_host_key(site), []).append(site)

    def fetch_one(site: SiteConfig) -> FetchOutcome:
        try:
            return fetch_site(site, client=client)
        except MissingPlaywrightError:
            raise  # the run's failure, not this site's
        except Exception as exc:  # noqa: BLE001 — the per-site absorb boundary
            # The type name matters: an unexpected exception's str() is often empty
            # (``RuntimeError()``), which would surface as a blank error.
            return FetchOutcome(entries=[], error=f"{type(exc).__name__}: {exc}", unexpected=True)

    def fetch_group(group: list[SiteConfig]) -> list[tuple[str, FetchOutcome]]:
        # One host per worker: fetch its sites sequentially (never concurrently).
        return [(s.id, fetch_one(s)) for s in group]

    if host_groups:
        with ThreadPoolExecutor(
            max_workers=min(DEFAULT_GATHER_CONCURRENCY, len(host_groups))
        ) as pool:
            for group_result in pool.map(fetch_group, host_groups.values()):
                for site_id, outcome in group_result:
                    outcomes[site_id] = outcome

    # Browser sites on the main thread (Playwright is single-threaded).
    for site in sites:
        if site.requires_browser:
            outcomes[site.id] = fetch_one(site)

    return outcomes


class SiteStatus(TypedDict):
    """One ``sites[]`` entry of a gather's report — the keys both gathers emit.

    Declared rather than composed as a dict literal at each gather, so the two
    gathers and the doc-sync gate over the run skills' enumerations of this key
    set all read one declaration. What each key means is on the command that
    emits it: ``cmd_new_entries`` and ``cmd_forum_new``.
    """

    site_id: str
    zero_links: bool
    error: str | None
    unexpected_error: bool
    consecutive_failures: int
    persistent: bool


def _gather_articles(
    conn: sqlite3.Connection, sites: list[SiteConfig], client: httpx.Client, global_cap: int
) -> tuple[list[dict[str, Any]], list[SiteStatus]]:
    """Gather ``sites``' unseen entries, interleaved and capped, with each site's status.

    Each entry carries its feed body as ``summary`` (``None`` for a scrape entry).
    The site-health counter is written here, once per site. The caller closes the
    browser a ``requires_browser`` site may have launched.
    """
    groups: list[list[dict[str, Any]]] = []
    site_status: list[SiteStatus] = []
    outcomes = _fetch_all(sites, client=client)
    for site in sites:
        gathered = filter_gathered(conn, site, outcomes[site.id])
        groups.append(
            [
                {
                    "site_id": site.id,
                    "url": str(e.canonical_url),
                    "title": e.title,
                    "summary": e.summary,
                    "kind": e.kind,
                }
                for e in gathered.entries
            ]
        )
        # Site-health escalation, the article-path mirror of cmd_forum_new. An
        # article site fetches a single feed/index, so "unreachable this run" is
        # simply a non-None gather error; a ``zero_links`` scrape (a broken pattern,
        # not an outage) is a distinct condition and does NOT increment. Same store,
        # keyed by site_id.
        if gathered.error is not None:
            failure_count = site_health.record_failure(conn, site.id)
        else:
            site_health.record_success(conn, site.id)
            failure_count = 0
        site_status.append(
            {
                "site_id": site.id,
                "zero_links": gathered.zero_links,
                "error": gathered.error,
                "unexpected_error": gathered.unexpected,
                "consecutive_failures": failure_count,
                "persistent": site_health.is_persistent(
                    failure_count, DEFAULT_PERSISTENT_FAILURE_RUNS
                ),
            }
        )
    # Interleave and clamp before the caller caches or judges, so only the emitted
    # set is touched.
    return _round_robin(groups)[:global_cap], site_status


def cmd_new_entries(args: argparse.Namespace) -> int:
    """Gather new entries across non-forum sites, interleave, apply global cap.

    Forum sites (``kind == "forum"``) are excluded so the article-path gather
    never reaches ``fetch_entries``'s ``assert index_url is not None`` guard or
    ``filter_gathered``'s scrape flag on a forum row.

    **Bounded per-host concurrency.** The gather is two phases. First the
    network-only ``fetch_site`` runs for every httpx site, fetched concurrently
    across hosts via a thread pool bounded at ``DEFAULT_GATHER_CONCURRENCY``; sites
    sharing a host are grouped into one worker and fetched in turn, so no host sees
    two concurrent requests (``_gather_host_key``). ``requires_browser`` sites use
    Playwright, whose sync API is not thread-safe, so they are fetched on the main
    thread. Then the DB-touching ``filter_gathered`` runs **serially on the main
    thread in registry order**, so the seen-store is read single-threaded and the
    round-robin ordering is unchanged — concurrency only collapses the
    network wall-clock, it does not reorder results.

    Each ``sites[]`` entry also carries ``unexpected_error`` — the error came from
    an exception the gather could not classify, so the run summary reports what it
    is instead of narrating it as an unreachable site. It does not attribute the
    fault: an unclassified exception is usually feed-filter's own, but a page can
    also feed the parser something it rejects.

    It also carries ``consecutive_failures`` (the durable
    per-site count from ``site_health``) and ``persistent`` (that count has
    reached ``DEFAULT_PERSISTENT_FAILURE_RUNS``), the article-path mirror of
    ``cmd_forum_new``. The count increments only when the site's gather errored
    this run (``gathered.error is not None``) and resets otherwise, so a stateless
    run can escalate a persistent outage at the threshold instead of re-deriving
    "transient" every run. A ``zero_links`` scrape does not increment
    — it is a broken pattern, not an outage, and where the run cannot heal it
    the run summary rather than this counter is what surfaces it. The CLI never
    auto-disables — escalation is surfaced in the run summary.
    """
    # Skip disabled sites entirely (no fetch, no error, no notification) — they stay in the
    # registry with their seen-store intact for a later enable-site.
    # Exclude forum sites: their gather path is ``cmd_forum_new``.
    sites = [s for s in _select_sites(args.site_id) if s.enabled and s.kind != "forum"]
    # Fail fast before any fetch if a registered site needs the browser but the
    # extra is missing, so a misconfigured run errors cleanly up front.
    require_playwright_if_needed(sites_path())
    entries: list[dict[str, Any]] = []
    try:
        with contextlib.closing(open_db(db_path())) as conn, build_client() as client:
            entries, site_status = _gather_articles(conn, sites, client, args.global_cap)
            # Stash each emitted feed entry's full body in the transient cache and drop
            # it from stdout, so neither the body nor its preview reaches this run's
            # orchestrator context: the judging haiku pulls both via ``entry-body``,
            # and a large run would otherwise carry one preview per entry through
            # every later orchestrator turn.
            body_cache.replace(conn, [(d["url"], d["summary"]) for d in entries if d["summary"]])
            for d in entries:
                del d["summary"]
    finally:
        close_browser()  # tear down a lazily-launched browser (no-op for httpx-only runs)
    _emit({"entries": entries, "sites": site_status})
    return 0


def cmd_query_new(args: argparse.Namespace) -> int:
    """Gather new, unseen pages by asking Exa one or more natural-language queries.

    The third gather kind. The article and forum paths poll registered *places*, so
    they can only ever return what a known publisher published; this one describes
    what is wanted and gets back pages whose meaning matches, which is how a page
    on a site nobody registered becomes reachable. Emits the same entry shape as
    ``new-entries`` so the judging half of a run skill is identical.

    Queries run in the order given and each is independent: one that errors records
    nothing and is reported against itself, leaving the rest to emit — the
    never-lost bias, since an unrecorded page is simply re-offered next run.

    Two dedupe layers, both before the cap. The seen-store drops a page another
    gather already dispositioned or snapshotted at registration (a query and a
    registered feed reaching the same page is expected, not an error), and a
    within-run set drops a page two queries both return, keeping the earlier
    query's copy. Results are then interleaved
    round-robin across queries *before* the global cap — the same fairness the
    article path applies across sites, so a broad query cannot starve a narrow one.
    Truncation leaves the remainder unseen, so it reappears next run rather than
    being lost.
    """
    seen_this_run: set[str] = set()
    groups: list[list[dict[str, Any]]] = []
    query_status: list[dict[str, Any]] = []
    cost = 0.0
    with contextlib.closing(open_db(db_path())) as conn, build_client() as client:
        for query in args.query:
            try:
                outcome = search(client, query, num_results=args.num_results)
            except ExaError as exc:  # unusable config (no key) — report, do not crash
                query_status.append({"query": query, "found": 0, "new": 0, "error": str(exc)})
                continue
            cost += outcome.cost_dollars
            group: list[dict[str, Any]] = []
            for hit in outcome.hits:
                cu = canonical_url(hit.url)
                if cu in seen_this_run or is_seen(conn, cu):
                    continue
                seen_this_run.add(cu)
                group.append(
                    {
                        "site_id": QUERY_SITE_ID,
                        "url": str(cu),
                        "title": hit.title,
                        "summary": _preview(hit.text, SUMMARY_PREVIEW_CHARS),
                        "kind": "query",
                        "query": query,
                    }
                )
            groups.append(group)
            query_status.append(
                {
                    "query": query,
                    "found": len(outcome.hits),
                    "new": len(group),
                    "error": outcome.error,
                }
            )
    _emit(
        {
            "entries": _round_robin(groups)[: args.global_cap],
            "queries": query_status,
            "cost_dollars": round(usable_cost(cost), 4),
        }
    )
    return 0


def cmd_entry_body(args: argparse.Namespace) -> int:
    """Emit one gathered entry's cached body, or its preview, for the judging subagent.

    ``new-entries`` caches each emitted feed entry's full body and puts none of it
    on stdout; the judge fetches it here so it lands only in the cheap judge's
    context. ``--preview`` caps ``body`` to ``SUMMARY_PREVIEW_CHARS``, the first
    stage of a staged judgment that reads the full body only for an entry the
    preview leaves in scope. Output is ``{url, body}``; ``body`` is
    ``null`` on a cache miss — a non-feed entry (scrape entries carry no body), an
    interrupted run, or a body evicted by a later ``new-entries`` — and the judge
    falls back to a full-page WebFetch, so never-lost holds.

    The lookup canonicalizes first, like ``remind`` and ``mark-seen``: the cache is
    keyed by the canonical URL ``new-entries`` emitted, so a caller holding a
    variant of that URL would otherwise miss a body that is cached. The emitted
    ``url`` is the canonical form the body was found under.
    """
    cu = _url_arg(args.url)
    with contextlib.closing(open_db(db_path())) as conn:
        body = body_cache.get(conn, cu)
    if args.preview:
        body = _preview(body, SUMMARY_PREVIEW_CHARS)
    _emit({"url": str(cu), "body": body})
    return 0


def judge_runner(model: str = "haiku") -> Runner:
    """The model boundary the judge commands call through (a test replaces it)."""
    return SdkRunner(model=model)


# The forum run's model split (the kboat-forum-run skill): the cross-domain call on
# an opening post needs Sonnet, a post's local value call stays on haiku.
TOPIC_MODEL = "sonnet"
POST_MODEL = "haiku"


def _criteria() -> str | None:
    """The active criteria file's text, or ``None`` after reporting it absent."""
    path = selection_path().absolute()
    if not path.is_file():
        print(f"error: no selection criteria at {path}", file=sys.stderr)
        return None
    return path.read_text(encoding="utf-8")


def _local_time(text: str) -> int:
    """A local wall-clock time (``YYYY-MM-DD HH:MM[:SS]``) as epoch seconds."""
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a local time: {text!r}") from exc


def cmd_judge_entry(args: argparse.Namespace) -> int:
    """Judge one article entry through the code-driven judge, recording nothing.

    The unit a session calls to redo a single judgment: the body comes from the
    site's feed fetched now, as ``new-entries`` would cache it, and an entry off the
    feed or on a scrape site is read from its page.
    """
    criteria = _criteria()
    if criteria is None:
        return 1
    (site,) = _select_sites(args.site_id)
    if site.kind == "forum":
        print(f"error: {site.id} is a forum; judge-entry judges article entries", file=sys.stderr)
        return 1
    url = str(_url_arg(args.url))
    with build_client() as client:
        fed, _errors = feed_entries([site], client)
    # Without ``--title`` a feed entry is shown the title its feed gives, as a run shows it.
    title = args.title
    if title is None and url in fed:
        title = fed[url].title
    _emit(
        judge_entry(
            site, url, title, body=feed_body(fed, url), criteria=criteria, runner=judge_runner()
        )
    )
    return 0


def cmd_replay_judge(args: argparse.Namespace) -> int:
    """Judge again the article entries a finished run decided, and compare (#275).

    Reads the seen-store and the registry and writes neither, nor the site-health
    counter or the vault; the report goes to stdout and to a file under the log dir.
    """
    criteria = _criteria()
    if criteria is None:
        return 1
    db = db_path()
    if not db.is_file():
        # Opening would create an empty store and report a quiet window instead.
        print(f"error: no seen-store at {db}", file=sys.stderr)
        return 1
    sites = load_sites(sites_path())
    with contextlib.closing(open_db(db)) as conn, build_client() as client:
        report = replay(
            conn,
            sites,
            since=args.since,
            until=args.until,
            criteria=criteria,
            runner=judge_runner(),
            client=client,
            log_dir=log_dir(),
        )
    _emit(report)
    return 0


def cmd_judge_topic(args: argparse.Namespace) -> int:
    """Judge one forum candidate through the code-driven judge, recording nothing.

    Without ``--post-id`` it is the topic's opening post under Rule A, read off
    ``latest.rss`` where the forum still lists the topic and off its JSON where not;
    with one, it is that post under Rule B, read off the topic's JSON.
    """
    criteria = _criteria()
    if criteria is None:
        return 1
    (site,) = _select_sites(args.site_id)
    if site.kind != "forum":
        print(f"error: {site.id} is not a forum; judge-topic judges forum topics", file=sys.stderr)
        return 1
    with build_client() as client:
        topics = TopicCache(client)
        if args.post_id is None:
            latest, error = latest_entries(site, client)
            if error is not None:
                # The topic is then read off its JSON, as one off the feed would be.
                print(
                    f"warning: latest.rss could not be read, so the topic JSON stands in: {error}",
                    file=sys.stderr,
                )
            record = judge_forum_topic(
                site,
                args.topic_id,
                latest=latest,
                topics=topics,
                criteria=criteria,
                runner=judge_runner(TOPIC_MODEL),
            )
        else:
            record = judge_forum_post(
                site,
                args.topic_id,
                args.post_id,
                topics=topics,
                criteria=criteria,
                runner=judge_runner(POST_MODEL),
            )
    _emit(record)
    return 0


def cmd_replay_forum(args: argparse.Namespace) -> int:
    """Judge again the forum verdicts a finished run recorded, and compare (#275).

    Reads the seen-store and the registry and writes neither, nor the site-health
    counter or the vault; the report goes to stdout and to a file under the log dir.
    """
    criteria = _criteria()
    if criteria is None:
        return 1
    db = db_path()
    if not db.is_file():
        # Opening would create an empty store and report a quiet window instead.
        print(f"error: no seen-store at {db}", file=sys.stderr)
        return 1
    sites = load_sites(sites_path())
    with contextlib.closing(open_db(db)) as conn, build_client() as client:
        report = replay_forum(
            conn,
            sites,
            since=args.since,
            until=args.until,
            criteria=criteria,
            op_runner=judge_runner(TOPIC_MODEL),
            post_runner=judge_runner(POST_MODEL),
            client=client,
            log_dir=log_dir(),
        )
    _emit(report)
    return 0


def _probed_vault() -> Path | None:
    """The vault, or ``None`` after reporting why no note could be written to it.

    A code-driven run checks it before any judgment is paid for; by ``stat`` rather
    than ``is_dir``, which reads a refused vault as an absent one.
    """
    vault = vault_path()
    try:
        if not stat.S_ISDIR(vault.stat().st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "Not a directory", str(vault))
    except OSError as exc:
        print(f"error: vault {unread_dir(exc)}", file=sys.stderr)
        return None
    return vault


def cmd_run_articles(args: argparse.Namespace) -> int:
    """Run one article pass from code: gather, judge each entry, write its disposition.

    The gather is ``new-entries``' and the dispositions are ``remind``'s and
    ``mark-seen``'s; the model is called only for each verdict (#275). The report,
    also written under the log dir, carries each entry's outcome with its SDK
    session and the gather's per-site status; the run summary and any self-heal
    are the calling session's. Exits 1 when the run stopped (``stopped`` says why:
    a write failure that will recur, as ``remind`` exits 1 on, or a streak of failed
    judgments).
    """
    vault = _probed_vault()
    criteria = _criteria() if vault is not None else None
    if vault is None or criteria is None:
        return 1
    sites = [s for s in load_sites(sites_path()) if s.enabled and s.kind != "forum"]
    require_playwright_if_needed(sites_path())
    with contextlib.closing(open_db(db_path())) as conn:
        try:
            with build_client() as client:
                gathered, site_status = _gather_articles(conn, sites, client, args.global_cap)
        finally:
            close_browser()  # nothing after the gather uses it
        candidates = [
            Candidate(
                site_id=d["site_id"],
                url=d["url"],
                title=d["title"],
                kind=d["kind"],
                body=d["summary"],
            )
            for d in gathered
        ]
        report = run_articles(
            conn,
            candidates,
            {s.id: s for s in sites},
            criteria=criteria,
            runner=judge_runner(),
            vault=vault,
            today=args.today,
            log_dir=log_dir(),
            concurrency=DEFAULT_JUDGE_CONCURRENCY,
            site_status=site_status,
        )
    _emit(report)
    return 1 if report["stopped"] is not None else 0


def cmd_remind(args: argparse.Namespace) -> int:
    """Write the kept entry as a ``Feeds/`` note, then record seen (kept=1).

    Vault write **first**, seen-record only on success: a ``VaultError`` (a write
    the writer refused) or ``OSError`` (the atomic write) raises before the record,
    so an entry whose note could not be written stays unseen for the next run to retry
    — the never-lost half. ``write_feed_note`` falls the note's ``title`` back to
    the URL when blank, so a ``--title ""`` still writes a valid note.
    """
    cu = _url_arg(args.url)
    result = write_feed_note(
        vault_path(),
        cu,
        title=args.title,
        feed_kind="article",
        site_id=args.site_id,
        summary=args.summary or "",
        wall=args.wall,
        today=args.today,
    )  # any write failure → exit 1, no record
    with contextlib.closing(open_db(db_path())) as conn:
        record(conn, cu, args.site_id, args.title or None, kept=1)
    _emit({"slug": result["slug"], "url": str(cu), "kept": True, "status": result["status"]})
    return 0


def cmd_mark_seen(args: argparse.Namespace) -> int:
    """Record a dropped entry seen (kept=0); no note."""
    cu = _url_arg(args.url)
    with contextlib.closing(open_db(db_path())) as conn:
        record(conn, cu, args.site_id, args.title or None, kept=0)
    _emit({"url": str(cu), "kept": False})
    return 0


def _scrape_site_for(site_id: str, verb: str) -> SiteConfig:
    """The enabled scrape site ``site_id`` names, or a ``SiteConfigError`` naming ``verb``.

    Shared by ``heal-site`` and ``resnapshot-site``, which re-scrape the same way and
    differ only in where the pattern comes from and whether config is written.
    """
    site = _select_sites(site_id)[0]  # UnknownSiteError if id absent — before any side effect
    if not site.enabled:
        # A disabled site is inert (new-entries skips it). Re-scraping would run a gather
        # it should not, and would slip past the on-disk Playwright gate (which now
        # ignores disabled sites) into a raw ModuleNotFoundError. Refuse — enable first.
        raise SiteConfigError(
            f"{verb} targets enabled sites only (site {site.id!r}); enable it first"
        )
    if site.kind != "scrape":
        raise SiteConfigError(f"{verb} targets scrape sites only (site {site.id!r})")
    return site


def _rescrape_and_snapshot(site: SiteConfig, pattern: str) -> int:
    """Re-scrape ``site`` under ``pattern`` and mark every match seen; return the count.

    The pattern is applied via an in-memory ``replace`` so the re-scrape uses it without
    committing it first — which is what lets ``heal-site`` keep its snapshot-first /
    config-last order. The count is the re-scrape's *matches*: ``snapshot`` is
    ``ON CONFLICT DO NOTHING``, so an already-seen URL is left as it was and is still
    counted. Writes NO feed note either way — a re-scrape is an operational notice, not
    a page, and feed notes are pages only. Who reports it differs by caller.
    """
    # The site is already on disk, so the on-disk gate sees it: fail fast if it is
    # browser-flagged but the extra is missing, before the re-scrape.
    require_playwright_if_needed(sites_path())
    try:
        with build_client() as client:
            entries = fetch_entries(replace(site, article_url_pattern=pattern), client=client)
        with contextlib.closing(open_db(db_path())) as conn:
            snapshot(conn, site.id, [e.canonical_url for e in entries])
    finally:
        close_browser()  # tear down a lazily-launched browser (F2: this re-scrapes too)
    return len(entries)


def cmd_heal_site(args: argparse.Namespace) -> int:
    """Re-scrape under a new pattern, snapshot the matches, THEN rewrite config.

    Snapshot-first / config-last, mirroring ``cmd_add_site``: the config write
    (``update_pattern``) is the *last* durable side effect, so a fetch failure can never
    leave ``sites.toml`` carrying the new pattern with no snapshot under it — that gap
    would flood the back-catalog on the next run.

    ``--pattern`` is required. Re-baselining a site under the pattern it already has is
    ``resnapshot-site``, a separate spelling on purpose: both commands mark every match
    seen with ``kept=NULL`` and nothing un-sees a row, so which one runs must never be
    decided by an argument the caller left off.

    Reporting is the caller's, which is the half ``_rescrape_and_snapshot`` leaves out.
    Its run-path caller (``kboat-feed-run``'s self-heal) reports the heal in the run
    summary; its hand caller (``kboat-add-feed-site``'s pattern repair) reports to the
    user. ``resnapshot-site`` has no run-path caller at all.
    """
    site = _scrape_site_for(args.site_id, args.command)
    # ``update_pattern`` rejects an uncompilable pattern too, but that is the last step:
    # checking here turns the re-scrape's raw ``re.error`` into the same ``error: …`` exit
    # as any other bad argument, before any fetch.
    validate_article_url_pattern(args.pattern, site.id)
    snapshotted = _rescrape_and_snapshot(site, args.pattern)
    update_pattern(sites_path(), site.id, args.pattern)  # config last (durable commit)
    _emit({"site_id": site.id, "pattern": args.pattern, "snapshotted": snapshotted})
    return 0


def cmd_resnapshot_site(args: argparse.Namespace) -> int:
    """Re-scrape under the site's STORED pattern and snapshot the matches; write no config.

    What a repointed site needs after a move: ``kboat-manage-feed-sites`` hand-edits the
    moved URL, and where that changed the article URLs the whole new index is unseen, so
    the next runs would judge it a capful at a time and file the keeps as second notes.

    It takes no pattern, so the caller never reads the stored one out and hands it back — a
    round trip through this CLI's JSON and a shell, either of which silently mangles a
    regex that ``heal-site`` would then commit. Nothing is written to ``sites.toml``, which
    is what ``kboat-manage-feed-sites`` relies on to leave the hand-edited row untouched.
    """
    site = _scrape_site_for(args.site_id, args.command)
    # SiteConfig's exactly-one invariant: the kind check above makes the pattern present.
    assert site.article_url_pattern is not None
    # Nothing else compiles the stored pattern — ``load_sites`` checks a row's shape and
    # not its regex, and ``sites.toml`` is hand-edited — and there is no ``update_pattern``
    # here to reject it later, so this is the only guard against a bare ``re.error``.
    validate_article_url_pattern(site.article_url_pattern, site.id)
    snapshotted = _rescrape_and_snapshot(site, site.article_url_pattern)
    _emit(
        {
            "site_id": site.id,
            "pattern": site.article_url_pattern,
            "snapshotted": snapshotted,
        }
    )
    return 0


def cmd_disable_site(args: argparse.Namespace) -> int:
    """Stop gathering a site; config and seen-store are preserved (UnknownSiteError if absent)."""
    set_enabled(sites_path(), args.site_id, False)
    _emit({"site_id": args.site_id, "enabled": False})
    return 0


def cmd_enable_site(args: argparse.Namespace) -> int:
    """Resume gathering a disabled site (UnknownSiteError if absent)."""
    set_enabled(sites_path(), args.site_id, True)
    _emit({"site_id": args.site_id, "enabled": True})
    return 0


def _forum_site_from_args(args: argparse.Namespace) -> SiteConfig:
    """Build (and shape-validate) a SiteConfig for a forum site from add-forum args."""
    return SiteConfig(
        id=args.id,
        name=args.name,
        forum_url=args.forum_url,
        forum_subject=getattr(args, "forum_subject", None),
        like_threshold=getattr(args, "like_threshold", None),
        interest_like_threshold=getattr(args, "interest_like_threshold", None),
        daily_watch_count=getattr(args, "daily_watch_count", None),
        weekly_watch_count=getattr(args, "weekly_watch_count", None),
        poll_offsets_days=(
            tuple(args.poll_offsets_days)
            if getattr(args, "poll_offsets_days", None) is not None
            else None
        ),
    )


def cmd_add_forum(args: argparse.Namespace) -> int:
    """Register a forum site by writing config only.

    Unlike ``cmd_add_site``, there is NO back-catalog snapshot here.  Article
    sites must snapshot first to avoid flooding on the first run.
    Forum sites do not have this risk: admission writes ``forum_watch`` rows at
    run time (``admit_from_feeds``), so registration only writes config and the
    watch set is built incrementally each run.  Snapshotting a forum back-catalog
    eagerly would silently discard every topic that was due for Rule-A judgment on
    the first run — a loss, not a safety measure.
    """
    site = _forum_site_from_args(args)  # shape validation first (SiteConfigError propagates)
    add_site(sites_path(), site)
    _emit({"site_id": site.id, "kind": site.kind, "forum_url": site.forum_url})
    return 0


@dataclass(frozen=True)
class _AdmitOutcome:
    """One site's whole Rule-A contribution, however the admission ended.

    Every field has a default, so the absorbing path below cannot leave a
    half-set outcome behind. ``reached`` is the site-health signal — whether this
    run holds a *positive* reachability verdict — and is wider than
    ``AdmitResult.all_feeds_failed``, since an admission that raised holds none
    either. That is why the absorbing path returns this type rather than a
    synthesized ``AdmitResult``, whose ``all_feeds_failed`` would be a claim about
    feeds that may well have answered. ``zero_links`` is ``AdmitResult``'s, and
    stays ``False`` on the absorbing path for the same reason.
    """

    candidates: list[RuleACandidate] = field(default_factory=list)
    error: str | None = None
    unexpected: bool = False
    reached: bool = False
    zero_links: bool = False


def _admit_or_absorb(
    conn: sqlite3.Connection,
    site: SiteConfig,
    *,
    client: httpx.Client,
    now: int,
    tally: FetchTally,
) -> _AdmitOutcome:
    """Run one site's Rule-A admission, absorbing what is that site's own.

    ``admit_from_feeds`` guards each feed against ``FetchError`` only, so this is
    the net for anything else it raises, at the cost of the site's whole Rule-A
    pass. Nothing durable is lost: ``admit_topic``'s writes are idempotent and a
    topic admitted before the raise still has ``op_interest_kept`` NULL, so the
    next run re-emits it. A store error and a ``BaseException`` propagate instead
    — see ARCHITECTURE's forum failure-isolation bullet.
    """
    try:
        result = admit_from_feeds(conn, site, client=client, now=now, tally=tally)
    except sqlite3.Error:
        raise  # the run's failure, not this site's
    except Exception as exc:  # noqa: BLE001 — the per-site Rule-A absorb boundary
        # The type name matters: an unexpected exception's str() is often empty
        # (``RuntimeError()``), which would surface as a blank error.
        return _AdmitOutcome(error=f"{type(exc).__name__}: {exc}", unexpected=True)
    return _AdmitOutcome(
        candidates=result.candidates,
        error=result.error,
        reached=not result.all_feeds_failed,
        zero_links=result.zero_links,
    )


def _gather_or_absorb(
    conn: sqlite3.Connection,
    site: SiteConfig,
    *,
    client: httpx.Client,
    now: int,
    tally: FetchTally,
) -> GatherForumResult:
    """Run one site's Rule-B gather, absorbing what escaped its own loop.

    ``gather_forum`` contains an unclassified failure per topic, so this catches
    only what runs outside that loop, which assembles nothing — hence the empty
    synthesized result is honest. Called separately from ``_admit_or_absorb``
    because they share no state: an admission that raised must not also forfeit
    Rule B. Same carve-outs for a store error and a ``BaseException``.
    """
    try:
        return gather_forum(conn, site, client=client, now=now, tally=tally)
    except sqlite3.Error:
        raise  # the run's failure, not this site's
    except Exception as exc:  # noqa: BLE001 — the per-site Rule-B absorb boundary
        return GatherForumResult(
            candidates=[],
            polled_topics=[],
            error=f"{type(exc).__name__}: {exc}",
            unexpected=True,
        )


def _gather_forum(
    conn: sqlite3.Connection,
    sites: list[SiteConfig],
    client: httpx.Client,
    global_cap: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[SiteStatus], int]:
    """``forum-new``'s gather: its ``topics``, ``polls``, ``sites`` and ``discourse_fetches``.

    The rules each follows are ``cmd_forum_new``'s docstring's.
    """
    now = int(time.time())

    groups: list[list[dict[str, Any]]] = []
    # Finalize worklists: list of (site_id, topic_id, like_count) from gather_forum.
    finalize_worklists: list[tuple[str, int, int]] = []
    site_status: list[SiteStatus] = []
    # Accumulated across sites; emitted as discourse_fetches (see cmd_forum_new's docstring).
    tally = FetchTally()

    for site in sites:
        admit = _admit_or_absorb(conn, site, client=client, now=now, tally=tally)
        gather = _gather_or_absorb(conn, site, client=client, now=now, tally=tally)
        unexpected = admit.unexpected or gather.unexpected

        # Serialize Rule-A candidates.
        rule_a = [
            {
                "site_id": site.id,
                "topic_id": c.topic_id,
                "topic_url": c.topic_url,
                "title": c.title,
                "rule": "A",
                "op_text": c.op_text,
            }
            for c in admit.candidates
        ]

        # Serialize Rule-B candidates.
        rule_b = [
            {
                "site_id": site.id,
                "topic_id": c.topic_id,
                "topic_url": c.topic_url,
                "title": c.title,
                "rule": "B",
                "effective_threshold": c.effective_threshold,
                "trigger_posts": [
                    {
                        "post_id": p.post_id,
                        "post_number": p.post_number,
                        "like_count": p.like_count,
                        "text": p.text,
                    }
                    for p in c.trigger_posts
                ],
            }
            for c in gather.candidates
        ]

        # Interleave Rule-A and Rule-B within this site so neither starves
        # the other; cross-site interleaving happens via _round_robin below.
        groups.append(_round_robin([rule_a, rule_b]))

        # Collect the finalize worklist from gather_forum for cap-safety check.
        for pt in gather.polled_topics:
            finalize_worklists.append((site.id, pt.topic_id, pt.like_count))

        # Site-health escalation (rule and rationale in cmd_forum_new's docstring). What
        # matters here: this keys on the typed admit signal, never on the
        # combined error string, so a dead-topic retirement or a partial feed
        # failure cannot false-escalate a reachable site.
        if not admit.reached:
            failure_count = site_health.record_failure(conn, site.id)
        else:
            site_health.record_success(conn, site.id)
            failure_count = 0

        # Combine per-path errors into one status entry per site.
        errors = [e for e in (admit.error, gather.error) if e is not None]
        site_status.append(
            {
                "site_id": site.id,
                "zero_links": admit.zero_links,
                "error": "; ".join(errors) if errors else None,
                "unexpected_error": unexpected,
                "consecutive_failures": failure_count,
                "persistent": site_health.is_persistent(
                    failure_count, DEFAULT_PERSISTENT_FAILURE_RUNS
                ),
            }
        )

    # Round-robin interleave across sites, then apply the global cap.
    all_candidates = _round_robin(groups)
    topics = all_candidates[:global_cap]

    # Cap-safety: emit a poll record for a topic iff every candidate entry bearing
    # its (site_id, topic_id) key survived the cap (never-lost).
    # Count candidates before and after the cap; a key is safe iff the counts match.
    # Topics with zero candidates (short-circuited or no qualifying posts) have
    # count_before == count_after == 0, so they are trivially safe.
    before: Counter[tuple[str, int]] = Counter(
        (c["site_id"], c["topic_id"]) for c in all_candidates
    )
    after: Counter[tuple[str, int]] = Counter((c["site_id"], c["topic_id"]) for c in topics)

    polls: list[dict[str, Any]] = []
    for site_id, topic_id, like_count in finalize_worklists:
        key = (site_id, topic_id)
        if after[key] == before[key]:
            polls.append({"site_id": site_id, "topic_id": topic_id, "like_count": like_count})

    return topics, polls, site_status, tally.count


def cmd_forum_new(args: argparse.Namespace) -> int:
    """Gather Rule-A and Rule-B candidates for forum sites.

    Filters to ``kind == "forum"`` sites so article sites are never passed to
    ``admit_from_feeds`` / ``gather_forum``.

    For each enabled forum site:
    - ``admit_from_feeds``: fetch the three RSS feeds, admit topics, emit Rule-A
      candidates for topics whose OP has not yet been judged (the only write is
      an idempotent INSERT-OR-IGNORE into ``forum_watch``).
    - ``gather_forum``: for each due topic, fetch its JSON, assemble Rule-B
      candidates from qualifying unseen posts.  Performs no writes.

    Candidates from all sites are interleaved round-robin before the global cap
    (reusing ``_round_robin``).  After capping, the ``polls`` worklist
    is emitted for every polled topic that is cap-safe — i.e. every candidate
    for that ``(site_id, topic_id)`` pair survived the cap.  A topic truncated
    by the cap is withheld from ``polls`` so it re-polls next run and no post
    is finalized before it is dispositioned (never-lost).

    A failure is contained at two levels: per topic inside ``gather_forum``, so a
    partially-gathered site emits the topics it finished; and per path here, via
    ``_admit_or_absorb`` / ``_gather_or_absorb``, for what the pipeline cannot
    absorb itself. The second costs the whole path that raised — an admission
    failure forfeits the site's Rule-A candidates, a gather failure its Rule-B
    candidates and polls. Both grains and their costs: ARCHITECTURE's forum
    failure-isolation bullet.

    The emitted ``discourse_fetches`` is the total Discourse HTTP calls this run
    made (RSS feeds + topic JSON, summed across sites) — a coarse politeness
    metric the skill reports; it excludes the judging subagents' ``WebFetch``.
    It counts attempted requests, a failed one included, and one run-wide
    ``FetchTally`` holds the count, so a call the per-site boundary caught still
    reports the requests it had made.

    Each ``sites[]`` entry carries four fields beyond ``error``:

    - ``zero_links`` — the site's ``latest.rss`` answered, yet listed no topic
      (``AdmitResult.zero_links``), which a quiet run does not produce. As on
      the article path it does not increment the
      counter: the site answered, so it resets as for any reached site, and the
      run summary rather than the counter is what surfaces it.
    - ``unexpected_error`` — an absorbed exception the run could not classify,
      the same typed flag the article path emits. It asserts only that the
      failure did not arrive as a ``FetchError``, so the skill reports the
      message verbatim rather than narrating an unreachable site.
    - ``consecutive_failures`` — the durable per-site count from ``site_health``.
      It increments when the admission found the site wholly unreachable
      (``AdmitResult.all_feeds_failed``) or itself raised, and resets on any run
      whose admission reported the site reachable, so a stateless run can
      distinguish a persistent failure from a one-run blip. It is keyed on the
      admission alone — that call is the site's reachability probe — with the
      reasoning in ARCHITECTURE's site-health bullet.
    - ``persistent`` — that count has reached ``DEFAULT_PERSISTENT_FAILURE_RUNS``.
      The CLI never auto-disables; escalation is surfaced in the run summary.
    """
    sites = [s for s in _select_sites(args.site_id) if s.enabled and s.kind == "forum"]
    with contextlib.closing(open_db(db_path())) as conn, build_client() as client:
        topics, polls, site_status, fetches = _gather_forum(conn, sites, client, args.global_cap)
    _emit(
        {
            "topics": topics,
            "polls": polls,
            "sites": site_status,
            "discourse_fetches": fetches,
        }
    )
    return 0


def cmd_forum_remind(args: argparse.Namespace) -> int:
    """Write the kept forum topic as a ``Feeds/`` note, then record the disposition.

    Mirrors the article path's ``cmd_remind`` ordering: the vault write **first**,
    the DB writes only on success. The note carries ``feed_kind: forum``.

    The two dedupe axes are written independently (the two rules
    dedupe per axis; the OP may be taken up under both A and B):

    - ``--post-id`` present (a Rule-B disposition) → ``record_post(kept=1)``
      marks that post seen in the post-grain store (``forum_post_seen``).
    - ``--is-op`` present (the Rule-A OP disposition) → ``set_op_verdict(kept=1)``
      records the topic-grain interest verdict (``forum_watch.op_interest_kept``).

    A Rule-A keep carries ``--is-op`` and **no** ``--post-id``: Rule A reads the
    OP from RSS and never holds its ``post_id``, so it writes only the
    topic-grain verdict and never touches the post-grain seen store. This keeps
    Rule A fetch-free and lets a later Rule-B pass re-judge the OP if it gains
    likes.

    **No cross-run URL suppression.** A forum reminder targets the topic top, so
    the same topic taken up twice (the two-axis A/B case, or a cross-run
    re-remind as a later post crosses the like threshold) resolves to the same
    URL, hence the same hash-named note: the second write is an idempotent
    ``upsert`` of that note, not a duplicate, so the disposition is recorded on
    every keep without tracking which URLs are already open.
    """
    cu = _url_arg(args.url)
    result = write_feed_note(
        vault_path(),
        cu,
        title=args.title,
        feed_kind="forum",
        site_id=args.site_id,
        summary=args.summary or "",
        wall=False,
        today=args.today,
    )  # any write failure → exit 1, no record
    with contextlib.closing(open_db(db_path())) as conn:
        if args.post_id is not None:
            record_post(conn, args.site_id, args.topic_id, args.post_id, kept=1)
        if args.is_op:
            set_op_verdict(conn, args.site_id, args.topic_id, kept=1)
    _emit(
        {
            "slug": result["slug"],
            "url": str(cu),
            "site_id": args.site_id,
            "topic_id": args.topic_id,
            "post_id": args.post_id,
            "kept": True,
            "status": result["status"],
        }
    )
    return 0


def cmd_forum_mark_seen(args: argparse.Namespace) -> int:
    """Record a dropped forum disposition (kept=0); no note.

    The two dedupe axes are written independently, exactly as in
    ``cmd_forum_remind`` but writing no vault note:

    - ``--post-id`` present (a Rule-B drop) → ``record_post(kept=0)`` marks the
      post seen so it is not re-judged.
    - ``--is-op`` present (a Rule-A OP drop) → ``set_op_verdict(kept=0)`` records
      the topic-grain interest verdict; it writes **no** post-grain seen, so a
      later Rule-B pass can still re-judge the OP if it gains likes.

    A Rule-A drop therefore carries ``--is-op`` and no ``--post-id`` (Rule A holds
    no OP ``post_id``), and never marks the OP seen at post grain.
    """
    with contextlib.closing(open_db(db_path())) as conn:
        if args.post_id is not None:
            record_post(conn, args.site_id, args.topic_id, args.post_id, kept=0)
        if args.is_op:
            set_op_verdict(conn, args.site_id, args.topic_id, kept=0)
    _emit(
        {
            "site_id": args.site_id,
            "topic_id": args.topic_id,
            "post_id": args.post_id,
            "kept": False,
        }
    )
    return 0


def cmd_forum_poll_done(args: argparse.Namespace) -> int:
    """Advance the poll counter for one topic after all its posts are dispositioned.

    This is the **last** call for a topic in a run.
    Resolves ``poll_offsets_days`` from the site config (per-site override else
    the config default loaded by ``SiteConfig`` at construction time).
    """
    site = _select_sites(args.site_id)[0]  # UnknownSiteError if absent — before any side effect
    offsets = (
        site.poll_offsets_days if site.poll_offsets_days is not None else DEFAULT_POLL_OFFSETS_DAYS
    )
    with contextlib.closing(open_db(db_path())) as conn:
        finalize_poll(conn, args.site_id, args.topic_id, args.like_count, offsets)
    _emit(
        {
            "site_id": args.site_id,
            "topic_id": args.topic_id,
            "like_count": args.like_count,
        }
    )
    return 0


def cmd_run_forum(args: argparse.Namespace) -> int:
    """Run one forum pass from code: gather, judge each candidate, write its disposition.

    The gather is ``forum-new``'s; the dispositions are ``forum-remind``'s and
    ``forum-mark-seen``'s, and each polled topic is advanced as ``forum-poll-done``
    does, once every unit of it is written. A Rule-A opening post is judged on
    ``TOPIC_MODEL`` and each Rule-B trigger post on ``POST_MODEL``. The report, also
    written under the log dir, carries each unit's outcome with its SDK session, the
    gather's per-site status and ``discourse_fetches``; the run summary is the
    calling session's. Exits 1 when the run stopped, as ``run-articles`` does.
    """
    vault = _probed_vault()
    criteria = _criteria() if vault is not None else None
    if vault is None or criteria is None:
        return 1
    sites = [s for s in load_sites(sites_path()) if s.enabled and s.kind == "forum"]
    with contextlib.closing(open_db(db_path())) as conn:
        with build_client() as client:
            topics, polls, site_status, fetches = _gather_forum(
                conn, sites, client, args.global_cap
            )
        report = run_forum(
            conn,
            _forum_units(topics),
            [Poll(**p) for p in polls],
            {s.id: s for s in sites},
            criteria=criteria,
            topic_runner=judge_runner(TOPIC_MODEL),
            post_runner=judge_runner(POST_MODEL),
            vault=vault,
            today=args.today,
            log_dir=log_dir(),
            concurrency=DEFAULT_JUDGE_CONCURRENCY,
            site_status=site_status,
            discourse_fetches=fetches,
        )
    _emit(report)
    return 1 if report["stopped"] is not None else 0


def _forum_units(topics: list[dict[str, Any]]) -> list[ForumUnit]:
    """One unit per judgment: a Rule-A candidate's opening post, each Rule-B trigger post."""
    units: list[ForumUnit] = []
    for t in topics:
        common = {
            "site_id": t["site_id"],
            "topic_id": t["topic_id"],
            "topic_url": t["topic_url"],
            "title": t["title"],
        }
        if t["rule"] == "A":
            units.append(ForumUnit(**common, rule="A", op_text=t["op_text"]))
        else:
            units.extend(
                ForumUnit(
                    **common,
                    rule="B",
                    post_id=p["post_id"],
                    post_number=p["post_number"],
                    like_count=p["like_count"],
                    text=p["text"],
                )
                for p in t["trigger_posts"]
            )
    return units


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="feed-filter")
    sub = parser.add_subparsers(dest="command", required=True)

    p_discover = sub.add_parser("discover", help="find feed/scrape candidates for a URL")
    p_discover.add_argument("url")
    p_discover.set_defaults(handler=cmd_discover)

    p_add = sub.add_parser("add-site", help="register a site (snapshots seen, then writes config)")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--name", required=True)
    p_add.add_argument("--feed-url", dest="feed_url")
    p_add.add_argument("--index-url", dest="index_url")
    p_add.add_argument("--article-url-pattern", dest="article_url_pattern")
    p_add.add_argument("--selection")
    p_add.add_argument(
        "--requires-browser",
        dest="requires_browser",
        action="store_true",
        help="fetch this site through the opt-in Playwright path (JS / anti-bot sites)",
    )
    p_add.set_defaults(handler=cmd_add_site)

    p_list = sub.add_parser("list-sites", help="list registered sites")
    p_list.set_defaults(handler=cmd_list_sites)

    p_selection = sub.add_parser(
        "selection-path", help="print the active keep/drop criteria file (for the judges)"
    )
    p_selection.set_defaults(handler=cmd_selection_path)

    p_new = sub.add_parser("new-entries", help="gather new, unseen entries across sites")
    p_new.add_argument("--site-id", dest="site_id")
    p_new.add_argument("--global-cap", dest="global_cap", type=int, default=DEFAULT_GLOBAL_CAP)
    p_new.set_defaults(handler=cmd_new_entries)

    p_query = sub.add_parser(
        "query-new", help="gather new, unseen pages by neural-searching one or more queries"
    )
    p_query.add_argument(
        "--query",
        action="append",
        required=True,
        help="a natural-language description of the wanted pages (repeatable)",
    )
    p_query.add_argument(
        "--num-results", dest="num_results", type=_positive_int, default=DEFAULT_QUERY_RESULTS
    )
    p_query.add_argument("--global-cap", dest="global_cap", type=int, default=DEFAULT_GLOBAL_CAP)
    p_query.set_defaults(handler=cmd_query_new)

    p_body = sub.add_parser(
        "entry-body", help="print one gathered entry's full cached body (for the judge)"
    )
    p_body.add_argument("--url", required=True)
    p_body.add_argument("--preview", action="store_true", help="print only the body's first part")
    p_body.set_defaults(handler=cmd_entry_body)

    p_run = sub.add_parser(
        "run-articles",
        help="run one article pass from code: gather, judge each entry, write dispositions",
    )
    p_run.add_argument("--global-cap", dest="global_cap", type=int, default=DEFAULT_GLOBAL_CAP)
    add_today_argument(p_run, hidden=True)  # as in `remind`, below
    p_run.set_defaults(handler=cmd_run_articles)

    p_replay = sub.add_parser(
        "replay-judge",
        help="judge a finished run's article entries again through the code-driven judge",
    )
    p_replay.add_argument("--since", required=True, type=_local_time, help="local time")
    p_replay.add_argument("--until", required=True, type=_local_time, help="local time")
    p_replay.set_defaults(handler=cmd_replay_judge)

    p_judge = sub.add_parser(
        "judge-entry", help="judge one article entry through the code-driven judge (no writes)"
    )
    p_judge.add_argument("--site-id", required=True)
    p_judge.add_argument("--url", required=True)
    p_judge.add_argument(
        "--title",
        default=None,
        help="title to judge by (default: the feed's, where it lists the entry)",
    )
    p_judge.set_defaults(handler=cmd_judge_entry)

    p_rforum = sub.add_parser(
        "replay-forum",
        help="judge a finished run's forum verdicts again through the code-driven judge",
    )
    p_rforum.add_argument("--since", required=True, type=_local_time, help="local time")
    p_rforum.add_argument("--until", required=True, type=_local_time, help="local time")
    p_rforum.set_defaults(handler=cmd_replay_forum)

    p_topic = sub.add_parser(
        "judge-topic",
        help="judge one forum topic (Rule A) or post (Rule B) through the code-driven judge "
        "(no writes)",
    )
    p_topic.add_argument("--site-id", required=True)
    p_topic.add_argument("--topic-id", required=True, type=int)
    p_topic.add_argument(
        "--post-id",
        type=int,
        default=None,
        help="judge this post under Rule B (default: the opening post under Rule A)",
    )
    p_topic.set_defaults(handler=cmd_judge_topic)

    p_remind = sub.add_parser(
        "remind", help="write a kept entry as a Feeds/ note and record it seen"
    )
    p_remind.add_argument("--site-id", dest="site_id", required=True)
    p_remind.add_argument("--url", required=True)
    _add_page_text(p_remind, summary=True)
    p_remind.add_argument(
        "--wall",
        action="store_true",
        help="the page is behind a login/paywall (judged on its summary alone)",
    )
    # A test hook, not part of the CLI's documented surface — but it stamps a
    # note through the shared writer, so it takes the shared flag's validation.
    add_today_argument(p_remind, hidden=True)
    p_remind.set_defaults(handler=cmd_remind)

    p_mark = sub.add_parser("mark-seen", help="record a dropped entry seen (kept=0)")
    p_mark.add_argument("--site-id", dest="site_id", required=True)
    p_mark.add_argument("--url", required=True)
    _add_page_text(p_mark)
    p_mark.set_defaults(handler=cmd_mark_seen)

    p_heal = sub.add_parser("heal-site", help="rewrite a scrape pattern and re-snapshot")
    p_heal.add_argument("--site-id", dest="site_id", required=True)
    p_heal.add_argument("--pattern", required=True)
    p_heal.set_defaults(handler=cmd_heal_site)

    p_resnap = sub.add_parser(
        "resnapshot-site",
        help="re-scrape a scrape site under its stored pattern and mark the matches seen",
    )
    p_resnap.add_argument("--site-id", dest="site_id", required=True)
    p_resnap.set_defaults(handler=cmd_resnapshot_site)

    p_disable = sub.add_parser(
        "disable-site", help="stop gathering a site (keeps its config + seen-store)"
    )
    p_disable.add_argument("--site-id", dest="site_id", required=True)
    p_disable.set_defaults(handler=cmd_disable_site)

    p_enable = sub.add_parser("enable-site", help="resume gathering a disabled site")
    p_enable.add_argument("--site-id", dest="site_id", required=True)
    p_enable.set_defaults(handler=cmd_enable_site)

    # --- Forum subcommands ---

    p_add_forum = sub.add_parser(
        "add-forum", help="register a Discourse forum site (writes config only, no snapshot)"
    )
    p_add_forum.add_argument("--id", required=True)
    p_add_forum.add_argument("--name", required=True)
    p_add_forum.add_argument("--forum-url", dest="forum_url", required=True)
    # Optional tuning overrides (all None → config defaults apply at run time).
    p_add_forum.add_argument("--forum-subject", dest="forum_subject")
    p_add_forum.add_argument("--like-threshold", dest="like_threshold", type=int)
    p_add_forum.add_argument("--interest-like-threshold", dest="interest_like_threshold", type=int)
    p_add_forum.add_argument("--daily-watch-count", dest="daily_watch_count", type=int)
    p_add_forum.add_argument("--weekly-watch-count", dest="weekly_watch_count", type=int)
    p_add_forum.add_argument(
        "--poll-offsets-days",
        dest="poll_offsets_days",
        type=int,
        nargs="+",
        help="poll offsets in days (e.g. --poll-offsets-days 0 1 7)",
    )
    p_add_forum.set_defaults(handler=cmd_add_forum)

    p_forum_new = sub.add_parser(
        "forum-new",
        help="gather Rule-A and Rule-B forum candidates across forum sites",
    )
    p_forum_new.add_argument("--site-id", dest="site_id")
    p_forum_new.add_argument(
        "--global-cap", dest="global_cap", type=int, default=DEFAULT_GLOBAL_CAP
    )
    p_forum_new.set_defaults(handler=cmd_forum_new)

    p_run_forum = sub.add_parser(
        "run-forum",
        help="run one forum pass from code: gather, judge each candidate, write dispositions",
    )
    p_run_forum.add_argument(
        "--global-cap", dest="global_cap", type=int, default=DEFAULT_GLOBAL_CAP
    )
    add_today_argument(p_run_forum, hidden=True)  # as in `remind`
    p_run_forum.set_defaults(handler=cmd_run_forum)

    p_forum_remind = sub.add_parser(
        "forum-remind",
        help="write a kept forum topic as a Feeds/ note and record the post seen (kept=1)",
    )
    p_forum_remind.add_argument("--site-id", dest="site_id", required=True)
    p_forum_remind.add_argument("--topic-id", dest="topic_id", type=int, required=True)
    # --post-id is optional: a Rule-B disposition passes it (records the post at
    # post grain); a Rule-A OP disposition omits it (records only the topic-grain
    # verdict via --is-op, since Rule A holds no OP post_id).
    p_forum_remind.add_argument("--post-id", dest="post_id", type=int, default=None)
    p_forum_remind.add_argument("--url", required=True)
    _add_page_text(p_forum_remind, summary=True)
    p_forum_remind.add_argument(
        "--is-op",
        dest="is_op",
        action="store_true",
        help="this is the Rule-A OP disposition; records the topic-grain interest verdict",
    )
    add_today_argument(p_forum_remind, hidden=True)  # as in `remind`, above
    p_forum_remind.set_defaults(handler=cmd_forum_remind)

    p_forum_mark = sub.add_parser(
        "forum-mark-seen",
        help="record a dropped forum post seen (kept=0); no note written",
    )
    p_forum_mark.add_argument("--site-id", dest="site_id", required=True)
    p_forum_mark.add_argument("--topic-id", dest="topic_id", type=int, required=True)
    # --post-id optional, mirroring forum-remind: a Rule-B drop passes it; a
    # Rule-A OP drop omits it and records only the topic-grain verdict (--is-op).
    p_forum_mark.add_argument("--post-id", dest="post_id", type=int, default=None)
    p_forum_mark.add_argument("--url", required=True)
    _add_page_text(p_forum_mark)
    p_forum_mark.add_argument(
        "--is-op",
        dest="is_op",
        action="store_true",
        help="this is the Rule-A OP disposition; records the topic-grain drop verdict",
    )
    p_forum_mark.set_defaults(handler=cmd_forum_mark_seen)

    p_forum_poll_done = sub.add_parser(
        "forum-poll-done",
        help="advance the poll counter for one topic (call LAST, after all posts are dispositioned)",
    )
    p_forum_poll_done.add_argument("--site-id", dest="site_id", required=True)
    p_forum_poll_done.add_argument("--topic-id", dest="topic_id", type=int, required=True)
    p_forum_poll_done.add_argument("--like-count", dest="like_count", type=int, required=True)
    p_forum_poll_done.set_defaults(handler=cmd_forum_poll_done)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse argv, dispatch, and map operational failures to a non-zero exit.

    Every expected runtime failure becomes a stderr ``error: …`` line and exit 1
    — never a traceback, never a silent success. Only the entries below qualify, so
    a bare ``ValueError`` or ``KeyError`` a bug raises beneath a handler reaches a
    traceback. Raise a domain type only for a value the operator supplied
    (``sites.toml``, an argument, the environment); an internal invariant that
    raised one would be reported as a user error.

    - ``FetchError`` — network / discover transport failure;
    - ``VaultError`` — a feed note could not be written (the writer refused it);
    - ``VaultLockedError`` — a K-Boat run held the vault for longer than the write was
      willing to wait, so the note was not written and the entry stays unseen. This
      one also prints ``{"status": "locked", …}`` on stdout, because it will *not*
      recur: the holder finishes. A run skill needs to tell it apart from a refused
      write or a disk error, which recur and mean stop, so it can leave this entry
      for the next run and keep reminding;
    - ``VaultRepeatedKeyError`` — the ``VaultError`` for a note naming a key on more
      than one line, which prints ``{"status": "repeated_key", "slug", "path",
      "keys"}`` on stdout: it clears only once a human deletes the line not meant,
      but it concerns this one note, so a run skill keeps reminding the others;
    - ``BadInputError`` — the shared writer refused the record itself. Nothing
      feed-filter assembles can trip it (its slug is a URL hash and its field
      names are literals), so this is the writer's contract being honoured here
      rather than a case that arises: an exception it can raise is one this CLI
      reports, or the ``error: …`` promise holds only for the failures foreseen;
    - ``BadArgvError`` — an argument's text is not valid UTF-8;
    - ``BadStdinError`` — ``--fields-stdin``'s input is not a JSON object of the
      text fields the command takes;
    - ``BadUrlError`` — a ``--url`` argument is not a URL ``canonical_url`` can parse;
    - ``SiteConfigError`` — a ``sites.toml`` entry or a site argument fails validation;
    - ``UnknownSiteError`` — ``--site-id`` names no registered site;
    - ``MissingEnvError`` — ``OBSIDIAN_VAULT_PATH`` is unset;
    - ``OSError`` — filesystem failures from the config writes / db open
      (disk full, permission, atomic-rename failure). Kept a bare builtin because
      every ``OSError`` this CLI can reach is the operator's environment, not a
      bug of ours.
    - ``BrowserFetchError`` — a browser-path gather failure that reaches a command
      directly (the add-site / heal-site / resnapshot-site snapshot), the browser
      analog of ``FetchError``;
    - ``NotAFeedError`` — the add-site snapshot's URL answered with a body holding no
      feed;
    - ``MissingPlaywrightError`` — a ``requires_browser`` site needs the optional
      extra, or Chromium would not launch (the message carries the install command);
    - a ``sqlite3.Error`` that ``seen.is_environment_failure`` accepts: a lock
      timeout, or a permission, memory, disk, or corruption failure. SQLite raises
      the same types for a bad statement, so any other ``sqlite3.Error`` is a SQL
      bug of ours and reaches a traceback.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "fields_stdin", False) and getattr(args, "summary", None) is not None:
        parser.error("argument --summary: not allowed with argument --fields-stdin")
    try:
        if getattr(args, "fields_stdin", False):
            _read_stdin_fields(args)
        _reject_unencodable_args(args)
        exit_code: int = args.handler(args)
    except VaultLockedError as exc:
        _emit({"status": WriteStatus.LOCKED, "holder": exc.holder})
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except VaultRepeatedKeyError as exc:
        _emit(exc.record)
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        if not is_environment_failure(exc):
            raise
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (
        FetchError,
        BrowserFetchError,
        NotAFeedError,
        VaultError,
        BadInputError,
        BadArgvError,
        BadStdinError,
        BadUrlError,
        SiteConfigError,
        UnknownSiteError,
        MissingEnvError,
        OSError,
        MissingPlaywrightError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return exit_code
