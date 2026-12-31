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
    monkeypatch.setattr(cli, "check", run)
    monkeypatch.setattr(cli, "restore", run)
    return runs


def _run(*args: str) -> int:
    return cli.main(["--vault", "/vault", *args])


@pytest.mark.parametrize("command", ["check", "restore"])
@pytest.mark.parametrize("name", NAMES)
def test_the_name_of_any_source_note_is_taken(
    given: list[dict[str, Any]], command: str, name: str
) -> None:
    assert _run(command, name) == 0
    assert given[0]["args"][1] == name


@pytest.mark.parametrize("command", ["check", "restore"])
@pytest.mark.parametrize("name", ["a/b", "a,b", ""])
def test_a_path_a_list_or_nothing_is_still_refused(
    given: list[dict[str, Any]], command: str, name: str
) -> None:
    with pytest.raises(SystemExit) as exit_:
        _run(command, name)
    assert exit_.value.code == 2
    assert given == []
