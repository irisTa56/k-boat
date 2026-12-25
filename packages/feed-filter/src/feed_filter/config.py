"""Static configuration: constants, package-relative paths, and env overrides.

Paths resolve at call time (not import time) so tests and the scheduled routine
can redirect state via ``FEED_FILTER_DB`` / ``FEED_FILTER_SITES`` /
``FEED_FILTER_SELECTION`` without reimporting the module.
"""

import os
from pathlib import Path

# Forum adapter defaults. Applied at use time when
# the per-site tuning fields are unset (None).
DEFAULT_LIKE_THRESHOLD = 6  # Rule-B threshold for non-interest topics
DEFAULT_INTEREST_LIKE_THRESHOLD = 3  # Rule-B threshold when Rule-A kept the topic
DEFAULT_DAILY_WATCH_COUNT = 3  # top-N from daily top feed
DEFAULT_WEEKLY_WATCH_COUNT = 5  # top-N from weekly top feed
DEFAULT_POLL_OFFSETS_DAYS: tuple[int, ...] = (0, 1, 7)  # poll schedule offsets

# Per-run cost / volume bounds. Per-site clamps each site's new-entry
# list; global clamps the round-robin-interleaved aggregate.
DEFAULT_PER_SITE_CAP = 20
DEFAULT_GLOBAL_CAP = 80

# Bounded concurrency for the article-path gather (``cmd_new_entries``): the max
# number of distinct hosts fetched in parallel. The gather is otherwise a slow
# sequential sum over ~80 sites (each up to ``fetch.DEFAULT_TIMEOUT``), which
# pushed a run past the foreground timeout; fetching independent hosts
# concurrently collapses the wall-clock toward the slowest host. Bounded (not
# unbounded) so a run opens at most this many simultaneous connections. Same-host
# sites are grouped into one worker and fetched in turn, so no host ever sees two
# concurrent requests (crawler politeness) — concurrency is across hosts only.
DEFAULT_GATHER_CONCURRENCY = 16

# How many judgments a code-driven run (``run-articles``, ``run-forum``) has under
# way at once. Each is a model call that runs a Claude Code process of its own, so a
# capful of candidates must not start
# that many processes together, while judging one at a time makes a run as long as
# every call added up, and the session that starts the run waits on it.
DEFAULT_JUDGE_CONCURRENCY = 8

# How many judgments failing in a row stop a code-driven run (``run-articles``,
# ``run-forum``). One failed judgment is written for a human as "judging failed", but
# an outage (a usage limit, a broken login) fails every call alike, and writing those
# would record a whole run's candidates with no verdict; a streak stops the run with
# them left unrecorded instead. A run with fewer candidates than the streak stops
# when all of them fail, since nothing in it shows the judge working.
JUDGE_ERROR_STREAK = 3

# Length of the body preview the judge's prompt carries (and of a ``query-new``
# entry's stdout ``summary``): enough to drop a clearly out-of-scope entry from
# title and preview without reading the body.
SUMMARY_PREVIEW_CHARS = 500

# Query gather (``query-new``). Exa's neural search endpoint, and how many results
# one query asks for. Exa prices a search by request, including the first ten
# results; a result beyond ten is billed on top. So ten is the point where a query
# costs exactly one unit, and raising this raises the bill. Page text is billed per page, never
# per character — the reported total did not move with `maxCharacters` (measured at
# absent, 500, and 5000) — so the text cap in `exa.py` is not a cost knob.
EXA_ENDPOINT = "https://api.exa.ai/search"
DEFAULT_QUERY_RESULTS = 10

# Provenance stamped on every query-gathered entry, in place of a registered site
# id — what marks a Feeds/ note as query-found rather than feed-found. The note's
# own url carries which publisher it came from.
QUERY_SITE_ID = "exa"

# Site-health escalation threshold. A site whose discovery feeds are
# all unreachable for this many consecutive stateless runs is flagged
# ``persistent`` so the run skill escalates instead of re-deriving "transient"
# every run. The signal is discovery-feed (admit) unreachability only — a single
# dead topic's JSON failure never counts. The default of 3 guards a real failure
# mode: a moved or dead feed stays unreachable for many consecutive runs, which a
# memoryless per-run "transient?" check would re-excuse as a one-run blip every
# time, so the outage would never surface for a human.
DEFAULT_PERSISTENT_FAILURE_RUNS = 3

# The feed-filter package dir (.../packages/feed-filter), two levels above this
# file (src/feed_filter/). Holds this member's own pyproject.toml and its
# gitignored local state (sites.toml, feed-filter.db, prompts/selection.md).
PACKAGE_ROOT = Path(__file__).resolve().parents[2]

# Env vars that redirect local state away from the package dir (e.g. for tests).
ENV_DB = "FEED_FILTER_DB"
ENV_SITES = "FEED_FILTER_SITES"
ENV_SELECTION = "FEED_FILTER_SELECTION"
ENV_LOG_DIR = "FEED_FILTER_LOG_DIR"

# Exa API key for the query gather — a secret, never written to sites.toml or any
# emitted JSON. How it is supplied is the root CLAUDE.md's "Environment".
ENV_EXA_KEY = "EXA_API_KEY"

# The shared Obsidian vault kept entries are written into (as `Feeds/` notes).
# Set by the workspace environment (mise); a member never has its own default.
ENV_VAULT = "OBSIDIAN_VAULT_PATH"


class MissingEnvError(ValueError):
    """A required environment variable is unset."""


def sites_path() -> Path:
    """Path to the site registry. Overridable via ``FEED_FILTER_SITES``."""
    override = os.environ.get(ENV_SITES)
    return Path(override).expanduser() if override else PACKAGE_ROOT / "sites.toml"


def selection_path() -> Path:
    """Path to the active selection-criteria prompt. Overridable via
    ``FEED_FILTER_SELECTION``.

    This is **gitignored local state** (personal criteria), like ``sites.toml`` —
    copied from the committed ``prompts/selection.example.md`` template and edited
    locally. Only the template is version-controlled.
    """
    override = os.environ.get(ENV_SELECTION)
    return Path(override).expanduser() if override else PACKAGE_ROOT / "prompts" / "selection.md"


def log_dir() -> Path:
    """Where the code-driven run and replay commands write their reports.

    Overridable via ``FEED_FILTER_LOG_DIR``.
    """
    override = os.environ.get(ENV_LOG_DIR)
    return Path(override).expanduser() if override else PACKAGE_ROOT / "logs"


def db_path() -> Path:
    """Path to the seen-store SQLite DB. Overridable via ``FEED_FILTER_DB``."""
    override = os.environ.get(ENV_DB)
    return Path(override).expanduser() if override else PACKAGE_ROOT / "feed-filter.db"


def env_exa_key() -> str:
    """The Exa API key for the query gather, or ``""`` when unset.

    Returned rather than raised so ``exa.search`` owns the one error message; the
    value is a secret, so it is read at call time and never emitted.
    """
    return os.environ.get(ENV_EXA_KEY, "").strip()


def vault_path() -> Path:
    """The Obsidian vault root that kept entries are written into.

    From ``OBSIDIAN_VAULT_PATH`` (the workspace environment); unlike the local-state
    paths above there is no package-relative default — the vault is a shared,
    absolute location. Raises ``MissingEnvError`` when unset, which the CLI maps
    to a reported non-zero exit rather than a traceback.
    """
    override = os.environ.get(ENV_VAULT)
    if not override:
        raise MissingEnvError(f"{ENV_VAULT} is not set (needed to write feed notes into the vault)")
    return Path(override).expanduser()
