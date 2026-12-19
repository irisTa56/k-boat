"""Tests for `scripts/post-merge-sync.sh`, the git `post-merge` hook.

Each test runs the script in a throwaway repository just after a merge. `mise` and
`playwright` are stubs, since both reach the network; `feed-filter` is the real
console script, reading the registry a test writes.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "post-merge-sync.sh"

BROWSER_SITE = """
[[site]]
id = "js"
name = "JS"
feed_url = "https://example.com/feed.xml"
requires_browser = true
"""


class Checkout:
    """A repository whose last merge changed `uv.lock`, with the stubs in place."""

    def __init__(self, root: Path) -> None:
        self.repo = root / "repo"
        self.log = root / "calls.log"
        self.sites = root / "sites.toml"
        self.env = {
            "PATH": f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "FEED_FILTER_SITES": str(self.sites),
        }
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.com")
        self.commit("README.md")
        self.merge("uv.lock")

        self.stub(root / "bin/mise", "mise")
        self.stub(self.repo / ".venv/bin/playwright", "playwright")
        feed_filter = Path(sys.executable).parent / "feed-filter"
        (self.repo / ".venv/bin/feed-filter").symlink_to(feed_filter)

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True)

    def commit(self, name: str) -> None:
        (self.repo / name).write_text(name)
        self.git("add", name)
        self.git("commit", "-q", "-m", name)

    def merge(self, name: str) -> None:
        self.git("switch", "-q", "-C", "change")
        self.commit(name)
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "change")

    def stub(self, path: Path, name: str, status: int = 0) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'#!/bin/sh\necho "{name} $*" >>"{self.log}"\nexit {status}\n')
        path.chmod(0o755)

    def run_hook(self, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [SCRIPT, "0"],
            cwd=cwd or self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def test_installs_chromium_after_the_sync_when_a_site_needs_the_browser(
    checkout: Checkout,
) -> None:
    checkout.sites.write_text(BROWSER_SITE)
    result = checkout.run_hook()
    assert result.returncode == 0, result.stderr
    assert checkout.calls() == ["mise install", "playwright install chromium"]


@pytest.mark.parametrize(
    "registry",
    [
        None,
        BROWSER_SITE.replace("requires_browser = true", ""),
        BROWSER_SITE + "enabled = false\n",
    ],
    ids=["no-registry", "no-browser-site", "browser-site-disabled"],
)
def test_installs_no_chromium_when_no_enabled_site_needs_the_browser(
    checkout: Checkout, registry: str | None
) -> None:
    if registry is not None:
        checkout.sites.write_text(registry)
    result = checkout.run_hook()
    assert result.returncode == 0, result.stderr
    assert checkout.calls() == ["mise install"]


def test_a_failed_chromium_install_fails_the_hook_and_says_so(checkout: Checkout) -> None:
    checkout.sites.write_text(BROWSER_SITE)
    checkout.stub(checkout.repo / ".venv/bin/playwright", "playwright", status=1)
    result = checkout.run_hook()
    assert result.returncode != 0
    assert "playwright install chromium" in result.stderr


def test_an_unreadable_registry_fails_the_hook_and_says_so(checkout: Checkout) -> None:
    # Unreadable is not "no browser site": taking it for one would leave the
    # scheduled run without its Chromium and nothing said.
    checkout.sites.write_text("not toml")
    result = checkout.run_hook()
    assert result.returncode != 0
    assert "playwright install chromium" in result.stderr


def test_a_failed_registry_check_fails_the_hook_and_says_so(checkout: Checkout) -> None:
    checkout.sites.write_text(BROWSER_SITE)
    checkout.stub(checkout.log.parent / "bin/jq", "jq", status=1)
    result = checkout.run_hook()
    assert result.returncode != 0
    assert "playwright install chromium" in result.stderr


def test_does_nothing_in_a_linked_worktree(checkout: Checkout, tmp_path: Path) -> None:
    checkout.sites.write_text(BROWSER_SITE)
    worktree = tmp_path / "worktree"
    checkout.git("worktree", "add", "-q", "--detach", str(worktree))
    result = checkout.run_hook(cwd=worktree)
    assert result.returncode == 0, result.stderr
    assert checkout.calls() == []


def test_does_nothing_after_a_merge_that_leaves_the_environment_alone(
    checkout: Checkout,
) -> None:
    checkout.sites.write_text(BROWSER_SITE)
    checkout.merge("NOTES.md")
    result = checkout.run_hook()
    assert result.returncode == 0, result.stderr
    assert checkout.calls() == []
