"""`kboat-notebooks` takes the slug of each note it would read, as iCloud names a copy too."""

import contextlib
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.notebooks import __main__ as cli

# Names a note file in `Sources/` can have, the first as iCloud names a conflicted copy.
NAMES = ["abcdef012345 2", "a b", "abcdef012345 (1)", "notes.v2", "記事の控え"]


@pytest.fixture
def given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """What each run was given."""
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    runs: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def opened() -> Generator[None]:
        yield None

    def run(*args: Any, **kw: Any) -> tuple[dict[str, Any], bool]:
        runs.append({"args": args, **kw})
        return {"stopped": None, "sources": []}, False

    monkeypatch.setattr(cli, "open_notebooklm", opened)
    monkeypatch.setattr(cli, "health", run)
    monkeypatch.setattr(cli, "check", run)
    return runs


def _run(*args: str) -> int:
    return cli.main(["--vault", "/vault", *args])


@pytest.mark.parametrize("name", NAMES)
def test_health_takes_the_name_of_any_source_note(given: list[dict[str, Any]], name: str) -> None:
    assert _run("health", "--backfill", f"{name},b") == 0
    assert given[0]["reported"]["backfill"] == [name, "b"]


@pytest.mark.parametrize("name", NAMES)
def test_check_takes_the_name_of_any_source_note(given: list[dict[str, Any]], name: str) -> None:
    assert _run("check", name) == 0
    assert given[0]["args"][1] == name


@pytest.mark.parametrize(
    "args",
    [["health", "--backfill", "a/b"], ["health", "--backfill", "a,,b"], ["check", "a/b"]],
)
def test_a_path_or_an_empty_piece_is_still_refused(
    given: list[dict[str, Any]], args: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        _run(*args)
    assert exit_.value.code == 2
    assert given == []
