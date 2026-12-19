#!/usr/bin/env bash
# git `post-merge` hook, registered by `mise.toml`'s postinstall: after a merge
# (a fast-forward `git pull` included) that touched what the environment is
# built from, rerun `mise install`, whose postinstall runs `uv sync`.
# Without it, the scheduled routine keeps running the old environment until
# someone syncs by hand -- or fails on a console script the merge added.
# Where feed-filter has a site that needs a browser, it then installs the Chromium
# the synced Playwright launches.
#
# A pyproject change alone is enough reason: `uv.lock` does not record console
# scripts, so a merge that only adds one leaves the lock untouched.
#
# git appends the squash flag (`0` or `1`) as an argument; nothing here reads it.

set -euo pipefail

# The routine runs from the main checkout, and the hook config is shared with
# every linked worktree, where a merge from the base branch must not sync.
if [ "$(git rev-parse --git-dir)" != "$(git rev-parse --git-common-dir)" ]; then
  exit 0
fi

# A git pathspec's `*` crosses `/`, so `*pyproject.toml` reaches every member.
if git diff --quiet ORIG_HEAD HEAD -- mise.toml uv.lock '*pyproject.toml'; then
  exit 0
fi

mise install

# The sync moves the Playwright package but not its browser, and each release
# launches only the Chromium build it names. The package is no sign that Chromium
# is wanted, since the NotebookLM CLI brings it into every venv; an enabled
# `requires_browser` site is. Here rather than in the postinstall, which also runs
# in worktrees and whose failure `mise install` reports as success.
#
# git ignores this hook's exit status, so the message is what tells a human.
trap 'echo "error: could not make sure Playwright has its Chromium; until \`uv run playwright install chromium\` succeeds, feed-filter may fail on sites that need a browser" >&2' ERR
sites=$(.venv/bin/feed-filter list-sites)
needs_browser=$(jq 'any(.[]; .requires_browser and .enabled)' <<<"$sites")
if [ "$needs_browser" = true ]; then
  .venv/bin/playwright install chromium
fi
