"""Dispatch + JSON-shape + ordering-invariant tests for the CLI.

Network is monkeypatched at the ``cli`` module boundary; the
seen-store, ``sites.toml``, and the output vault are real tmp files (``state_dir`` fixture) so the
ordering invariants — snapshot-before-config, remind-then-record, snapshot the
exact healed URLs, forum record-then-poll — are asserted against actual persisted
state.
"""

import contextlib
import io
import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

import kboat.lock
from feed_filter import browser, cli, forum_pipeline, seen
from feed_filter.browser import BrowserFetchError, MissingPlaywrightError
from feed_filter.config import (
    DEFAULT_PERSISTENT_FAILURE_RUNS,
    DEFAULT_QUERY_RESULTS,
    SUMMARY_PREVIEW_CHARS,
    db_path,
    sites_path,
    vault_path,
)
from feed_filter.discover import DiscoveryCandidate, DiscoveryRejection, DiscoveryResult
from feed_filter.exa import ExaError, QueryHit, QueryOutcome
from feed_filter.feeds import Entry, EntryKind
from feed_filter.fetch import FetchError
from feed_filter.forum_pipeline import (
    AdmitResult,
    FetchTally,
    GatherForumResult,
    PolledTopic,
    RuleACandidate,
    RuleBCandidate,
    TriggerPost,
)
from feed_filter.pipeline import FetchOutcome
from feed_filter.seen import count, is_seen, open_db
from feed_filter.sites import SiteConfig, add_site, load_sites
from feed_filter.vault import VaultError
from kboat.canonical import CanonicalUrl, canonical_url
from kboat.frontmatter import Value, parse_frontmatter
from kboat.lock import vault_lock
from kboat.naming import url_slug


def _feed_note_fm(url: str) -> dict[str, Value]:
    """Parse the frontmatter of the Feeds note written for ``url``."""
    note = vault_path() / "Feeds" / f"{url_slug(str(canonical_url(url)))}.md"
    return parse_frontmatter(note.read_text(encoding="utf-8"))


def _no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub out the real httpx client; monkeypatched core fns ignore it."""
    monkeypatch.setattr(cli, "build_client", lambda: contextlib.nullcontext(None))


def _entry(url: str, title: str | None = None, kind: EntryKind = "feed") -> Entry:
    return Entry(canonical_url(url), title, None, None, kind)


def _out(capsys: pytest.CaptureFixture[str]) -> Any:
    return json.loads(capsys.readouterr().out)


def _remind_args(command: str) -> list[str]:
    """What a note-writing subcommand requires, for a test about another flag."""
    topic = ["--topic-id", "1234"] if command == "forum-remind" else []
    return ["--site-id", "f1", "--title", "T", *topic]


# --- discover -------------------------------------------------------------


def test_discover_emits_candidates(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    candidate = DiscoveryCandidate(
        feed_url="https://e.example.com/f.xml",
        feed_type="feed",
        index_url="",
        article_url_pattern="",
        sample_urls=("https://e.example.com/a",),
        entry_count=3,
    )
    monkeypatch.setattr(cli, "discover", lambda url, *, client: DiscoveryResult((candidate,), None))

    assert cli.main(["discover", "https://e.example.com"]) == 0
    out = _out(capsys)
    assert out["candidates"][0]["feed_url"] == "https://e.example.com/f.xml"
    assert out["candidates"][0]["sample_urls"] == ["https://e.example.com/a"]
    assert out["rejection"] is None


def test_discover_passes_rejection_through(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    rejection = DiscoveryRejection("no_article_clusters", "point at the listing page")
    monkeypatch.setattr(cli, "discover", lambda url, *, client: DiscoveryResult((), rejection))

    assert cli.main(["discover", "https://e.example.com"]) == 0
    out = _out(capsys)
    assert out["candidates"] == []
    assert out["rejection"] == {
        "reason": "no_article_clusters",
        "message": "point at the listing page",
    }


def test_discover_transport_error_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)

    def boom(url: str, *, client: object) -> DiscoveryResult:
        raise FetchError(url)

    monkeypatch.setattr(cli, "discover", boom)
    assert cli.main(["discover", "https://e.example.com"]) == 1
    assert "error:" in capsys.readouterr().err


def test_discover_host_the_idna_codec_rejects_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A host the IDNA codec rejects is a fetch failure, not a traceback."""

    class Client:
        def get(self, url: str, **kwargs: object) -> object:
            raise UnicodeEncodeError("idna", "www..example.com", 4, 5, "label empty")

    monkeypatch.setattr(cli, "build_client", lambda: contextlib.nullcontext(Client()))
    assert cli.main(["discover", "https://www..example.com/"]) == 1
    assert "error: fetch failed" in capsys.readouterr().err


# --- add-site -------------------------------------------------------------


