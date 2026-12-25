"""Run the forum gather on its own, for tests that assert on what it emits."""

import contextlib
from typing import Any

from feed_filter import cli
from feed_filter.cli import DEFAULT_GLOBAL_CAP
from feed_filter.config import db_path, sites_path
from feed_filter.seen import open_db
from feed_filter.sites import load_sites


def gather_forums(global_cap: int = DEFAULT_GLOBAL_CAP) -> dict[str, Any]:
    """``cli.gather_forums`` over the enabled forum sites, as ``run-forum`` calls it.

    Returns the gather's four results under the keys ``topics``, ``polls``,
    ``sites`` and ``discourse_fetches``.
    """
    sites = [s for s in load_sites(sites_path()) if s.enabled and s.kind == "forum"]
    with contextlib.closing(open_db(db_path())) as conn, cli.build_client() as client:
        topics, polls, status, fetches = cli.gather_forums(conn, sites, client, global_cap)
    return {"topics": topics, "polls": polls, "sites": status, "discourse_fetches": fetches}
