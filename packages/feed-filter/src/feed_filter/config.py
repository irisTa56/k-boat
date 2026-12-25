"""What the environment sets: paths, their package-relative defaults, and the Exa key.

Paths resolve at call time (not import time) so tests and the scheduled routine
can redirect state via ``FEED_FILTER_DB`` / ``FEED_FILTER_SITES`` /
``FEED_FILTER_SELECTION`` / ``FEED_FILTER_LOG_DIR`` without reimporting the module.
"""

import os
from pathlib import Path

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
