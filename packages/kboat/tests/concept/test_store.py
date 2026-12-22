"""Tests for `kboat.concept.store`: a concept note is written whole, once, or not at all."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from kboat.concept.note import FormatError
from kboat.concept.store import NoteChangedError, NotLandedError, TitleTakenError, create, rewrite

TEXT = "---\ntitle: KV cache\ntype: note\ntags:\n- attention\n---\n\nLead.\n\n## Observations\n"
INDEXED = TEXT.replace("type: note\n", "type: note\npermalink: kb/concepts/kv-cache\n")


@pytest.fixture
def after_replace(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[Path], object]], None]:
    """Have another program act on a file the moment it is renamed into place."""
    replace = os.replace

    def arrange(act: Callable[[Path], object]) -> None:
        def replace_then_act(source: Path, target: Path) -> None:
            replace(source, target)
            act(Path(target))

        monkeypatch.setattr(os, "replace", replace_then_act)

    return arrange


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """A knowledge root whose concepts folder is empty."""
    (tmp_path / "concepts").mkdir()
    return tmp_path


def _write(root: Path, text: str) -> Path:
    path = root / "concepts" / "KV cache.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_new_note_is_filed_under_its_title(base: Path) -> None:
    path = create(base, "KV cache", TEXT)
    assert path == base / "concepts" / "KV cache.md"
    assert path.read_text(encoding="utf-8") == TEXT


def test_a_title_a_note_already_has_is_refused(base: Path) -> None:
    path = _write(base, "mine\n")
    with pytest.raises(TitleTakenError):
        create(base, "KV cache", TEXT)
    assert path.read_text(encoding="utf-8") == "mine\n"


def test_a_note_as_it_was_read_is_rewritten(tmp_path: Path) -> None:
    path = _write(tmp_path, TEXT)
    rewrite(path, TEXT, lambda text: text + "\nMore.\n")
    assert path.read_text(encoding="utf-8") == TEXT + "\nMore.\n"


def test_a_note_someone_changed_since_it_was_read_is_left_alone(tmp_path: Path) -> None:
    edited = TEXT.replace("Lead.", "A lead by hand.")
    path = _write(tmp_path, edited)
    with pytest.raises(NoteChangedError):
        rewrite(path, TEXT, lambda text: text + "\nMore.\n")
    assert path.read_text(encoding="utf-8") == edited


def test_a_note_deleted_since_it_was_read_is_not_brought_back(tmp_path: Path) -> None:
    path = _write(tmp_path, TEXT)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        rewrite(path, TEXT, lambda text: text + "\nMore.\n")
    assert not path.exists()


def test_a_permalink_added_since_the_read_is_kept(tmp_path: Path) -> None:
    path = _write(tmp_path, INDEXED)
    rewrite(path, TEXT, lambda text: text + "\nMore.\n")
    assert path.read_text(encoding="utf-8") == INDEXED + "\nMore.\n"


def test_a_rewrite_that_changes_nothing_leaves_the_file_as_it_is(tmp_path: Path) -> None:
    path = _write(tmp_path, TEXT)
    before = path.stat()
    rewrite(path, TEXT, lambda text: text)
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_permalink_added_right_after_the_write_is_no_failure(
    base: Path, after_replace: Callable[[Callable[[Path], object]], None]
) -> None:
    after_replace(lambda path: path.write_text(INDEXED, encoding="utf-8"))
    create(base, "KV cache", TEXT)


@pytest.mark.parametrize("other", ["", "something else\n", TEXT.replace("attention", "gpu")])
def test_a_note_that_does_not_read_back_as_written_did_not_land(
    base: Path, after_replace: Callable[[Callable[[Path], object]], None], other: str
) -> None:
    after_replace(lambda path: path.write_text(other, encoding="utf-8"))
    with pytest.raises(NotLandedError):
        create(base, "KV cache", TEXT)


@pytest.mark.parametrize(
    "act", [Path.unlink, lambda path: path.write_bytes(b"\xff")], ids=["gone", "not UTF-8"]
)
def test_a_note_that_cannot_be_read_back_did_not_land(
    base: Path,
    after_replace: Callable[[Callable[[Path], object]], None],
    act: Callable[[Path], object],
) -> None:
    after_replace(act)
    with pytest.raises(NotLandedError):
        create(base, "KV cache", TEXT)


def test_a_title_that_would_leave_the_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / "concepts").mkdir()
    with pytest.raises(FormatError):
        create(tmp_path, "../KV cache", TEXT)
    assert list(tmp_path.rglob("*.md")) == []


def test_a_root_with_no_concepts_folder_is_not_given_one(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        create(tmp_path, "KV cache", TEXT)
    assert list(tmp_path.iterdir()) == []


def test_a_title_a_dangling_symlink_holds_is_refused(base: Path) -> None:
    link = base / "concepts" / "KV cache.md"
    link.symlink_to(base / "nowhere.md")
    with pytest.raises(TitleTakenError):
        create(base, "KV cache", TEXT)
    assert link.is_symlink()