def test_add_site_snapshots_before_writing_config(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    entries = [_entry("https://e.example.com/posts/1"), _entry("https://e.example.com/posts/2")]
    monkeypatch.setattr(cli, "fetch_entries", lambda site, *, client: entries)

    events: list[str] = []
    real_snapshot = cli.snapshot
    real_add_site = cli.add_site

    def spy_snapshot(conn: sqlite3.Connection, site_id: str, urls: list[CanonicalUrl]) -> None:
        # The config file must not exist yet when the snapshot commits.
        assert not sites_path().exists()
        events.append("snapshot")
        real_snapshot(conn, site_id, urls)

    def spy_add_site(path: Path, site: SiteConfig) -> None:
        events.append("add_site")
        real_add_site(path, site)

    monkeypatch.setattr(cli, "snapshot", spy_snapshot)
    monkeypatch.setattr(cli, "add_site", spy_add_site)

    rc = cli.main(
        ["add-site", "--id", "f1", "--name", "Feed", "--feed-url", "https://e.example.com/f.xml"]
    )

    assert rc == 0
    assert events == ["snapshot", "add_site"]  # ordering enforced by the CLI
    out = _out(capsys)
    assert out == {"site_id": "f1", "kind": "feed", "snapshotted": 2}
    # The snapshot rows and the config entry both landed.
    assert [s.id for s in load_sites(sites_path())] == ["f1"]
    with contextlib.closing(open_db(db_path())) as conn:
        assert is_seen(conn, canonical_url("https://e.example.com/posts/1"))
        assert is_seen(conn, canonical_url("https://e.example.com/posts/2"))


def test_add_site_fetch_error_writes_no_config(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_client(monkeypatch)

    def boom(site: SiteConfig, *, client: object) -> list[Entry]:
        raise FetchError("https://e.example.com/f.xml")

    monkeypatch.setattr(cli, "fetch_entries", boom)
    rc = cli.main(
        ["add-site", "--id", "f1", "--name", "Feed", "--feed-url", "https://e.example.com/f.xml"]
    )

    assert rc == 1
    assert not sites_path().exists()  # config never written on a gather failure


def test_add_site_on_a_page_that_is_not_a_feed_writes_no_config(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def page(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<!doctype html><html><body><p>Home<br></body></html>")

    client = httpx.Client(transport=httpx.MockTransport(page))
    monkeypatch.setattr(cli, "build_client", lambda: client)
    rc = cli.main(
        ["add-site", "--id", "f1", "--name", "Feed", "--feed-url", "https://e.example.com/f.xml"]
    )

    assert rc == 1
    assert "not a feed" in capsys.readouterr().err
    assert not sites_path().exists()


def test_add_site_rejects_an_uncompilable_pattern_before_fetching(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A bad pattern fails registration up front, not as a traceback from the snapshot.

    The cold-start snapshot scrapes the index under the new pattern, so it compiles
    it before ``add_site``'s own guard is ever reached — an unguarded CLI would exit
    on a raw ``re.error`` instead of the ``error: …`` contract.
    """
    _no_client(monkeypatch)
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched before check"))

    rc = cli.main(
        [
            "add-site",
            "--id",
            "s1",
            "--name",
            "S",
            "--index-url",
            "https://e.example.com/blog",
            "--article-url-pattern",
            "/a(",
        ]
    )

    assert rc == 1
    assert "not a valid regex" in capsys.readouterr().err
    assert not sites_path().exists()  # nothing registered


def test_filesystem_error_surfaces_as_clean_exit(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # An OSError from a durable config write (disk full / permission / rename
    # failure) must surface as `error: …` + exit 1, not a traceback — the same
    # operational-failure principle that covers a vault write failure.
    _no_client(monkeypatch)
    monkeypatch.setattr(cli, "fetch_entries", lambda site, *, client: [])

    def boom(path: Path, site: SiteConfig) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cli, "add_site", boom)
    rc = cli.main(
        ["add-site", "--id", "f1", "--name", "Feed", "--feed-url", "https://e.example.com/f.xml"]
    )
    assert rc == 1
    assert "error: disk full" in capsys.readouterr().err


def test_seen_store_busy_error_on_open_db_surfaces_as_clean_exit(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A migration-lock timeout reports like any other operational one, not a traceback.

    Two processes opening the store at once serialize on the migration's
    ``BEGIN IMMEDIATE``, and the loser can exceed the busy timeout. Every skill parses
    the ``error: …`` + exit 1 contract, so a traceback there would break the run
    summary rather than report a retryable run.
    """
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))

    def boom(path: Path) -> sqlite3.Connection:
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise exc

    monkeypatch.setattr(cli, "open_db", boom)
    capsys.readouterr()  # drop the add-site output

    assert cli.main(["new-entries"]) == 1
    assert "error: database is locked" in capsys.readouterr().err


def test_seen_store_busy_error_on_an_ordinary_write_surfaces_as_clean_exit(
    state_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real lock timeout on an ordinary write, not the migration, reports too."""
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))
    with contextlib.closing(open_db(db_path())):
        pass  # fully migrate the store first, so the race below hits a write, not a migration

    holder = sqlite3.connect(db_path(), timeout=0.05)
    holder.execute("BEGIN IMMEDIATE")  # take the write lock and never release it here

    real_connect = sqlite3.connect

    def fast_timeout_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        kwargs["timeout"] = 0.05
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(seen.sqlite3, "connect", fast_timeout_connect)

    try:
        rc = cli.main(
            ["mark-seen", "--site-id", "a", "--url", "https://a.example.com/x", "--title", "T"]
        )
        assert rc == 1
        assert "error: database is locked" in capsys.readouterr().err
    finally:
        holder.rollback()
        holder.close()


def test_a_corrupt_seen_store_file_surfaces_as_clean_exit(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A seen-store file that is not a database reports, rather than tracebacks."""
    db_path().write_bytes(b"not a sqlite database")
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))

    rc = cli.main(
        ["mark-seen", "--site-id", "a", "--url", "https://a.example.com/x", "--title", "T"]
    )
    assert rc == 1
    assert "error:" in capsys.readouterr().err


# --- cli.main's error boundary ---------------------------------------------
#
# A deliberate failure is tested through `cli.main`, because a direct
# `pytest.raises(ValueError)` also passes when its raise is reverted to a bare builtin.


def test_a_bare_value_error_from_a_bug_is_not_reported_as_a_user_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``ValueError`` that is not one of the domain subclasses is a bug, not input."""
    _no_client(monkeypatch)

    def boom(url: str, *, client: object) -> DiscoveryResult:
        raise ValueError("not a domain exception")

    monkeypatch.setattr(cli, "discover", boom)
    with pytest.raises(ValueError, match="not a domain exception"):
        cli.main(["discover", "https://e.example.com"])


def test_a_bare_key_error_from_a_bug_is_not_reported_as_a_user_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``KeyError`` that is not ``UnknownSiteError`` is a bug, not an unknown id."""
    _no_client(monkeypatch)

    def boom(url: str, *, client: object) -> DiscoveryResult:
        raise KeyError("not a domain exception")

    monkeypatch.setattr(cli, "discover", boom)
    with pytest.raises(KeyError, match="not a domain exception"):
        cli.main(["discover", "https://e.example.com"])


@pytest.mark.parametrize(
    "toml_body",
    [
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n'
            'like_threshold = "6"\n',
            id="opt_int_wrong_type",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n'
            'enabled = "yes"\n',
            id="opt_bool_wrong_type",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n'
            'forum_url = "https://forum.example.com"\n'
            'poll_offsets_days = "not-a-list"\n',
            id="opt_int_list_not_a_list",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n'
            'forum_url = "https://forum.example.com"\n'
            "poll_offsets_days = [1, 2.5, 3]\n",
            id="opt_int_list_item_not_an_int",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nfeed_url = "https://a.example.com/f.xml"\n',
            id="req_str_missing_name",
        ),
        pytest.param(
            '[[site]]\nid = "  "\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n',
            id="id_blank",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "   "\nfeed_url = "https://a.example.com/f.xml"\n',
            id="name_blank",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\narticle_url_pattern = "/p/"\n',
            id="index_url_required_with_pattern",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n'
            "like_threshold = 6\n",
            id="forum_tuning_field_without_forum_url",
        ),
        pytest.param(
            f'[[site]]\nid = "{cli.QUERY_SITE_ID}"\nname = "A"\n'
            'feed_url = "https://a.example.com/f.xml"\n',
            id="reserved_id",
        ),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f1.xml"\n'
            '[[site]]\nid = "a"\nname = "A2"\nfeed_url = "https://a.example.com/f2.xml"\n',
            id="duplicate_id",
        ),
        pytest.param('[[site]]\nid = "a"\nname = "A"\n', id="exactly_one_of"),
        pytest.param('[[site]]\nid = "a\nname = "A"\n', id="not_valid_toml"),
        pytest.param(
            '[[site]]\nid = "a"\nname = "A"\nfeed_url = "https://a.example.com/f.xml"\n'
            "enabled = false\nenabled = false\n",
            id="duplicate_key_in_one_table",
        ),
    ],
)
def test_malformed_sites_toml_surfaces_as_clean_exit_through_main(
    state_dir: Path, toml_body: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each ``sites.py`` shape-validation raise still renders through ``cli.main``."""
    sites_path().write_text(toml_body, encoding="utf-8")
    assert cli.main(["list-sites"]) == 1
    assert "error:" in capsys.readouterr().err


def test_non_utf8_sites_toml_surfaces_as_clean_exit_through_main(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ``sites.toml`` that is not UTF-8 also renders through ``cli.main``."""
    sites_path().write_bytes(b'\xff\xfeid = "a"\nname = "A"\n')
    assert cli.main(["list-sites"]) == 1
    assert "error:" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["disable-site", "--site-id", "a"], id="set_enabled"),
        pytest.param(
            ["add-forum", "--id", "f", "--name", "F", "--forum-url", "https://forum.example.com"],
            id="add_site",
        ),
    ],
)
def test_a_writer_over_invalid_sites_toml_surfaces_as_clean_exit(
    state_dir: Path, argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """A command that parses ``sites.toml`` without ``load_sites`` renders it too."""
    sites_path().write_text('[[site]]\nid = "a\n', encoding="utf-8")
    assert cli.main(argv) == 1
    assert "error:" in capsys.readouterr().err


def test_remind_with_unset_vault_path_surfaces_as_clean_exit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unset ``OBSIDIAN_VAULT_PATH`` renders through ``cli.main``.

    Takes no ``state_dir``, which would set the variable this test needs unset.
    """
    rc = cli.main(["remind", "--site-id", "s1", "--url", "https://example.com/a", "--title", "T"])
    assert rc == 1
    assert "OBSIDIAN_VAULT_PATH" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["entry-body"], id="entry-body"),
        pytest.param(["remind", "--site-id", "s1", "--title", "T"], id="remind"),
        pytest.param(["mark-seen", "--site-id", "s1", "--title", "T"], id="mark-seen"),
        pytest.param(
            ["forum-remind", "--site-id", "s1", "--topic-id", "1", "--title", "T"],
            id="forum-remind",
        ),
    ],
)
def test_an_unparseable_url_argument_surfaces_as_clean_exit(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """A ``--url`` ``canonical_url`` cannot parse renders through ``cli.main``."""
    rc = cli.main([*argv, "--url", "https://example.com:99999/a"])
    assert rc == 1
    assert "error: --url is not a usable URL" in capsys.readouterr().err


def test_mark_seen_with_undecodable_argv_text_surfaces_as_clean_exit(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ``--title`` holding a byte argv could not decode renders through ``cli.main``.

    The lone surrogate is how ``surrogateescape`` hands such a byte to ``argv``.
    """
    rc = cli.main(
        [
            "mark-seen",
            "--site-id",
            "s1",
            "--url",
            "https://example.com/a",
            "--title",
            "caf\udcc3",
        ]
    )
    assert rc == 1
    assert "error: --title is not valid text" in capsys.readouterr().err


def test_query_new_with_undecodable_query_surfaces_as_clean_exit_before_any_request(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each item of the repeatable ``--query`` is checked before any query is sent."""
    _no_client(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(cli, "search", lambda *a, **k: calls.append("called"))

    rc = cli.main(["query-new", "--query", "good query", "--query", "caf\udce9 latte"])

    assert rc == 1
    assert "error: --query is not valid text" in capsys.readouterr().err
    assert calls == []


def test_discover_with_undecodable_url_names_the_positional_argument(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``discover``'s positional ``url`` is not named as a ``--url`` flag."""
    _no_client(monkeypatch)
    rc = cli.main(["discover", "https://example.com/\udce9"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "error: url is not valid text" in err
    assert "--url" not in err


# --- list-sites -----------------------------------------------------------


def test_list_sites_shape(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    add_site(sites_path(), SiteConfig(id="f1", name="Feed", feed_url="https://e.example.com/f.xml"))
    assert cli.main(["list-sites"]) == 0
    out = _out(capsys)
    assert out == [
        {
            "id": "f1",
            "name": "Feed",
            "kind": "feed",
            "feed_url": "https://e.example.com/f.xml",
            "index_url": None,
            "article_url_pattern": None,
            "forum_url": None,
            "forum_subject": None,
            "like_threshold": None,
            "interest_like_threshold": None,
            "daily_watch_count": None,
            "weekly_watch_count": None,
            "poll_offsets_days": None,
            "selection": None,
            "requires_browser": False,
            "enabled": True,
        }
    ]


def test_list_sites_projects_forum_config(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A forum site must be faithfully projected so the forum-run skill can read
    # forum_subject for the Rule-A native-subject exclusion via the CLI
    # contract, never by reading sites.toml directly.
    add_site(
        sites_path(),
        SiteConfig(
            id="ef",
            name="Elixir Forum",
            forum_url="https://elixirforum.com",
            forum_subject="Elixir",
            like_threshold=8,
            poll_offsets_days=(0, 2, 9),
        ),
    )
    assert cli.main(["list-sites"]) == 0
    row = _out(capsys)[0]
    assert row["kind"] == "forum"
    assert row["forum_url"] == "https://elixirforum.com"
    assert row["forum_subject"] == "Elixir"
    assert row["like_threshold"] == 8
    assert row["poll_offsets_days"] == [0, 2, 9]
    # Unset tuning fields project as None (the config default applies at use time).
    assert row["interest_like_threshold"] is None
    assert row["daily_watch_count"] is None
    assert row["weekly_watch_count"] is None


def test_list_sites_surfaces_requires_browser(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # list-sites is the JSON projection of the full model; a browser-backed site
    # must be distinguishable from an httpx one in the inventory the skills read.
    add_site(
        sites_path(),
        SiteConfig(
            id="js", name="JS", feed_url="https://e.example.com/f.xml", requires_browser=True
        ),
    )
    assert cli.main(["list-sites"]) == 0
    assert _out(capsys)[0]["requires_browser"] is True


# --- selection-path -------------------------------------------------------


def test_selection_path_emits_the_overridden_criteria_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The judge reads the file this names, so it must be the one the env selects."""
    criteria = tmp_path / "elsewhere-selection.md"
    criteria.write_text("# Selection criteria\n", encoding="utf-8")
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))

    assert cli.main(["selection-path"]) == 0
    assert _out(capsys) == {"path": str(criteria)}


def test_selection_path_resolves_a_relative_override_to_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The judge's Read takes only an absolute path, whatever the env holds."""
    (tmp_path / "selection.md").write_text("# Selection criteria\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FEED_FILTER_SELECTION", "selection.md")

    assert cli.main(["selection-path"]) == 0
    assert _out(capsys) == {"path": str(tmp_path / "selection.md")}


def test_selection_path_without_the_file_exits_nonzero_naming_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run must not judge with no criteria, and the report needs where to put them."""
    criteria = tmp_path / "selection.md"
    monkeypatch.setenv("FEED_FILTER_SELECTION", str(criteria))

    assert cli.main(["selection-path"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"path": str(criteria)}
    assert "error:" in captured.err


# --- enable / disable -----------------------------------------------------


def test_disable_then_enable_site(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    add_site(sites_path(), SiteConfig(id="s", name="S", feed_url="https://e.example.com/f.xml"))

    assert cli.main(["disable-site", "--site-id", "s"]) == 0
    assert _out(capsys) == {"site_id": "s", "enabled": False}
    assert load_sites(sites_path())[0].enabled is False
    assert "enabled = false" in sites_path().read_text(encoding="utf-8")

    assert cli.main(["enable-site", "--site-id", "s"]) == 0
    assert _out(capsys) == {"site_id": "s", "enabled": True}
    assert load_sites(sites_path())[0].enabled is True
    assert "enabled" not in sites_path().read_text(encoding="utf-8")


def test_disable_site_unknown_id_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_site(sites_path(), SiteConfig(id="s", name="S", feed_url="https://e.example.com/f.xml"))
    assert cli.main(["disable-site", "--site-id", "nope"]) == 1
    assert "error:" in capsys.readouterr().err


def test_new_entries_skips_disabled_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="on", name="On", feed_url="https://a.example.com/f.xml"))
    add_site(sites_path(), SiteConfig(id="off", name="Off", feed_url="https://b.example.com/f.xml"))
    assert cli.main(["disable-site", "--site-id", "off"]) == 0
    capsys.readouterr()

    gathered_ids: list[str] = []

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        gathered_ids.append(site.id)
        return FetchOutcome(entries=[], error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries"]) == 0
    out = _out(capsys)
    assert gathered_ids == ["on"]  # the disabled site is never gathered
    assert [s["site_id"] for s in out["sites"]] == ["on"]  # and absent from the status


# --- new-entries ----------------------------------------------------------


def test_new_entries_round_robin_truncation_leaves_later_sites_unseen(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))
    add_site(sites_path(), SiteConfig(id="b", name="B", feed_url="https://b.example.com/f.xml"))

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        if site.id == "a":
            ents = [_entry(f"https://a.example.com/{i}") for i in range(3)]
        else:
            ents = [_entry("https://b.example.com/0")]
        return FetchOutcome(entries=ents, error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    rc = cli.main(["new-entries", "--global-cap", "3"])
    assert rc == 0
    out = _out(capsys)
    urls = [e["url"] for e in out["entries"]]
    # Round-robin: site b's single entry is reached before site a's
    # tail is exhausted, so a noisy site a can't starve b. a/2 is truncated.
    assert urls == ["https://a.example.com/0", "https://b.example.com/0", "https://a.example.com/1"]
    assert "https://a.example.com/2" not in urls
    assert out["sites"] == [
        {
            "site_id": "a",
            "zero_links": False,
            "error": None,
            "unexpected_error": False,
            "consecutive_failures": 0,
            "persistent": False,
        },
        {
            "site_id": "b",
            "zero_links": False,
            "error": None,
            "unexpected_error": False,
            "consecutive_failures": 0,
            "persistent": False,
        },
    ]
    # Nothing is recorded by new-entries; the truncated entry reappears next run.
    with contextlib.closing(open_db(db_path())) as conn:
        assert count(conn) == 0


def test_new_entries_caches_full_body_and_emits_no_body_text(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The full feed body is stashed in the body cache and stdout carries no body
    text at all: the judge pulls a bounded preview via ``entry-body --preview`` and
    the full body via ``entry-body``, so neither enters the run orchestrator's
    context however many entries the run gathers."""
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))
    body = "Full article body. " + "x" * 1000  # longer than SUMMARY_PREVIEW_CHARS
    url = "https://a.example.com/deep"

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        ents = [Entry(canonical_url(url), "Deep", body, None, "feed")]
        return FetchOutcome(entries=ents, error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries"]) == 0
    entry = _out(capsys)["entries"][0]
    assert entry == {"site_id": "a", "url": url, "title": "Deep", "kind": "feed"}

    # entry-body --preview gives the judge a bounded preview (with an ellipsis).
    assert cli.main(["entry-body", "--url", url, "--preview"]) == 0
    preview = body[:SUMMARY_PREVIEW_CHARS] + "…"
    assert _out(capsys) == {"url": url, "body": preview}

    # entry-body pulls the full body back from the cache for the judge.
    assert cli.main(["entry-body", "--url", url]) == 0
    assert _out(capsys) == {"url": url, "body": body}


def test_entry_body_cache_miss_returns_null(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A url not cached by ``new-entries`` (a scrape entry, or a stale/interrupted
    run) returns ``body: null``, so the judge falls back to a WebFetch."""
    url = "https://x.example.com/gone"
    assert cli.main(["entry-body", "--url", url]) == 0
    assert _out(capsys) == {"url": url, "body": None}
    assert cli.main(["entry-body", "--url", url, "--preview"]) == 0
    assert _out(capsys) == {"url": url, "body": None}


def test_entry_body_canonicalizes_the_lookup_url(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A non-canonical variant of a cached entry's URL still hits the cache.

    The cache is keyed by the canonical URL ``new-entries`` emitted, so a caller
    holding a tracking-tagged or fragment-bearing variant of it — the same page —
    must be normalized to that key, matching ``remind`` and ``mark-seen``, rather
    than reported as a miss and re-fetched in full.
    """
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))
    body = "Full article body."

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        url = canonical_url("https://a.example.com/deep")
        return FetchOutcome(entries=[Entry(url, "Deep", body, None, "feed")], error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries"]) == 0
    cached = _out(capsys)["entries"][0]["url"]

    variant = "https://a.example.com/deep?utm_source=rss#intro"
    assert str(canonical_url(variant)) == cached, "premise: the variant is the same page"
    assert cli.main(["entry-body", "--url", variant]) == 0
    # The emitted url is the canonical key the body was found under, not the input.
    assert _out(capsys) == {"url": cached, "body": body}


def test_new_entries_caches_duplicate_canonical_url_without_crashing(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two feeds carrying the same article emit two entries with one canonical URL;
    the body cache must tolerate the duplicate (keeping the longer body; equal length
    keeps the first), not wedge the run on the PRIMARY KEY — nothing is recorded seen
    during ``new-entries`` to collapse them, and the never-lost bias keeps both on
    stdout (dedupe is downstream)."""
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))
    add_site(sites_path(), SiteConfig(id="b", name="B", feed_url="https://b.example.com/f.xml"))

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        ents = [
            Entry(
                canonical_url("https://shared.example.com/post"),
                "Shared",
                f"body {site.id}",
                None,
                "feed",
            )
        ]
        return FetchOutcome(entries=ents, error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries"]) == 0
    urls = [e["url"] for e in _out(capsys)["entries"]]
    assert len(urls) == 2 and len(set(urls)) == 1  # both emitted, one canonical URL

    assert cli.main(["entry-body", "--url", urls[0]]) == 0
    assert _out(capsys)["body"] in {"body a", "body b"}


def test_new_entries_does_not_cache_capped_entries(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only the emitted (post global-cap) set is cached; an entry truncated by the
    cap has no cached body, so ``entry-body`` misses and the judge would WebFetch."""
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        ents = [
            Entry(canonical_url(f"https://a.example.com/{i}"), f"T{i}", f"body {i}", None, "feed")
            for i in range(3)
        ]
        return FetchOutcome(entries=ents, error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries", "--global-cap", "2"]) == 0
    emitted = [e["url"] for e in _out(capsys)["entries"]]
    assert len(emitted) == 2
    dropped = str(canonical_url("https://a.example.com/2"))
    assert dropped not in emitted

    assert cli.main(["entry-body", "--url", dropped]) == 0
    assert _out(capsys)["body"] is None


def test_new_entries_counts_a_feed_url_serving_a_page_as_a_failure(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Counted as a success, a dropped feed would reset the counter every run and reach
    nobody; counted as a failure, it escalates like any other chronic outage."""

    def page(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<!doctype html><html><body><p>Home<br></body></html>")

    add_site(sites_path(), SiteConfig(id="f", name="F", feed_url="https://f.example.com/feed"))
    monkeypatch.setattr(
        cli, "build_client", lambda: httpx.Client(transport=httpx.MockTransport(page))
    )

    for _ in range(DEFAULT_PERSISTENT_FAILURE_RUNS):
        assert cli.main(["new-entries"]) == 0
        status = _out(capsys)["sites"][0]

    assert status["error"] == "response from https://f.example.com/feed is not a feed"
    assert status["unexpected_error"] is False
    assert status["consecutive_failures"] == DEFAULT_PERSISTENT_FAILURE_RUNS
    assert status["persistent"] is True


def test_new_entries_zero_links_does_not_increment_failure_counter(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A zero_links scrape is a broken pattern, not an outage, so it must leave the
    site-health counter at 0 — persistence tracks unreachability, not broken
    patterns, and that holds whether or not the run can heal this one. Only a
    non-None gather error increments.
    """
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s",
            name="S",
            index_url="https://s.example.com/",
            article_url_pattern="/post/*",
        ),
    )

    # A scrape site whose live index yields no pattern match: fetch returns zero
    # entries, so filter_gathered derives zero_links (index_matches == 0) itself.
    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        return FetchOutcome(entries=[], error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries"]) == 0
    status = _out(capsys)["sites"][0]
    assert status["zero_links"] is True
    assert status["consecutive_failures"] == 0
    assert status["persistent"] is False


def test_new_entries_fetches_hosts_concurrently_but_serializes_same_host(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bounded per-host concurrency: distinct hosts fetch in parallel, but two sites
    on one host never fetch concurrently (crawler politeness).

    Two hosts each carry two sites. A ``Barrier(2)`` rendezvous inside the fake
    fetch forces the two *hosts* to be in flight simultaneously — a serial gather
    would deadlock on the first wait and hit the timeout, so the run completing at
    all proves cross-host concurrency. A per-host in-flight counter proves the two
    same-host sites are fetched one at a time (max concurrency per host == 1).
    """
    for host in ("a", "b"):
        for n in (1, 2):
            add_site(
                sites_path(),
                SiteConfig(
                    id=f"{host}{n}",
                    name=f"{host}{n}",
                    feed_url=f"https://{host}.example.com/{n}.xml",
                ),
            )
    _no_client(monkeypatch)

    barrier = threading.Barrier(2, timeout=5)  # two hosts must rendezvous per wave
    lock = threading.Lock()
    active: dict[str, int] = {}
    peak: dict[str, int] = {}

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        host = urlsplit(site.feed_url or "").netloc
        with lock:
            active[host] = active.get(host, 0) + 1
            peak[host] = max(peak.get(host, 0), active[host])
        barrier.wait()  # blocks until the other host's worker also arrives
        with lock:
            active[host] -= 1
        return FetchOutcome(entries=[], error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    assert cli.main(["new-entries"]) == 0
    # Every host was reached; none ever had two simultaneous in-flight fetches.
    assert set(peak) == {"a.example.com", "b.example.com"}
    assert max(peak.values()) == 1


def test_new_entries_unexpected_worker_exception_is_isolated_to_its_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An *unexpected* (non-``FetchError``) exception costs only its own site.

    It is absorbed into that site's ``error`` exactly as a fetch failure is, so
    every other site's entries still reach stdout — a bug on one of ~80 sites must
    not discard the whole gather. The failure stays visible (``sites[].error``, and
    the site-health counter it increments) and records nothing seen, so the next
    run retries it.

    ``b1`` and ``b2`` share a host, so they run in one worker: the isolation has to
    be per site, not per host group, or ``b2`` would be lost with ``b1``. ``c1``
    fails the classified way (as ``fetch_site`` absorbs a ``FetchError``) so the two
    kinds are asserted side by side: only the unclassified one is flagged, which is
    what lets the run summary recommend a site remedy for one and a bug report for
    the other.
    """
    hosts = {"a": ["a1"], "b": ["b1", "b2"], "c": ["c1"]}
    for host, ids in hosts.items():
        for site_id in ids:
            add_site(
                sites_path(),
                SiteConfig(
                    id=site_id,
                    name=site_id,
                    feed_url=f"https://{host}.example.com/{site_id}.xml",
                ),
            )
    _no_client(monkeypatch)

    def boom(site: SiteConfig, *, client: object) -> FetchOutcome:
        if site.id == "b1":
            raise RuntimeError("bug in a worker")
        if site.id == "c1":
            return FetchOutcome(entries=[], error="fetch of 'https://c…' failed")
        return FetchOutcome(entries=[_entry(f"https://e.example.com/{site.id}")], error=None)

    monkeypatch.setattr(cli, "fetch_site", boom)
    capsys.readouterr()  # drop the add-site output

    assert cli.main(["new-entries"]) == 0
    out = _out(capsys)
    assert [e["site_id"] for e in out["entries"]] == ["a1", "b2"]

    status = {s["site_id"]: s for s in out["sites"]}
    assert status["b1"]["error"] == "RuntimeError: bug in a worker"
    assert status["b1"]["unexpected_error"] is True  # a bug, not an outage
    assert status["b1"]["consecutive_failures"] == 1  # escalates like any outage
    assert status["c1"]["error"] is not None  # a real outage, reported as one
    assert status["c1"]["unexpected_error"] is False
    assert all(status[i]["error"] is None for i in ("a1", "b2"))
    assert all(status[i]["unexpected_error"] is False for i in ("a1", "b2"))


def test_new_entries_isolates_a_site_whose_url_does_not_parse(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ``feed_url`` ``urlsplit`` rejects costs its own site, not the gather."""
    sites_path().write_text(
        '[[site]]\nid = "bad"\nname = "Bad"\nfeed_url = "https://[bad/f.xml"\n'
        '[[site]]\nid = "ok"\nname = "Ok"\nfeed_url = "https://ok.example.com/f.xml"\n',
        encoding="utf-8",
    )
    _no_client(monkeypatch)

    def fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        return FetchOutcome(entries=[_entry(f"https://e.example.com/{site.id}")], error=None)

    monkeypatch.setattr(cli, "fetch_site", fetch)

    assert cli.main(["new-entries"]) == 0
    assert {e["site_id"] for e in _out(capsys)["entries"]} == {"bad", "ok"}


def test_new_entries_does_not_absorb_a_missing_browser(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unusable browser install fails the run instead of becoming a site error.

    It is the run's failure, not the site's: absorbing it would report one
    environment problem as N site outages, escalate them through the site-health
    counter, and bury the install command the operator needs in a per-site message.
    """
    add_site(
        sites_path(),
        SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml", requires_browser=True),
    )
    add_site(sites_path(), SiteConfig(id="b", name="B", feed_url="https://b.example.com/f.xml"))
    _no_client(monkeypatch)

    def boom(site: SiteConfig, *, client: object) -> FetchOutcome:
        if site.requires_browser:
            raise MissingPlaywrightError("install chromium")
        return FetchOutcome(entries=[], error=None)

    monkeypatch.setattr(cli, "fetch_site", boom)
    capsys.readouterr()  # drop the add-site output

    assert cli.main(["new-entries"]) == 1
    captured = capsys.readouterr()
    assert "install chromium" in captured.err
    assert captured.out == ""  # no partial, exit-0 gather emitted


def test_new_entries_unknown_site_id_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["new-entries", "--site-id", "nope"]) == 1
    assert "error:" in capsys.readouterr().err


# --- remind / mark-seen ---------------------------------------------------


def test_remind_against_a_broken_existing_note_surfaces_as_clean_exit(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A re-remind that reads a hand-broken existing note reports, not tracebacks."""
    url = "https://e.example.com/a"
    feeds_dir = vault_path() / "Feeds"
    feeds_dir.mkdir(parents=True, exist_ok=True)
    note_path = feeds_dir / f"{url_slug(str(canonical_url(url)))}.md"
    note_path.write_text("no fence here\njust text\n", encoding="utf-8")

    rc = cli.main(["remind", "--site-id", "f1", "--url", url, "--title", "T"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "error:" in err
    assert "repair it by hand" in err


def test_remind_against_a_non_utf8_existing_note_surfaces_as_clean_exit(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A re-remind against a non-UTF-8 existing note reports, not tracebacks."""
    url = "https://e.example.com/a"
    feeds_dir = vault_path() / "Feeds"
    feeds_dir.mkdir(parents=True, exist_ok=True)
    note_path = feeds_dir / f"{url_slug(str(canonical_url(url)))}.md"
    note_path.write_bytes(b"---\ntitle: \xff\xfe not utf-8\n---\nbody\n")

    rc = cli.main(["remind", "--site-id", "f1", "--url", url, "--title", "T"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "error:" in err
    assert "repair it by hand" in err


def test_remind_writes_then_records_atomically(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    events: list[str] = []
    real_write = cli.write_feed_note
    real_record = cli.record

    def spy_write(*a: Any, **k: Any) -> dict[str, object]:
        events.append("write")
        return real_write(*a, **k)

    def spy_record(
        conn: sqlite3.Connection,
        url: CanonicalUrl,
        site_id: str,
        title: str | None,
        kept: int | None,
    ) -> None:
        events.append("record")
        real_record(conn, url, site_id, title, kept)

    monkeypatch.setattr(cli, "write_feed_note", spy_write)
    monkeypatch.setattr(cli, "record", spy_record)

    url = "https://e.example.com/a"
    rc = cli.main(
        [
            "remind",
            "--site-id",
            "f1",
            "--url",
            url,
            "--title",
            "T",
            "--summary",
            "N",
            "--today",
            "2026-07-19",
        ]
    )
    assert rc == 0
    assert events == ["write", "record"]  # vault write first, seen record second
    out = _out(capsys)
    assert out == {
        "slug": url_slug(str(canonical_url(url))),
        "url": url,
        "kept": True,
        "status": "created",
    }
    assert _feed_note_fm(url)["feed_kind"] == "article"  # the article path
    with contextlib.closing(open_db(db_path())) as conn:
        assert is_seen(conn, canonical_url(url))


def test_remind_writes_wall_and_summary(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The --wall flag marks the note behind a login/paywall; --summary lands as
    # the note's summary. Both are new to the vault sink.
    url = "https://e.example.com/walled"
    rc = cli.main(
        [
            "remind",
            "--site-id",
            "f1",
            "--url",
            url,
            "--title",
            "T",
            "--summary",
            "gist",
            "--wall",
            "--today",
            "2026-07-19",
        ]
    )
    assert rc == 0
    fm = _feed_note_fm(url)
    assert fm["wall"] is True
    assert fm["summary"] == "gist"


def test_remind_does_not_record_when_write_fails(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> dict[str, object]:
        raise VaultError("slug collision")

    monkeypatch.setattr(cli, "write_feed_note", boom)
    rc = cli.main(["remind", "--site-id", "f1", "--url", "https://e.example.com/a", "--title", "T"])
    assert rc == 1
    # The write failed, so the entry must stay unseen and retry next run.
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url("https://e.example.com/a"))
        assert count(conn) == 0


def test_remind_reports_a_vault_it_could_not_lock_and_records_nothing(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A K-Boat run holds the vault past the wait: the note is not written, so
    # the entry stays unseen and the next run retries it.
    monkeypatch.setattr(kboat.lock, "DEFAULT_WAIT_S", 0.1)
    with vault_lock(state_dir / "vault"):
        rc = cli.main(
            ["remind", "--site-id", "f1", "--url", "https://e.example.com/a", "--title", "T"]
        )
    assert rc == 1
    captured = capsys.readouterr()
    assert "error: vault is locked" in captured.err
    # A `locked` marker on stdout, because this is the one write failure that does
    # not recur: the run skill has to tell it from a refused write or a disk error
    # so it leaves this entry for the next run instead of stopping the whole pass.
    assert json.loads(captured.out)["status"] == "locked"
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url("https://e.example.com/a"))


def _repeat_a_key(url: str) -> Path:
    """Put a feed note at ``url``'s slug that names ``shelved`` on two lines."""
    cu = canonical_url(url)
    feeds = vault_path() / "Feeds"
    feeds.mkdir(parents=True, exist_ok=True)
    note = feeds / f"{url_slug(str(cu))}.md"
    note.write_text(
        f"---\ntype: feed\ntitle: T\nurl: {cu}\n"
        "read: false\nshelved: true\nshelved: false\ndismissed: false\nwall: false\n"
        "feed_kind: article\nsite_id: f1\nsummary:\nadded_date: 2026-07-01\n---\n",
        encoding="utf-8",
    )
    return note


def test_remind_reports_a_note_naming_a_key_twice_and_records_nothing(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The note is left for a human to say which line they meant, so it is not
    # written and the entry stays unseen. A `repeated_key` record on stdout, like
    # `locked`, because it concerns this one note: the run skill carries on past it.
    url = "https://e.example.com/a"
    note = _repeat_a_key(url)
    before = note.read_bytes()

    rc = cli.main(["remind", "--site-id", "f1", "--url", url, "--title", "T"])

    assert rc == 1
    captured = capsys.readouterr()
    slug = url_slug(str(canonical_url(url)))
    assert json.loads(captured.out) == {
        "status": "repeated_key",
        "slug": slug,
        "path": f"Feeds/{slug}.md",
        "keys": ["shelved"],
    }
    assert "error:" in captured.err
    assert note.read_bytes() == before
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url(url))


def test_remind_reports_a_vault_that_does_not_exist_and_records_nothing(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A misconfigured `OBSIDIAN_VAULT_PATH` is reported, not provisioned: a note
    # written into a directory Obsidian does not read is a lost note that looks
    # filed. never-lost then carries the entry — nothing is recorded seen.
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(state_dir / "typo-vault"))
    rc = cli.main(["remind", "--site-id", "f1", "--url", "https://e.example.com/a", "--title", "T"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert not (state_dir / "typo-vault").exists()
    # And no `locked` marker: this failure recurs, so a run skill must stop rather
    # than carry on the way it does past a locked vault.
    assert captured.out == ""
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url("https://e.example.com/a"))


def test_mark_seen_records_drop(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(
        ["mark-seen", "--site-id", "f1", "--url", "https://e.example.com/a", "--title", "T"]
    )
    assert rc == 0
    out = _out(capsys)
    assert out == {"url": "https://e.example.com/a", "kept": False}
    with contextlib.closing(open_db(db_path())) as conn:
        assert is_seen(conn, canonical_url("https://e.example.com/a"))
        row = conn.execute(
            "SELECT kept FROM seen WHERE canonical_url = ?", ("https://e.example.com/a",)
        ).fetchone()
        assert row[0] == 0


def _stdin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> None:
    """Feed ``data`` to the CLI as its stdin bytes."""
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


def test_mark_seen_takes_its_title_from_stdin(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A title a command-text check would deny reaches the record unchanged."""
    title = "Secure your repository with gh secure"
    _stdin(monkeypatch, json.dumps({"title": title}).encode())
    rc = cli.main(
        ["mark-seen", "--site-id", "f1", "--url", "https://e.example.com/a", "--fields-stdin"]
    )
    assert rc == 0
    assert _out(capsys) == {"url": "https://e.example.com/a", "kept": False}
    with contextlib.closing(open_db(db_path())) as conn:
        row = conn.execute(
            "SELECT title FROM seen WHERE canonical_url = ?", ("https://e.example.com/a",)
        ).fetchone()
    assert row[0] == title


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"\xff", id="not-utf8"),
        pytest.param(b"{", id="not-json"),
        pytest.param(b'["T"]', id="not-an-object"),
        pytest.param(b"{}", id="no-title"),
        pytest.param(b'{"title": 1}', id="title-not-text"),
        pytest.param(b'{"title": "T", "summary": null}', id="summary-not-text"),
        pytest.param(b'{"title": "T", "titel": "T"}', id="unknown-key"),
    ],
)
def test_unusable_stdin_fields_surface_as_clean_exit_and_record_nothing(
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    data: bytes,
) -> None:
    _stdin(monkeypatch, data)
    rc = cli.main(
        ["remind", "--site-id", "f1", "--url", "https://e.example.com/c", "--fields-stdin"]
    )
    assert rc == 1
    assert "error: stdin" in capsys.readouterr().err
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url("https://e.example.com/c"))


@pytest.mark.parametrize(
    "flags",
    [
        pytest.param(["--title", "T"], id="title"),
        pytest.param(["--summary", "S"], id="summary"),
    ],
)
def test_fields_stdin_refuses_a_text_flag_beside_it(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    """Text given both ways is a usage error, not one source quietly winning."""
    _stdin(monkeypatch, b'{"title": "T"}')
    with pytest.raises(SystemExit) as exc:
        cli.main(
            [
                "remind",
                "--site-id",
                "f1",
                "--url",
                "https://e.example.com/d",
                "--fields-stdin",
                *flags,
            ]
        )
    assert exc.value.code == 2
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url("https://e.example.com/d"))


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["remind", "--site-id", "f1"], id="remind"),
        pytest.param(["mark-seen", "--site-id", "f1"], id="mark-seen"),
        pytest.param(["forum-remind", "--site-id", "f1", "--topic-id", "1"], id="forum-remind"),
        pytest.param(
            ["forum-mark-seen", "--site-id", "f1", "--topic-id", "1"], id="forum-mark-seen"
        ),
    ],
)
def test_a_recording_command_without_its_title_is_a_usage_error(
    state_dir: Path, argv: list[str]
) -> None:
    """With neither --title nor --fields-stdin, nothing falls back to recording the entry."""
    with pytest.raises(SystemExit) as exc:
        cli.main([*argv, "--url", "https://e.example.com/e"])
    assert exc.value.code == 2
    with contextlib.closing(open_db(db_path())) as conn:
        assert not is_seen(conn, canonical_url("https://e.example.com/e"))


def test_remind_takes_its_title_and_summary_from_stdin(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://e.example.com/b"
    fields = {"title": "Ship it with gh release", "summary": "how gh release works"}
    _stdin(monkeypatch, json.dumps(fields).encode())
    rc = cli.main(
        ["remind", "--site-id", "f1", "--url", url, "--fields-stdin", "--today", "2026-12-11"]
    )
    assert rc == 0
    fm = _feed_note_fm(url)
    assert fm["title"] == fields["title"]
    assert fm["summary"] == fields["summary"]


# --- heal-site ------------------------------------------------------------


def test_heal_site_snapshots_exactly_the_new_pattern_matches(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/old/[^/]+/?$",
        ),
    )

    new_pattern = r"^/posts/[^/]+/?$"
    healed = [
        _entry("https://e.example.com/posts/a", kind="scrape"),
        _entry("https://e.example.com/posts/b", kind="scrape"),
    ]
    captured: dict[str, object] = {}

    def fake_fetch_entries(site: SiteConfig, *, client: object) -> list[Entry]:
        # The re-scrape sees the NEW pattern (applied via in-memory replace)
        # even though config is written last.
        captured["pattern"] = site.article_url_pattern
        return healed

    monkeypatch.setattr(cli, "fetch_entries", fake_fetch_entries)

    rc = cli.main(["heal-site", "--site-id", "s1", "--pattern", new_pattern])
    assert rc == 0
    assert captured["pattern"] == new_pattern
    out = _out(capsys)
    assert out == {
        "site_id": "s1",
        "pattern": new_pattern,
        "snapshotted": 2,
    }
    # The pattern was rewritten in config...
    assert load_sites(sites_path())[0].article_url_pattern == new_pattern
    # ...and the snapshot set is EXACTLY the fetched matches, nothing more.
    with contextlib.closing(open_db(db_path())) as conn:
        rows = {r[0] for r in conn.execute("SELECT canonical_url FROM seen")}
    assert rows == {"https://e.example.com/posts/a", "https://e.example.com/posts/b"}


def test_resnapshot_site_uses_the_stored_pattern_and_writes_no_config(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The re-snapshot case a repointed site needs: the stored pattern is re-scraped
    # and its matches marked seen, with sites.toml left byte-identical — so the caller
    # never reads the pattern out and hands it back through JSON and a shell.
    _no_client(monkeypatch)
    stored = r"^/posts/\d{4}/[^/]+/?$"
    # Hand-authored, not written through add_site: sites.toml is user-authored config
    # this path edits by hand. The pattern is a TOML *literal* string, which
    # update_pattern would rewrite as a basic string with doubled backslashes even
    # when handed back the same value — so byte-identity here can actually fail.
    sites_path().write_text(
        "# my blog\n"
        "[[site]]\n"
        'id = "s1"\n'
        'name = "Scrape"\n'
        'index_url = "https://new.example.com/blog"\n'
        rf"article_url_pattern = '{stored}'" + "\n",
        encoding="utf-8",
    )
    before = sites_path().read_bytes()
    captured: dict[str, object] = {}

    def fake_fetch_entries(site: SiteConfig, *, client: object) -> list[Entry]:
        captured["pattern"] = site.article_url_pattern
        return [_entry("https://new.example.com/posts/2024/a", kind="scrape")]

    monkeypatch.setattr(cli, "fetch_entries", fake_fetch_entries)

    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 0
    assert captured["pattern"] == stored
    assert _out(capsys) == {"site_id": "s1", "pattern": stored, "snapshotted": 1}
    assert sites_path().read_bytes() == before
    with contextlib.closing(open_db(db_path())) as conn:
        rows = {r[0] for r in conn.execute("SELECT canonical_url FROM seen")}
    assert rows == {"https://new.example.com/posts/2024/a"}


def test_resnapshot_site_snapshotted_counts_matches_not_new_rows(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # `snapshotted` is the re-scrape's match count, not the rows it inserted — the
    # emitted contract heal-site shares, which kboat-feed-run reports as "how many URLs
    # were re-snapshotted". The re-snapshot case is where the two diverge, since a repeat
    # run matches only already-seen URLs — so heal twice and require the count to hold.
    # Reporting inserted rows instead would make a 0 mean "all already seen" where the
    # reader is told it means nothing matched.
    _no_client(monkeypatch)
    stored = r"^/posts/[^/]+/?$"
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=stored,
        ),
    )
    monkeypatch.setattr(
        cli,
        "fetch_entries",
        lambda *a, **k: [
            _entry("https://e.example.com/posts/a", kind="scrape"),
            _entry("https://e.example.com/posts/b", kind="scrape"),
        ],
    )

    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 0
    assert _out(capsys)["snapshotted"] == 2
    # Second run: both URLs are already in the store, so no row is inserted.
    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 0
    assert _out(capsys)["snapshotted"] == 2


def test_heal_site_requires_a_pattern(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # heal-site rewrites config and resnapshot-site does not, and both mark every match
    # seen with kept=NULL that nothing un-sees. Which one runs must never be decided by
    # an argument left off, so omitting --pattern is argparse's exit 2, not a re-snapshot.
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
        ),
    )
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched"))

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["heal-site", "--site-id", "s1"])
    assert excinfo.value.code == 2


def test_resnapshot_site_rejects_an_uncompilable_stored_pattern(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # With no --pattern there is no update_pattern to reject the regex later, so the
    # validate call before the fetch is the only guard on the stored one — and the row
    # can carry an uncompilable pattern, since load_sites checks shape and not syntax
    # and sites.toml is hand-edited. Without the guard this reaches scrape.py's
    # re.compile and raises a bare re.error, which main does not catch.
    _no_client(monkeypatch)
    sites_path().write_text(
        "[[site]]\n"
        'id = "s1"\n'
        'name = "Scrape"\n'
        'index_url = "https://e.example.com/blog"\n'
        "article_url_pattern = '/a('\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched before check"))

    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 1
    assert "not a valid regex" in capsys.readouterr().err


def test_heal_site_fetch_failure_leaves_config_and_seen_untouched(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The flood guard: if the re-scrape fails, config must NOT
    # be left carrying the new pattern with no snapshot under it. Snapshot-first /
    # config-last makes a fetch failure a clean no-op modulo the still-broken
    # pattern (which simply re-triggers heal next run).
    _no_client(monkeypatch)
    old_pattern = r"^/old/[^/]+/?$"
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=old_pattern,
        ),
    )

    def boom(site: SiteConfig, *, client: object) -> list[Entry]:
        raise FetchError("https://e.example.com/blog")

    monkeypatch.setattr(cli, "fetch_entries", boom)

    rc = cli.main(["heal-site", "--site-id", "s1", "--pattern", r"^/posts/[^/]+/?$"])
    assert rc == 1
    assert "error:" in capsys.readouterr().err
    # Config still on the OLD pattern; no back-catalog snapshotted.
    assert load_sites(sites_path())[0].article_url_pattern == old_pattern
    with contextlib.closing(open_db(db_path())) as conn:
        assert count(conn) == 0


def test_heal_site_rejects_an_uncompilable_pattern_before_fetching(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pattern the self-heal picked but cannot compile fails before any side effect.

    The re-scrape would raise a raw ``re.error`` (a traceback, not the CLI's
    ``error: …`` contract), and `update_pattern` refuses it at the end anyway — so
    the check belongs up front, where the skill's "non-zero exit means the re-scrape
    failed before the config write" reading still holds.
    """
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
        ),
    )
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched before check"))

    assert cli.main(["heal-site", "--site-id", "s1", "--pattern", "/a("]) == 1
    assert "not a valid regex" in capsys.readouterr().err
    assert load_sites(sites_path())[0].article_url_pattern == r"^/posts/[^/]+/?$"


def test_heal_site_rejects_feed_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Healing a feed site is meaningless and would corrupt the exactly-one
    # invariant; reject before any fetch/snapshot side effect.
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="f1", name="Feed", feed_url="https://e.example.com/f.xml"))
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched a feed site"))

    assert cli.main(["heal-site", "--site-id", "f1", "--pattern", "^/x/"]) == 1
    err = capsys.readouterr().err
    assert "scrape sites only" in err
    assert "heal-site" in err  # the message names the command that refused


def test_heal_site_unknown_id_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_site(sites_path(), SiteConfig(id="s1", name="S", feed_url="https://e.example.com/f.xml"))
    assert cli.main(["heal-site", "--site-id", "nope", "--pattern", "^/x/"]) == 1
    assert "error:" in capsys.readouterr().err


def test_heal_site_refuses_disabled_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A disabled site is inert: heal-site must refuse before any fetch, so a disabled
    # requires_browser site can't slip past the (disabled-ignoring) gate into a raw
    # ModuleNotFoundError. Enable it first.
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="S",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/old/[^/]+/?$",
        ),
    )
    assert cli.main(["disable-site", "--site-id", "s1"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("healed a disabled site"))

    assert cli.main(["heal-site", "--site-id", "s1", "--pattern", r"^/posts/[^/]+/?$"]) == 1
    err = capsys.readouterr().err
    assert "enabled sites only" in err
    assert "heal-site" in err  # the message names the command that refused


# resnapshot-site is the second caller of ``_scrape_site_for``, so it needs its own
# refusal cases: pinning them only through heal-site leaves the guard droppable here,
# where the disabled arm would burn a site the user deliberately paused and the kind arm
# would reach a bare AssertionError that ``main`` does not catch.


def test_resnapshot_site_refuses_disabled_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="S",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
        ),
    )
    assert cli.main(["disable-site", "--site-id", "s1"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(
        cli, "fetch_entries", lambda *a, **k: pytest.fail("re-scraped a paused site")
    )

    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 1
    err = capsys.readouterr().err
    assert "enabled sites only" in err
    assert "resnapshot-site" in err  # the message names the command that refused


def test_resnapshot_site_rejects_feed_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="f1", name="Feed", feed_url="https://e.example.com/f.xml"))
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched a feed site"))

    assert cli.main(["resnapshot-site", "--site-id", "f1"]) == 1
    err = capsys.readouterr().err
    assert "scrape sites only" in err
    assert "resnapshot-site" in err


def test_resnapshot_site_rejects_forum_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A forum row is what separates a correct kind guard from a narrowed one: a feed row
    # trips the `article_url_pattern is not None` assert behind the guard either way, so
    # it cannot tell `!= "scrape"` from `== "feed"`. Under the narrowed form a forum id
    # reaches that assert and exits with a bare AssertionError traceback, which main does
    # not catch -- the one failure the refusal block exists to prevent.
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="d1", name="Forum", forum_url="https://d.example.com"))
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched a forum site"))

    assert cli.main(["resnapshot-site", "--site-id", "d1"]) == 1
    err = capsys.readouterr().err
    assert "scrape sites only" in err
    assert "resnapshot-site" in err


def test_resnapshot_site_requires_a_site_id(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The sibling of test_heal_site_requires_a_pattern, and the silent half of the
    # pair: _select_sites(None) returns the whole registry, so a lapsed
    # required=True would take rows[0] and re-snapshot an arbitrary site at exit 0,
    # marking its live index seen with kept=NULL that nothing un-sees.
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
        ),
    )
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("re-scraped"))

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["resnapshot-site"])
    assert excinfo.value.code == 2


def test_resnapshot_site_takes_no_pattern(state_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The other side of test_heal_site_requires_a_pattern. Giving this command a
    # --pattern would put the destructive scope back on an argument the caller may
    # omit -- worse than the form that was rejected, since it writes no config and so
    # leaves no record of which pattern burned what.
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="Scrape",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
        ),
    )
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("re-scraped"))

    with pytest.raises(SystemExit) as excinfo:
        cli.main(["resnapshot-site", "--site-id", "s1", "--pattern", "^/x/"])
    assert excinfo.value.code == 2


def test_resnapshot_site_gate_fires_before_any_fetch(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The gate lives in the shared _rescrape_and_snapshot, so this covers heal-site too.
    # Without it, browser.get_browser's bare import raises ModuleNotFoundError, which
    # main does not catch — the operator gets a traceback instead of the install command.
    monkeypatch.setattr(browser, "_playwright_installed", lambda: False)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="JS",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
            requires_browser=True,
        ),
    )
    monkeypatch.setattr(cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched"))

    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 1
    assert "uv sync --extra browser" in capsys.readouterr().err


def test_resnapshot_site_unknown_id_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    add_site(sites_path(), SiteConfig(id="s1", name="S", feed_url="https://e.example.com/f.xml"))
    assert cli.main(["resnapshot-site", "--site-id", "nope"]) == 1
    assert "error:" in capsys.readouterr().err


# --- browser opt-in path (gate + teardown) --------------------------------


def test_new_entries_gate_fires_before_any_fetch(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A flagged site with Playwright missing must fail at the startup gate
    # BEFORE any gather, with the install command — not a mid-run ModuleNotFoundError.
    add_site(
        sites_path(),
        SiteConfig(
            id="js", name="JS", feed_url="https://e.example.com/f.xml", requires_browser=True
        ),
    )
    monkeypatch.setattr(browser, "_playwright_installed", lambda: False)
    monkeypatch.setattr(cli, "fetch_site", lambda *a, **k: pytest.fail("fetched before the gate"))

    rc = cli.main(["new-entries"])
    assert rc == 1
    assert "uv sync --extra browser" in capsys.readouterr().err


def test_add_site_requires_browser_missing_playwright_fails_before_snapshot(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # add-site writes config last, so the on-disk gate can't see the new site; the
    # in-memory require_playwright_for must fail before the snapshot fetch.
    monkeypatch.setattr(browser, "_playwright_installed", lambda: False)
    monkeypatch.setattr(
        cli, "fetch_entries", lambda *a, **k: pytest.fail("fetched before the gate")
    )

    rc = cli.main(
        [
            "add-site",
            "--id",
            "js",
            "--name",
            "JS",
            "--feed-url",
            "https://e/f.xml",
            "--requires-browser",
        ]
    )
    assert rc == 1
    assert "uv sync --extra browser" in capsys.readouterr().err
    assert not sites_path().exists()  # no config written on a gate failure


def test_heal_site_closes_browser_even_on_error(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # F2: heal-site re-scrapes, so it must tear down a lazily-launched browser in its
    # finally even when the re-scrape errors (it was previously omitted entirely).
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="S",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/old/[^/]+/?$",
            requires_browser=True,
        ),
    )

    def boom(site: SiteConfig, *, client: object) -> list[Entry]:
        raise BrowserFetchError("render failed")

    closed: list[bool] = []
    monkeypatch.setattr(cli, "fetch_entries", boom)
    monkeypatch.setattr(cli, "close_browser", lambda: closed.append(True))

    rc = cli.main(["heal-site", "--site-id", "s1", "--pattern", r"^/posts/[^/]+/?$"])
    assert rc == 1
    assert closed == [True]  # torn down despite the BrowserFetchError
    assert "error:" in capsys.readouterr().err


def test_resnapshot_site_closes_browser_even_on_error(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The other half of ARCHITECTURE's browser-command invariant, and the sibling of
    # the gate test above. The teardown lives in the shared _rescrape_and_snapshot, so
    # moving it into cmd_heal_site's own finally would leave heal-site's test green and
    # leak a lazily-launched Chromium out of every failed re-snapshot.
    _no_client(monkeypatch)
    add_site(
        sites_path(),
        SiteConfig(
            id="s1",
            name="S",
            index_url="https://e.example.com/blog",
            article_url_pattern=r"^/posts/[^/]+/?$",
            requires_browser=True,
        ),
    )

    def boom(site: SiteConfig, *, client: object) -> list[Entry]:
        raise BrowserFetchError("render failed")

    closed: list[bool] = []
    monkeypatch.setattr(cli, "fetch_entries", boom)
    monkeypatch.setattr(cli, "close_browser", lambda: closed.append(True))

    assert cli.main(["resnapshot-site", "--site-id", "s1"]) == 1
    assert closed == [True]
    assert "error:" in capsys.readouterr().err


def test_new_entries_closes_browser_in_finally(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The teardown is unconditional: even a plain httpx run closes the (never-launched)
    # browser, so a lazily-launched one can never leak.
    _no_client(monkeypatch)
    add_site(sites_path(), SiteConfig(id="a", name="A", feed_url="https://a.example.com/f.xml"))
    monkeypatch.setattr(
        cli,
        "fetch_site",
        lambda *a, **k: FetchOutcome(entries=[], error=None),
    )
    closed: list[bool] = []
    monkeypatch.setattr(cli, "close_browser", lambda: closed.append(True))

    assert cli.main(["new-entries"]) == 0
    assert closed == [True]


# --- dispatch root --------------------------------------------------------


def test_no_subcommand_errors() -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main([])
    assert excinfo.value.code == 2  # argparse: required subcommand missing


@pytest.mark.parametrize("command", ["remind", "forum-remind"])
def test_the_today_hook_stamps_a_date_the_note_can_hold(
    command: str, state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `--today` is stamped into a Feeds/ note verbatim, so it goes through the
    # same validation as every other CLI reaching that writer. `20260719` is a
    # date `fromisoformat` reads and a vault date property is not, so it lands
    # canonicalised rather than as itself.
    url = f"https://e.example.com/canon-{command}"
    assert cli.main([command, *_remind_args(command), "--url", url, "--today", "20260719"]) == 0
    capsys.readouterr()
    assert _feed_note_fm(url)["added_date"] == "2026-07-19"


@pytest.mark.parametrize("command", ["remind", "forum-remind"])
def test_the_today_hook_refuses_what_is_no_date(
    command: str, state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # And a value that is no date at all fails at parse time — with a vault to
    # write into, so what stops the run is the flag rather than the sandbox.
    with pytest.raises(SystemExit) as excinfo:
        cli.main([command, *_remind_args(command), "--url", "https://e.x/a", "--today", "soon"])
    assert excinfo.value.code == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err


# =============================================================================
# Forum subcommands
# =============================================================================

FORUM_URL = "https://forum.example.com"
FORUM_SITE_ID = "ef"


def _forum_site(*, site_id: str = FORUM_SITE_ID) -> SiteConfig:
    return SiteConfig(id=site_id, name="Example Forum", forum_url=FORUM_URL)


def _add_forum_site(*, site_id: str = FORUM_SITE_ID) -> SiteConfig:
    """Add a forum site to sites.toml; returns the config object."""
    site = _forum_site(site_id=site_id)
    add_site(sites_path(), site)
    return site


# --- add-forum ---------------------------------------------------------------


def test_add_forum_writes_config_no_snapshot(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """add-forum writes config only; no seen-store rows (no back-catalog snapshot)."""
    rc = cli.main(
        ["add-forum", "--id", FORUM_SITE_ID, "--name", "Example Forum", "--forum-url", FORUM_URL]
    )
    assert rc == 0
    out = _out(capsys)
    assert out == {"site_id": FORUM_SITE_ID, "kind": "forum", "forum_url": FORUM_URL}

    # Config written.
    sites = load_sites(sites_path())
    assert len(sites) == 1
    assert sites[0].id == FORUM_SITE_ID
    assert sites[0].kind == "forum"
    assert sites[0].forum_url == FORUM_URL

    # No seen-store rows (admission is per-poll, not at registration).
    with contextlib.closing(open_db(db_path())) as conn:
        assert count(conn) == 0


def test_add_forum_with_tuning_flags(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """add-forum persists per-site tuning overrides."""
    rc = cli.main(
        [
            "add-forum",
            "--id",
            FORUM_SITE_ID,
            "--name",
            "Example Forum",
            "--forum-url",
            FORUM_URL,
            "--like-threshold",
            "4",
            "--interest-like-threshold",
            "2",
            "--daily-watch-count",
            "5",
            "--weekly-watch-count",
            "10",
            "--poll-offsets-days",
            "0",
            "3",
            "14",
        ]
    )
    assert rc == 0
    sites = load_sites(sites_path())
    s = sites[0]
    assert s.like_threshold == 4
    assert s.interest_like_threshold == 2
    assert s.daily_watch_count == 5
    assert s.weekly_watch_count == 10
    assert s.poll_offsets_days == (0, 3, 14)


def test_add_forum_duplicate_id_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """add-forum rejects a duplicate site id."""
    cli.main(["add-forum", "--id", FORUM_SITE_ID, "--name", "F", "--forum-url", FORUM_URL])
    capsys.readouterr()
    rc = cli.main(["add-forum", "--id", FORUM_SITE_ID, "--name", "F2", "--forum-url", FORUM_URL])
    assert rc == 1
    assert "error:" in capsys.readouterr().err


def test_add_forum_reserved_id_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """add-forum rejects the query gather's reserved id (``add_site``'s ``SiteConfigError``)."""
    rc = cli.main(["add-forum", "--id", cli.QUERY_SITE_ID, "--name", "F", "--forum-url", FORUM_URL])
    assert rc == 1
    assert "reserved" in capsys.readouterr().err


# --- forum-new ---------------------------------------------------------------


def _fake_admit_result(
    *,
    candidates: list[RuleACandidate] | None = None,
    error: str | None = None,
    all_feeds_failed: bool = False,
    zero_links: bool = False,
) -> AdmitResult:
    return AdmitResult(
        candidates=candidates or [],
        error=error,
        all_feeds_failed=all_feeds_failed,
        zero_links=zero_links,
    )


def _fake_gather_result(
    *,
    candidates: list[RuleBCandidate] | None = None,
    polled: list[PolledTopic] | None = None,
    error: str | None = None,
    unexpected: bool = False,
) -> GatherForumResult:
    return GatherForumResult(
        candidates=candidates or [],
        polled_topics=polled or [],
        error=error,
        unexpected=unexpected,
    )


def _fetching[R](result: R, *, fetches: int) -> Callable[..., R]:
    """A fake admission or gather that made ``fetches`` Discourse requests."""

    def fake(conn: object, site: SiteConfig, *, client: object, now: int, tally: FetchTally) -> R:
        tally.count += fetches
        return result

    return fake


def _rule_a(topic_id: int, *, site_id: str = FORUM_SITE_ID) -> RuleACandidate:
    return RuleACandidate(
        topic_id=topic_id,
        topic_url=f"{FORUM_URL}/t/topic-{topic_id}/{topic_id}",
        title=f"Topic {topic_id}",
        op_text=f"OP text for {topic_id}",
    )


def _rule_b(topic_id: int, *, site_id: str = FORUM_SITE_ID) -> RuleBCandidate:
    return RuleBCandidate(
        topic_id=topic_id,
        topic_url=f"{FORUM_URL}/t/topic-{topic_id}/{topic_id}",
        title=f"Topic {topic_id}",
        trigger_posts=[
            TriggerPost(post_id=topic_id * 10, post_number=2, like_count=8, text="Nice post")
        ],
        effective_threshold=6,
    )


def test_forum_new_emits_topics_and_polls(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-new emits both Rule-A and Rule-B candidates, plus polls worklist."""
    _no_client(monkeypatch)
    _add_forum_site()

    rule_a_cand = _rule_a(101)
    rule_b_cand = _rule_b(201)
    polled = [PolledTopic(topic_id=201, like_count=15)]

    monkeypatch.setattr(
        cli, "admit_from_feeds", _fetching(_fake_admit_result(candidates=[rule_a_cand]), fetches=3)
    )
    monkeypatch.setattr(
        cli,
        "gather_forum",
        _fetching(_fake_gather_result(candidates=[rule_b_cand], polled=polled), fetches=1),
    )

    rc = cli.main(["forum-new"])
    assert rc == 0
    out = _out(capsys)

    # discourse_fetches counts both paths' requests (3 RSS + 1 JSON).
    assert out["discourse_fetches"] == 4

    topics = out["topics"]
    rules = {t["rule"] for t in topics}
    assert "A" in rules
    assert "B" in rules

    # Rule-A entry shape.
    a_entry = next(t for t in topics if t["rule"] == "A")
    assert a_entry["site_id"] == FORUM_SITE_ID
    assert a_entry["topic_id"] == 101
    assert a_entry["op_text"] == "OP text for 101"

    # Rule-B entry shape.
    b_entry = next(t for t in topics if t["rule"] == "B")
    assert b_entry["site_id"] == FORUM_SITE_ID
    assert b_entry["topic_id"] == 201
    assert b_entry["effective_threshold"] == 6
    assert len(b_entry["trigger_posts"]) == 1
    assert b_entry["trigger_posts"][0]["post_id"] == 2010

    # Polls worklist: topic 201 has exactly one candidate, which survived the cap.
    assert out["polls"] == [{"site_id": FORUM_SITE_ID, "topic_id": 201, "like_count": 15}]

    # Site status. A reachable gather (the fake's all_feeds_failed defaults False)
    # resets the site-health counter, so consecutive_failures is 0 / not persistent.
    assert out["sites"] == [
        {
            "site_id": FORUM_SITE_ID,
            "zero_links": False,
            "error": None,
            "unexpected_error": False,
            "consecutive_failures": 0,
            "persistent": False,
        }
    ]


def test_forum_new_skips_disabled_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A paused forum is never admitted and is absent from the status, as with new-entries."""
    _no_client(monkeypatch)
    _add_forum_site()  # id "ef"
    _add_forum_site(site_id="off")
    assert cli.main(["disable-site", "--site-id", "off"]) == 0
    capsys.readouterr()

    admitted_ids: list[str] = []

    def fake_admit(
        conn: object, site: SiteConfig, *, client: object, now: int, tally: FetchTally
    ) -> AdmitResult:
        admitted_ids.append(site.id)
        return _fake_admit_result()

    monkeypatch.setattr(cli, "admit_from_feeds", fake_admit)
    monkeypatch.setattr(
        cli, "gather_forum", lambda conn, site, *, client, now, tally: _fake_gather_result()
    )

    assert cli.main(["forum-new"]) == 0
    out = _out(capsys)
    assert admitted_ids == [FORUM_SITE_ID]  # the disabled forum is never gathered
    assert [s["site_id"] for s in out["sites"]] == [FORUM_SITE_ID]  # nor in the status


def test_forum_new_sums_discourse_fetches_across_sites(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """discourse_fetches accumulates across every forum site, not reset per-site."""
    _no_client(monkeypatch)
    _add_forum_site()  # id "ef"
    _add_forum_site(site_id="ef2")

    monkeypatch.setattr(cli, "admit_from_feeds", _fetching(_fake_admit_result(), fetches=3))

    def gather(
        conn: object, site: SiteConfig, *, client: object, now: int, tally: FetchTally
    ) -> GatherForumResult:
        tally.count += 2 if site.id == "ef2" else 1
        return _fake_gather_result()

    monkeypatch.setattr(cli, "gather_forum", gather)

    rc = cli.main(["forum-new"])
    assert rc == 0
    out = _out(capsys)

    # Both sites processed: ef → admit 3 + gather 1, ef2 → admit 3 + gather 2 ⇒ 9.
    assert {s["site_id"] for s in out["sites"]} == {FORUM_SITE_ID, "ef2"}
    assert out["discourse_fetches"] == 9


def test_forum_new_absorbs_per_site_errors(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-new absorbs errors from admit_from_feeds and gather_forum into site status."""
    _no_client(monkeypatch)
    _add_forum_site()

    monkeypatch.setattr(
        cli,
        "admit_from_feeds",
        lambda conn, site, *, client, now, tally: _fake_admit_result(error="feed fetch failed"),
    )
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda conn, site, *, client, now, tally: _fake_gather_result(error="json fetch failed"),
    )

    rc = cli.main(["forum-new"])
    assert rc == 0
    out = _out(capsys)
    status = out["sites"][0]
    assert status["site_id"] == FORUM_SITE_ID
    # Both errors joined.
    assert "feed fetch failed" in status["error"]
    assert "json fetch failed" in status["error"]
    # Classified fetch failures: absorbed, but not flagged unclassified.
    assert status["unexpected_error"] is False


def test_forum_new_unexpected_site_exception_is_isolated_to_its_site(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unclassified exception escaping a site's gather costs only that site.

    The per-site boundary is the outer net under ``gather_forum``'s per-topic one:
    it catches whatever the pipeline could not, so the sites already gathered
    still reach stdout instead of the whole run's candidates being discarded.
    """
    _no_client(monkeypatch)
    _add_forum_site()  # id "ef" — the raising site
    _add_forum_site(site_id="ef2")

    monkeypatch.setattr(
        cli,
        "admit_from_feeds",
        lambda conn, site, *, client, now, tally: _fake_admit_result(candidates=[_rule_a(101)]),
    )

    def gather(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> GatherForumResult:
        if site.id == FORUM_SITE_ID:
            raise RuntimeError("kaboom")
        return _fake_gather_result(candidates=[_rule_b(201)], polled=[PolledTopic(201, 15)])

    monkeypatch.setattr(cli, "gather_forum", gather)

    rc = cli.main(["forum-new"])
    assert rc == 0
    out = _out(capsys)

    # The surviving site's Rule-B candidate and its poll record both emitted.
    assert any(t["rule"] == "B" and t["site_id"] == "ef2" for t in out["topics"])
    assert out["polls"] == [{"site_id": "ef2", "topic_id": 201, "like_count": 15}]
    # The raising site's own Rule-A candidates survive: admission completed.
    assert any(t["rule"] == "A" and t["site_id"] == FORUM_SITE_ID for t in out["topics"])

    status = {s["site_id"]: s for s in out["sites"]}
    assert "RuntimeError" in status[FORUM_SITE_ID]["error"]
    assert status[FORUM_SITE_ID]["unexpected_error"] is True
    assert status["ef2"]["error"] is None
    assert status["ef2"]["unexpected_error"] is False
    # The gather raised, but admission reported the site reachable, so the
    # site-health streak is not a failure run.
    assert status[FORUM_SITE_ID]["consecutive_failures"] == 0


def test_forum_new_admit_exception_does_not_forfeit_the_rule_b_gather(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each path is guarded on its own: a raising admission still leaves Rule B to run.

    An admission that raised also counts as a failed run for the site-health
    streak — it returned no verdict, so this run cannot claim the site was
    reached, and a site that raises every run should escalate like any other
    chronic failure rather than reset its streak on each one.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    def admit(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> AdmitResult:
        raise ValueError("bad feed payload")

    monkeypatch.setattr(cli, "admit_from_feeds", admit)
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda conn, site, *, client, now, tally: _fake_gather_result(
            candidates=[_rule_b(201)], polled=[PolledTopic(201, 15)]
        ),
    )

    rc = cli.main(["forum-new"])
    assert rc == 0
    out = _out(capsys)

    assert [t["topic_id"] for t in out["topics"]] == [201]
    assert out["polls"] == [{"site_id": FORUM_SITE_ID, "topic_id": 201, "like_count": 15}]
    status = out["sites"][0]
    assert "ValueError" in status["error"]
    assert status["unexpected_error"] is True
    assert status["consecutive_failures"] == 1


def test_forum_new_carries_gather_unexpected_flag(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A per-topic absorption inside ``gather_forum`` reaches ``sites[]`` as a flag.

    The pipeline absorbed the exception itself, so nothing escapes to the
    per-site boundary; the site's status must still say the failure was one the
    run could not classify.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    monkeypatch.setattr(
        cli,
        "admit_from_feeds",
        lambda conn, site, *, client, now, tally: _fake_admit_result(),
    )
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda conn, site, *, client, now, tally: _fake_gather_result(
            error="topic 7: RuntimeError: boom", unexpected=True
        ),
    )

    rc = cli.main(["forum-new"])
    assert rc == 0
    status = _out(capsys)["sites"][0]
    assert status["error"] == "topic 7: RuntimeError: boom"
    assert status["unexpected_error"] is True


@pytest.mark.parametrize("raising_call", ["admit_from_feeds", "gather_forum"])
def test_forum_new_per_site_boundary_does_not_absorb_base_exception(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, raising_call: str
) -> None:
    """Either per-site handler lets a ``BaseException`` through.

    An interrupt is the run's failure, not a site's: absorbing one would let an
    aborted run report itself as a routine gather with one site in error. Both
    handlers are asserted because each was added independently.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    def interrupted(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(
        cli, "admit_from_feeds", lambda conn, site, *, client, now, tally: _fake_admit_result()
    )
    monkeypatch.setattr(
        cli, "gather_forum", lambda conn, site, *, client, now, tally: _fake_gather_result()
    )
    monkeypatch.setattr(cli, raising_call, interrupted)

    with pytest.raises(KeyboardInterrupt):
        cli.main(["forum-new"])


@pytest.mark.parametrize("raising_call", ["admit_from_feeds", "gather_forum"])
def test_forum_new_store_bug_fails_the_run_not_the_site(
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    raising_call: str,
) -> None:
    """A store bug is the run's failure, so neither per-site guard absorbs it.

    ``site_health`` is left intact here on purpose: a breakage scoped to the forum
    tables leaves that write working, so the unguarded write cannot be relied on to
    surface it and the guards must re-raise themselves. Bad SQL is not an environment
    failure, so ``cli.main`` lets it reach a traceback too.
    """
    _no_client(monkeypatch)
    _add_forum_site()
    _add_forum_site(site_id="ef2")

    def broken_forum_table(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("no such column: forum_watch.retired")

    monkeypatch.setattr(
        cli, "admit_from_feeds", lambda conn, site, *, client, now, tally: _fake_admit_result()
    )
    monkeypatch.setattr(
        cli, "gather_forum", lambda conn, site, *, client, now, tally: _fake_gather_result()
    )
    monkeypatch.setattr(cli, raising_call, broken_forum_table)

    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        cli.main(["forum-new"])


def test_forum_new_gather_guard_catches_a_real_due_topics_failure(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The per-site gather guard is reached without stubbing ``gather_forum``.

    With the per-topic absorber in place, a raise from ``due_topics`` is what still
    escapes ``gather_forum`` — the case the outer guard exists for. A *store* error
    there is the run's failure and propagates (covered separately), so the fault
    injected here is the other kind: a bug in the store layer itself. The Rule-A
    candidates survive it.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    monkeypatch.setattr(
        cli, "admit_from_feeds", _fetching(_fake_admit_result(candidates=[_rule_a(101)]), fetches=3)
    )

    def buggy_due_topics(*args: Any, **kwargs: Any) -> Any:
        raise TypeError("offsets must be a tuple, not str")

    monkeypatch.setattr(forum_pipeline.forum_store, "due_topics", buggy_due_topics)

    assert cli.main(["forum-new"]) == 0
    out = _out(capsys)

    assert [t["topic_id"] for t in out["topics"]] == [101], "Rule A is guarded separately"
    assert out["polls"] == []
    assert out["discourse_fetches"] == 3, "only the admission's calls; the gather made none"
    status = out["sites"][0]
    assert "TypeError" in status["error"]
    assert status["unexpected_error"] is True
    assert status["consecutive_failures"] == 0, "the admission reached the site"


def test_forum_new_gather_failure_still_resets_a_running_streak(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A reachable admission resets the streak even when the Rule-B gather fails.

    The counter tracks the admission alone, so a run whose admission reached the
    site clears it however the gather went. Asserted against an already-running
    streak, so a zero means "reached this run" rather than "never touched".
    """
    _no_client(monkeypatch)
    _add_forum_site()

    unreachable = True

    def admit(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> AdmitResult:
        if unreachable:
            return _fake_admit_result(error="every feed failed", all_feeds_failed=True)
        return _fake_admit_result()

    monkeypatch.setattr(cli, "admit_from_feeds", admit)
    monkeypatch.setattr(
        cli, "gather_forum", lambda conn, site, *, client, now, tally: _fake_gather_result()
    )

    # Two unreachable runs build the streak up to 2.
    for expected in (1, 2):
        assert cli.main(["forum-new"]) == 0
        assert _out(capsys)["sites"][0]["consecutive_failures"] == expected

    # Now the feeds answer but the Rule-B gather raises: the streak resets, and
    # the flag says the failure was unclassified.
    unreachable = False

    def gather(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> GatherForumResult:
        raise RuntimeError("gather blew up")

    monkeypatch.setattr(cli, "gather_forum", gather)

    assert cli.main(["forum-new"]) == 0
    status = _out(capsys)["sites"][0]
    assert status["consecutive_failures"] == 0
    assert status["unexpected_error"] is True


def test_forum_new_unreachable_site_and_gather_failure_report_together(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unreachable admission and an unclassified gather failure can co-occur.

    ``due_topics`` reads already-admitted rows, so a site whose feeds are all down
    still polls its topics — which is why a non-zero ``consecutive_failures``
    alongside ``unexpected_error`` does *not* mean the admission was the one that
    raised. The run summary must not attribute it on that basis.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    monkeypatch.setattr(
        cli,
        "admit_from_feeds",
        lambda conn, site, *, client, now, tally: _fake_admit_result(
            error="every feed failed", all_feeds_failed=True
        ),
    )
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda conn, site, *, client, now, tally: _fake_gather_result(
            error="topic 7: RuntimeError: boom", unexpected=True
        ),
    )

    assert cli.main(["forum-new"]) == 0
    status = _out(capsys)["sites"][0]
    assert status["consecutive_failures"] == 1, "the admission reached nothing"
    assert status["unexpected_error"] is True, "but the unclassified failure was the gather's"
    assert "every feed failed" in status["error"]
    assert "topic 7" in status["error"]


def test_forum_new_both_paths_raising_loses_the_whole_site_but_no_other(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """When both per-site guards fire, the site emits nothing and the rest still do.

    The two boundaries are independent, so this is the worst case they allow: one
    site contributes only its error, while every other site's candidates and polls
    reach stdout untouched.
    """
    _no_client(monkeypatch)
    _add_forum_site()  # id "ef" — the site that loses both paths
    _add_forum_site(site_id="ef2")

    def admit(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> AdmitResult:
        if site.id == FORUM_SITE_ID:
            raise RuntimeError("admit blew up")
        return _fake_admit_result(candidates=[_rule_a(101)])

    def gather(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> GatherForumResult:
        if site.id == FORUM_SITE_ID:
            raise ValueError("gather blew up")
        return _fake_gather_result(candidates=[_rule_b(201)], polled=[PolledTopic(201, 15)])

    monkeypatch.setattr(cli, "admit_from_feeds", admit)
    monkeypatch.setattr(cli, "gather_forum", gather)

    assert cli.main(["forum-new"]) == 0
    out = _out(capsys)

    assert {t["site_id"] for t in out["topics"]} == {"ef2"}
    assert out["polls"] == [{"site_id": "ef2", "topic_id": 201, "like_count": 15}]

    status = {s["site_id"]: s for s in out["sites"]}
    assert "RuntimeError" in status[FORUM_SITE_ID]["error"]
    assert "ValueError" in status[FORUM_SITE_ID]["error"]
    assert status[FORUM_SITE_ID]["unexpected_error"] is True
    # The admission returned no verdict, so this counts as a failed run.
    assert status[FORUM_SITE_ID]["consecutive_failures"] == 1
    assert status["ef2"]["error"] is None


def test_forum_new_repeated_admit_exception_escalates_to_persistent(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An admission that raises every run escalates like any unreachable site.

    It returns no reachability verdict, so counting it as a failed run is what
    stops a chronically raising admission from resetting its own streak forever.
    A reachable run then clears it.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    raising = True

    def admit(
        conn: Any, site: SiteConfig, *, client: Any, now: int, tally: FetchTally
    ) -> AdmitResult:
        if raising:
            raise RuntimeError("kaboom")
        return _fake_admit_result()

    monkeypatch.setattr(cli, "admit_from_feeds", admit)
    monkeypatch.setattr(
        cli, "gather_forum", lambda conn, site, *, client, now, tally: _fake_gather_result()
    )

    for expected_count in (1, 2, 3):
        assert cli.main(["forum-new"]) == 0
        status = _out(capsys)["sites"][0]
        assert status["consecutive_failures"] == expected_count
        assert status["persistent"] is (expected_count >= 3)

    raising = False
    assert cli.main(["forum-new"]) == 0
    status = _out(capsys)["sites"][0]
    assert status["consecutive_failures"] == 0
    assert status["persistent"] is False


def test_forum_new_excludes_article_sites(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-new ignores article (feed/scrape) sites."""
    _no_client(monkeypatch)
    # Register an article site and a forum site.
    add_site(
        sites_path(), SiteConfig(id="art", name="Art", feed_url="https://art.example.com/f.xml")
    )
    _add_forum_site()

    gathered_ids: list[str] = []

    def fake_admit(
        conn: sqlite3.Connection,
        site: SiteConfig,
        *,
        client: object,
        now: int,
        tally: FetchTally,
    ) -> AdmitResult:
        gathered_ids.append(site.id)
        return _fake_admit_result()

    monkeypatch.setattr(cli, "admit_from_feeds", fake_admit)
    monkeypatch.setattr(cli, "gather_forum", lambda *a, **k: _fake_gather_result())

    cli.main(["forum-new"])
    # Only the forum site was gathered.
    assert gathered_ids == [FORUM_SITE_ID]


def test_new_entries_excludes_forum_sites(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """new-entries ignores forum sites."""
    _no_client(monkeypatch)
    add_site(
        sites_path(), SiteConfig(id="art", name="Art", feed_url="https://art.example.com/f.xml")
    )
    _add_forum_site()

    gathered_ids: list[str] = []

    def fake_fetch(site: SiteConfig, *, client: object) -> FetchOutcome:
        gathered_ids.append(site.id)
        return FetchOutcome(entries=[], error=None)

    monkeypatch.setattr(cli, "fetch_site", fake_fetch)

    cli.main(["new-entries"])
    # Only the article site was gathered.
    assert gathered_ids == ["art"]


def test_forum_new_cap_safety_withholds_truncated_topic(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A topic whose candidate is truncated by the global cap is excluded from polls.

    Never-lost invariant: do not finalize a topic until all its
    candidates are dispositioned.  With global-cap=1 and two topics (each with
    one candidate), the second topic's candidate is truncated and must not appear
    in polls.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    # Two Rule-B topics; each has exactly one candidate.
    b1 = _rule_b(201)
    b2 = _rule_b(202)
    polled = [PolledTopic(topic_id=201, like_count=10), PolledTopic(topic_id=202, like_count=5)]

    monkeypatch.setattr(cli, "admit_from_feeds", lambda *a, **k: _fake_admit_result())
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda *a, **k: _fake_gather_result(candidates=[b1, b2], polled=polled),
    )

    rc = cli.main(["forum-new", "--global-cap", "1"])
    assert rc == 0
    out = _out(capsys)

    # Only one topic survived the cap.
    assert len(out["topics"]) == 1
    surviving_topic_id = out["topics"][0]["topic_id"]
    # Only the surviving topic is in polls; the truncated one is withheld.
    poll_topic_ids = {p["topic_id"] for p in out["polls"]}
    assert surviving_topic_id in poll_topic_ids
    other_topic_id = 202 if surviving_topic_id == 201 else 201
    assert other_topic_id not in poll_topic_ids


def test_forum_new_cap_safety_includes_zero_candidate_topics(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A short-circuited / no-qualifying-post topic (zero candidates) IS included in polls.

    A topic with zero candidates has before_count == after_count == 0, so it is
    trivially cap-safe.  The cap cannot have truncated it because it never produced
    a candidate to begin with.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    # No candidates; polled topic still in the finalize worklist.
    polled = [PolledTopic(topic_id=999, like_count=3)]

    monkeypatch.setattr(cli, "admit_from_feeds", lambda *a, **k: _fake_admit_result())
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda *a, **k: _fake_gather_result(candidates=[], polled=polled),
    )

    rc = cli.main(["forum-new", "--global-cap", "1"])
    assert rc == 0
    out = _out(capsys)

    # No topics (no candidates).
    assert out["topics"] == []
    # But the zero-candidate topic IS finalize-safe.
    assert out["polls"] == [{"site_id": FORUM_SITE_ID, "topic_id": 999, "like_count": 3}]


def test_forum_new_cap_safety_withholds_topic_split_between_rule_a_and_b(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A single topic yielding BOTH a Rule-A and a Rule-B candidate is withheld from
    polls when the cap truncates either one.

    This is the subtlest branch of the cap-safe predicate: the same ``(site_id,
    topic_id)`` produces two candidate entries (before_count == 2). With
    global-cap=1 the cap falls *between* them, so exactly one survives
    (after_count == 1) and the topic must NOT be finalized — its other candidate
    was never dispositioned, so finalizing would advance the watch past an
    unjudged post (never-lost). It re-polls next run instead.
    """
    _no_client(monkeypatch)
    _add_forum_site()

    # One topic (201) surfaced by BOTH rules in the same run: newly admitted (Rule
    # A) and already due with a qualifying post (Rule B).
    a = _rule_a(201)
    b = _rule_b(201)
    polled = [PolledTopic(topic_id=201, like_count=15)]

    monkeypatch.setattr(
        cli,
        "admit_from_feeds",
        lambda *a_, **k: _fake_admit_result(candidates=[a]),
    )
    monkeypatch.setattr(
        cli,
        "gather_forum",
        lambda *a_, **k: _fake_gather_result(candidates=[b], polled=polled),
    )

    rc = cli.main(["forum-new", "--global-cap", "1"])
    assert rc == 0
    out = _out(capsys)

    # The cap kept exactly one of the topic's two candidates...
    assert len(out["topics"]) == 1
    assert out["topics"][0]["topic_id"] == 201
    # ...so the topic is NOT finalize-safe and must be withheld from polls.
    assert out["polls"] == []


# --- forum-remind ------------------------------------------------------------


def test_forum_remind_writes_then_records(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-remind writes a feed_kind=forum note and records the post seen."""
    _add_forum_site()
    url = f"{FORUM_URL}/t/topic/1234"

    rc = cli.main(
        [
            "forum-remind",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--post-id",
            "5001",
            "--url",
            url,
            "--title",
            "My Topic",
            "--summary",
            "Great post",
            "--today",
            "2026-07-19",
        ]
    )
    assert rc == 0
    out = _out(capsys)
    assert out["kept"] is True
    assert out["post_id"] == 5001
    assert out["slug"] == url_slug(str(canonical_url(url)))
    assert out["status"] == "created"
    assert _feed_note_fm(url)["feed_kind"] == "forum"

    # Post is recorded seen in forum_post_seen; the topic-grain interest verdict
    # is NOT touched (a Rule-B keep carries no --is-op; the two axes are independent).
    with contextlib.closing(open_db(db_path())) as conn:
        from feed_filter.forum_store import is_post_seen, op_interest_kept

        assert is_post_seen(conn, FORUM_SITE_ID, 5001)
        assert op_interest_kept(conn, FORUM_SITE_ID, 1234) is None


def test_forum_remind_reremind_upserts_same_note(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The former open-reminder suppression case: the same topic taken up twice
    (both rules, or a cross-run re-remind as a post crosses the like threshold)
    resolves to one hash-named note. The second keep upserts that SAME note — an
    idempotent update, not a duplicate — and records each disposition."""
    from feed_filter.forum_store import admit_topic, is_post_seen, op_interest_kept

    _add_forum_site()
    url = f"{FORUM_URL}/t/topic/1234"
    with contextlib.closing(open_db(db_path())) as conn:
        admit_topic(conn, FORUM_SITE_ID, 1234, first_seen_at=0)

    # Rule-A keep of the OP.
    rc1 = cli.main(
        [
            "forum-remind",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--url",
            url,
            "--title",
            "My Topic",
            "--is-op",
            "--today",
            "2026-07-19",
        ]
    )
    capsys.readouterr()  # clear the first emit
    # Rule-B keep of a later post in the same topic.
    rc2 = cli.main(
        [
            "forum-remind",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--post-id",
            "5001",
            "--url",
            url,
            "--title",
            "My Topic",
            "--summary",
            "hot",
            "--today",
            "2026-07-19",
        ]
    )
    assert rc1 == 0 and rc2 == 0
    assert _out(capsys)["status"] == "updated"  # the second write updated the note

    # Exactly one note (the same slug), written twice.
    notes = list((vault_path() / "Feeds").glob("*.md"))
    assert [n.name for n in notes] == [f"{url_slug(str(canonical_url(url)))}.md"]
    # Both axes recorded independently.
    with contextlib.closing(open_db(db_path())) as conn:
        assert op_interest_kept(conn, FORUM_SITE_ID, 1234) == 1
        assert is_post_seen(conn, FORUM_SITE_ID, 5001)


def test_forum_remind_rule_a_keep_records_verdict_only(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Rule-A keep is ``--is-op`` with no ``--post-id``: it records the
    topic-grain interest verdict but writes NO post-grain seen, so a later
    Rule-B pass can still re-judge the OP (the two axes are independent).
    """
    from feed_filter.forum_store import admit_topic, is_post_seen, op_interest_kept

    _add_forum_site()
    with contextlib.closing(open_db(db_path())) as conn:
        admit_topic(conn, FORUM_SITE_ID, 1234, first_seen_at=0)

    rc = cli.main(
        [
            "forum-remind",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--url",
            f"{FORUM_URL}/t/topic/1234",
            "--title",
            "My Topic",
            "--is-op",
            "--today",
            "2026-07-19",
        ]
    )
    assert rc == 0
    assert _out(capsys)["post_id"] is None  # no post-grain key on a Rule-A keep

    with contextlib.closing(open_db(db_path())) as conn:
        assert op_interest_kept(conn, FORUM_SITE_ID, 1234) == 1
        # No post-grain seen written: the OP id is not even known to Rule A.
        assert not is_post_seen(conn, FORUM_SITE_ID, 5001)


def test_forum_remind_does_not_record_when_write_fails(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """forum-remind: if the vault write fails, the post must stay unseen."""
    _add_forum_site()

    def boom(*_a: object, **_k: object) -> dict[str, object]:
        raise VaultError("slug collision")

    monkeypatch.setattr(cli, "write_feed_note", boom)

    rc = cli.main(
        [
            "forum-remind",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--post-id",
            "5001",
            "--url",
            f"{FORUM_URL}/t/topic/1234",
            "--title",
            "T",
        ]
    )
    assert rc == 1
    with contextlib.closing(open_db(db_path())) as conn:
        from feed_filter.forum_store import is_post_seen

        assert not is_post_seen(conn, FORUM_SITE_ID, 5001)


def test_forum_remind_reports_a_note_naming_a_key_twice_and_records_nothing(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-remind: a note naming a key twice is not written, so neither axis is recorded."""
    _add_forum_site()
    url = f"{FORUM_URL}/t/topic/1234"
    note = _repeat_a_key(url)
    before = note.read_bytes()

    for axis in (["--post-id", "5001"], ["--is-op"]):
        rc = cli.main(
            [
                "forum-remind",
                "--site-id",
                FORUM_SITE_ID,
                "--topic-id",
                "1234",
                *axis,
                "--url",
                url,
                "--title",
                "T",
            ]
        )
        assert rc == 1
        assert json.loads(capsys.readouterr().out)["status"] == "repeated_key"

    assert note.read_bytes() == before
    with contextlib.closing(open_db(db_path())) as conn:
        from feed_filter.forum_store import is_post_seen, op_interest_kept

        assert not is_post_seen(conn, FORUM_SITE_ID, 5001)
        assert op_interest_kept(conn, FORUM_SITE_ID, 1234) is None


# --- forum-mark-seen ---------------------------------------------------------


def test_forum_mark_seen_records_drop(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """forum-mark-seen records kept=0 for the post; no note."""
    _add_forum_site()

    rc = cli.main(
        [
            "forum-mark-seen",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--post-id",
            "5001",
            "--url",
            f"{FORUM_URL}/t/topic/1234",
            "--title",
            "T",
        ]
    )
    assert rc == 0
    out = _out(capsys)
    assert out["kept"] is False
    assert out["post_id"] == 5001

    with contextlib.closing(open_db(db_path())) as conn:
        from feed_filter.forum_store import is_post_seen

        assert is_post_seen(conn, FORUM_SITE_ID, 5001)


def test_forum_remind_takes_its_title_and_summary_from_stdin(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_forum_site()
    url = f"{FORUM_URL}/t/topic/1234"
    fields = {"title": "Using gh auth in CI", "summary": "a gh auth walkthrough"}
    _stdin(monkeypatch, json.dumps(fields).encode())
    rc = cli.main(
        [
            "forum-remind",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--post-id",
            "5001",
            "--url",
            url,
            "--fields-stdin",
            "--today",
            "2026-12-11",
        ]
    )
    assert rc == 0
    fm = _feed_note_fm(url)
    assert fm["title"] == fields["title"]
    assert fm["summary"] == fields["summary"]


def test_forum_mark_seen_takes_its_title_from_stdin(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add_forum_site()
    _stdin(monkeypatch, json.dumps({"title": "Using gh auth in CI"}).encode())
    rc = cli.main(
        [
            "forum-mark-seen",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--post-id",
            "5001",
            "--url",
            f"{FORUM_URL}/t/topic/1234",
            "--fields-stdin",
        ]
    )
    assert rc == 0
    with contextlib.closing(open_db(db_path())) as conn:
        from feed_filter.forum_store import is_post_seen

        assert is_post_seen(conn, FORUM_SITE_ID, 5001)


def test_forum_mark_seen_rule_a_drop_records_verdict_only(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Rule-A drop is ``--is-op`` with no ``--post-id``: it records the
    interest verdict (kept=0) but writes NO post-grain seen, so if the OP later
    gains likes Rule B re-judges it (the user-confirmed behaviour).
    """
    from feed_filter.forum_store import admit_topic, is_post_seen, op_interest_kept

    _add_forum_site()

    with contextlib.closing(open_db(db_path())) as conn:
        admit_topic(conn, FORUM_SITE_ID, 1234, first_seen_at=0)

    rc = cli.main(
        [
            "forum-mark-seen",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--url",
            f"{FORUM_URL}/t/topic/1234",
            "--title",
            "T",
            "--is-op",
        ]
    )
    assert rc == 0
    assert _out(capsys)["post_id"] is None

    with contextlib.closing(open_db(db_path())) as conn:
        assert op_interest_kept(conn, FORUM_SITE_ID, 1234) == 0
        assert not is_post_seen(conn, FORUM_SITE_ID, 5001)  # OP not seen at post grain


# --- forum-poll-done ---------------------------------------------------------


def test_forum_poll_done_advances_counter(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-poll-done increments completed_polls and stores like_count."""
    from feed_filter.forum_store import admit_topic

    _add_forum_site()

    with contextlib.closing(open_db(db_path())) as conn:
        admit_topic(conn, FORUM_SITE_ID, 1234, first_seen_at=0)

    rc = cli.main(
        [
            "forum-poll-done",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--like-count",
            "15",
        ]
    )
    assert rc == 0
    out = _out(capsys)
    assert out["site_id"] == FORUM_SITE_ID
    assert out["topic_id"] == 1234
    assert out["like_count"] == 15

    with contextlib.closing(open_db(db_path())) as conn:
        row = conn.execute(
            "SELECT completed_polls, last_like_count, retired FROM forum_watch "
            "WHERE site_id = ? AND topic_id = ?",
            (FORUM_SITE_ID, 1234),
        ).fetchone()
    assert row[0] == 1  # completed_polls advanced
    assert row[1] == 15  # like_count stored


def test_forum_poll_done_retires_at_last_offset(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-poll-done sets retired=1 when all offsets are consumed."""
    from feed_filter.forum_store import admit_topic

    # Register with a single-offset schedule so one poll retires the topic.
    add_site(
        sites_path(),
        SiteConfig(
            id=FORUM_SITE_ID,
            name="F",
            forum_url=FORUM_URL,
            poll_offsets_days=(0,),
        ),
    )
    with contextlib.closing(open_db(db_path())) as conn:
        admit_topic(conn, FORUM_SITE_ID, 1234, first_seen_at=0)

    rc = cli.main(
        [
            "forum-poll-done",
            "--site-id",
            FORUM_SITE_ID,
            "--topic-id",
            "1234",
            "--like-count",
            "10",
        ]
    )
    assert rc == 0

    with contextlib.closing(open_db(db_path())) as conn:
        row = conn.execute(
            "SELECT retired FROM forum_watch WHERE site_id = ? AND topic_id = ?",
            (FORUM_SITE_ID, 1234),
        ).fetchone()
    assert row[0] == 1  # retired after last offset


def test_forum_poll_done_unknown_site_exits_nonzero(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """forum-poll-done exits non-zero when the site id is not registered."""
    rc = cli.main(["forum-poll-done", "--site-id", "nope", "--topic-id", "1", "--like-count", "0"])
    assert rc == 1
    assert "error:" in capsys.readouterr().err


# --- query-new ------------------------------------------------------------


def _query_stub(monkeypatch: pytest.MonkeyPatch, by_query: dict[str, Any]) -> list[tuple[str, int]]:
    """Replace the Exa call with a canned per-query outcome.

    Returns the call log as ``(query, num_results)`` pairs — Exa bills per request
    and again per result past ten, so how many requests a run makes and how large
    each one asks for are both cost invariants worth asserting.
    """
    calls: list[tuple[str, int]] = []

    def fake_search(_client: Any, query: str, *, num_results: int) -> Any:
        calls.append((query, num_results))
        outcome = by_query[query]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    _no_client(monkeypatch)
    monkeypatch.setattr(cli, "search", fake_search)
    return calls


def _outcome(query: str, urls: list[str], *, error: str | None = None, cost: float = 0.007) -> Any:
    return QueryOutcome(
        query=query,
        hits=tuple(QueryHit(url=u, title=f"T {u}", text="body text") for u in urls),
        cost_dollars=cost,
        error=error,
    )


def test_query_new_emits_entries_with_query_provenance(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _query_stub(
        monkeypatch, {"walking maps": _outcome("walking maps", ["https://a.example/p"])}
    )

    assert cli.main(["query-new", "--query", "walking maps"]) == 0

    # One request per query, asking for the billed-as-one-unit default.
    assert calls == [("walking maps", DEFAULT_QUERY_RESULTS)]

    out = _out(capsys)
    assert out["entries"] == [
        {
            "site_id": cli.QUERY_SITE_ID,
            "url": "https://a.example/p",
            "title": "T https://a.example/p",
            "summary": "body text",
            "kind": "query",
            "query": "walking maps",
        }
    ]
    assert out["queries"] == [{"query": "walking maps", "found": 1, "new": 1, "error": None}]
    assert out["cost_dollars"] == 0.007


def test_query_new_drops_already_seen_pages(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A page another gather already dispositioned is not re-offered by a query."""
    with contextlib.closing(open_db(db_path())) as conn:
        conn.execute(
            "INSERT INTO seen (canonical_url, site_id, title, kept, seen_at) VALUES (?,?,?,?,?)",
            (str(canonical_url("https://old.example/p")), "some-feed", "t", 1, 0),
        )
        conn.commit()
    # Non-canonical spellings: the seen-store match and the emitted URL both have
    # to go through canonical_url, not the raw hit URL.
    _query_stub(
        monkeypatch,
        {"q": _outcome("q", ["https://OLD.example/p/?utm_source=exa", "https://new.example/p/"])},
    )

    assert cli.main(["query-new", "--query", "q"]) == 0

    out = _out(capsys)
    assert [e["url"] for e in out["entries"]] == [str(canonical_url("https://new.example/p/"))]
    assert out["queries"][0] == {"query": "q", "found": 2, "new": 1, "error": None}


def test_query_new_dedupes_across_queries_keeping_the_first(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shared = "https://both.example/p"
    _query_stub(
        monkeypatch,
        {
            "first": _outcome("first", [shared]),
            "second": _outcome("second", [shared, "https://only2.example/p"]),
        },
    )

    assert cli.main(["query-new", "--query", "first", "--query", "second"]) == 0

    out = _out(capsys)
    assert [(e["url"], e["query"]) for e in out["entries"]] == [
        (shared, "first"),
        ("https://only2.example/p", "second"),
    ]
    assert [q["new"] for q in out["queries"]] == [1, 1]


def test_query_new_one_failing_query_does_not_lose_the_others(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _query_stub(
        monkeypatch,
        {
            "bad": _outcome("bad", [], error="HTTPStatusError: 500"),
            "good": _outcome("good", ["https://a.example/p"]),
        },
    )

    assert cli.main(["query-new", "--query", "bad", "--query", "good"]) == 0

    out = _out(capsys)
    assert [e["url"] for e in out["entries"]] == ["https://a.example/p"]
    assert out["queries"][0]["error"] == "HTTPStatusError: 500"
    assert out["queries"][1]["error"] is None


def test_query_new_missing_key_is_reported_per_query_not_a_crash(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _query_stub(monkeypatch, {"q": ExaError("EXA_API_KEY is unset")})

    assert cli.main(["query-new", "--query", "q"]) == 0

    out = _out(capsys)
    assert out["entries"] == []
    assert "EXA_API_KEY" in out["queries"][0]["error"]


def test_query_new_records_nothing_seen(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Like the other gathers, query-new only offers — remind/mark-seen record."""
    _query_stub(monkeypatch, {"q": _outcome("q", ["https://a.example/p"])})

    assert cli.main(["query-new", "--query", "q"]) == 0

    with contextlib.closing(open_db(db_path())) as conn:
        assert count(conn) == 0


def test_query_new_global_cap_truncates_and_leaves_the_rest_unseen(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    urls = [f"https://a.example/p{i}" for i in range(5)]
    _query_stub(monkeypatch, {"q": _outcome("q", urls)})

    assert cli.main(["query-new", "--query", "q", "--global-cap", "2"]) == 0

    out = _out(capsys)
    assert len(out["entries"]) == 2
    with contextlib.closing(open_db(db_path())) as conn:
        assert count(conn) == 0


def test_query_new_previews_long_page_text(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    long_outcome = QueryOutcome(
        query="q",
        hits=(
            QueryHit(url="https://a.example/p", title="T", text="x" * (SUMMARY_PREVIEW_CHARS + 50)),
        ),
        cost_dollars=0.007,
    )
    _query_stub(monkeypatch, {"q": long_outcome})

    assert cli.main(["query-new", "--query", "q"]) == 0

    summary = _out(capsys)["entries"][0]["summary"]
    assert len(summary) == SUMMARY_PREVIEW_CHARS + 1  # + the ellipsis
    assert summary.endswith("…")


def test_query_new_sums_cost_across_queries(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _query_stub(
        monkeypatch,
        {
            "a": _outcome("a", ["https://a.example/p"], cost=0.007),
            "b": _outcome("b", ["https://b.example/p"], cost=0.008),
        },
    )

    assert cli.main(["query-new", "--query", "a", "--query", "b"]) == 0

    assert _out(capsys)["cost_dollars"] == 0.015


def test_query_new_issues_one_request_per_query_in_order(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exa bills per request, so a run must not re-ask or reorder."""
    calls = _query_stub(
        monkeypatch,
        {"a": _outcome("a", ["https://a.example/p"]), "b": _outcome("b", ["https://b.example/p"])},
    )

    assert cli.main(["query-new", "--query", "a", "--query", "b"]) == 0

    assert calls == [("a", DEFAULT_QUERY_RESULTS), ("b", DEFAULT_QUERY_RESULTS)]


def test_query_new_num_results_reaches_the_search(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _query_stub(monkeypatch, {"q": _outcome("q", [])})

    assert cli.main(["query-new", "--query", "q", "--num-results", "3"]) == 0

    assert calls == [("q", 3)]


def test_query_new_interleaves_queries_before_the_cap(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A broad query must not starve a narrow one at the cap, and `new` is pre-cap."""
    _query_stub(
        monkeypatch,
        {
            "broad": _outcome("broad", [f"https://b.example/p{i}" for i in range(3)]),
            "narrow": _outcome("narrow", ["https://n.example/p"]),
        },
    )

    rc = cli.main(["query-new", "--query", "broad", "--query", "narrow", "--global-cap", "2"])
    assert rc == 0

    out = _out(capsys)
    # Plain concatenation would emit ["broad", "broad"] and drop the narrow query.
    assert [e["query"] for e in out["entries"]] == ["broad", "narrow"]
    assert [q["new"] for q in out["queries"]] == [3, 1]


@pytest.mark.parametrize("value", ["0", "-1"])
def test_query_new_rejects_a_meaningless_num_results(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """The one flag that multiplies a bill fails at parse time, before any request."""
    calls = _query_stub(monkeypatch, {"q": _outcome("q", [])})

    with pytest.raises(SystemExit):
        cli.main(["query-new", "--query", "q", "--num-results", value])

    assert calls == []


def test_query_new_never_emits_a_non_json_cost(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each query's cost is finite, but their sum can still overflow — and the
    emitted document is the only contract with the skills, so it must parse."""
    huge = 1e308
    _query_stub(
        monkeypatch,
        {
            "a": _outcome("a", ["https://a.example/p"], cost=huge),
            "b": _outcome("b", ["https://b.example/p"], cost=huge),
        },
    )

    assert cli.main(["query-new", "--query", "a", "--query", "b"]) == 0

    raw = capsys.readouterr().out

    def _reject(token: str) -> float:
        raise AssertionError(f"emitted a non-JSON token: {token}")

    assert json.loads(raw, parse_constant=_reject)["cost_dollars"] == 0.0
