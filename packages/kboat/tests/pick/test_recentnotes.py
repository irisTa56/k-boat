"""Tests for reading the recently modified notes the daily pick infers interests from."""

import os
from datetime import date, datetime, time
from pathlib import Path

from kboat.pick.recentnotes import DEFAULT_LOOKBACK_DAYS, RecentNote, extract_recent_notes

TODAY = date(2026, 6, 12)


def _notes(
    notes_dir: Path,
    today: date = TODAY,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
) -> list[RecentNote]:
    """The readable half, for the cases that are not about unreadable notes."""
    return extract_recent_notes(notes_dir.parent, [notes_dir.name], today, lookback_days)[0]


def _write(
    notes_dir: Path, name: str, text: str, modified: date = TODAY, at: time = time(12)
) -> Path:
    """Write a note and set its mtime to `at` on the local calendar day `modified`."""
    notes_dir.mkdir(parents=True, exist_ok=True)
    path = notes_dir / name
    path.write_text(text, encoding="utf-8")
    _touch(path, modified, at)
    return path


def _touch(path: Path, modified: date, at: time = time(12)) -> None:
    stamp = datetime.combine(modified, at).timestamp()
    os.utime(path, (stamp, stamp), follow_symlinks=False)


def test_any_note_modified_in_the_window_is_read_whatever_its_name(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "2026-06-04.md", "a daily note\n", modified=date(2026, 6, 4))
    _write(notes, "Trip planning.md", "a topic note\n", modified=date(2026, 6, 10))
    out = _notes(notes)
    assert [(n.name, n.modified, n.body) for n in out] == [
        ("Trip planning", "2026-06-10", "a topic note"),
        ("2026-06-04", "2026-06-04", "a daily note"),
    ]


def test_recency_is_the_modification_time_not_the_name(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    # An old daily note written into today counts; a note dated by its name
    # inside the window but last touched before it does not.
    _write(notes, "2025-01-01.md", "added to today\n", modified=TODAY)
    _write(notes, "2026-06-11.md", "untouched since\n", modified=date(2026, 5, 1))
    assert [n.name for n in _notes(notes)] == ["2025-01-01"]


def test_newest_first_by_modification_time_within_a_day(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "a.md", "morning\n", at=time(8))
    _write(notes, "b.md", "evening\n", at=time(20))
    assert [n.name for n in _notes(notes)] == ["b", "a"]


def test_lookback_window_is_inclusive_of_both_ends(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    # today = 2026-06-12, default 14-day window → earliest in scope is 2026-05-29.
    _write(notes, "edge.md", "exactly at the boundary\n", modified=date(2026, 5, 29))
    _write(notes, "stale.md", "one day too old\n", modified=date(2026, 5, 28))
    _write(notes, "today.md", "today\n")
    assert [n.name for n in _notes(notes)] == ["today", "edge"]


def test_lookback_window_is_configurable(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "eight.md", "eight days back\n", modified=date(2026, 6, 4))
    _write(notes, "two.md", "two days back\n", modified=date(2026, 6, 10))
    assert [n.name for n in _notes(notes, lookback_days=3)] == ["two"]


def test_lookback_zero_is_today_only(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "today.md", "today\n")
    _write(notes, "yesterday.md", "yesterday\n", modified=date(2026, 6, 11))
    assert [n.name for n in _notes(notes, lookback_days=0)] == ["today"]


def test_a_note_modified_after_today_is_out_of_the_window(tmp_path: Path) -> None:
    # `--today` replays a past day, so a later edit is not part of that day's signal.
    notes = tmp_path / "Notes"
    _write(notes, "later.md", "from the future\n", modified=date(2026, 6, 20))
    _write(notes, "now.md", "valid\n")
    assert [n.name for n in _notes(notes)] == ["now"]


def test_only_markdown_directly_in_the_folder_is_read(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "top.md", "top level\n")
    _write(notes, "drawing.canvas", "{}\n")
    _write(notes / "sub", "nested.md", "in a subfolder\n")
    assert [n.name for n in _notes(notes)] == ["top"]


def test_frontmatter_is_stripped_and_an_empty_body_skipped(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "a.md", "---\ntags: [daily]\nmood: ok\n---\n\n## Notes\n- curious about RAG\n")
    # A note with only frontmatter (no body) carries no signal and is skipped.
    _write(notes, "b.md", "---\ntags: [daily]\n---\n\n   \n")
    assert [(n.name, n.body) for n in _notes(notes)] == [("a", "## Notes\n- curious about RAG")]


def test_first_closing_fence_ends_frontmatter(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    # A `---` thematic break inside the body must not be mistaken for the closing
    # fence: only the first `---` after the opener ends the frontmatter.
    _write(notes, "a.md", "---\ntags: [daily]\n---\nintro\n\n---\n\nmore\n")
    assert _notes(notes)[0].body == "intro\n\n---\n\nmore"


def test_crlf_frontmatter_is_stripped(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    path = _write(notes, "a.md", "")
    path.write_bytes(b"---\r\ntags: [daily]\r\n---\r\ncurious about RAG\r\n")
    _touch(path, TODAY)
    assert _notes(notes)[0].body == "curious about RAG"


def test_unclosed_frontmatter_is_not_stripped(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    # A leading `---` with no closing fence is not frontmatter; keep the text whole.
    _write(notes, "a.md", "---\nstray dashes, then prose\n")
    assert _notes(notes)[0].body == "---\nstray dashes, then prose"


def test_missing_notes_dir_is_empty_and_silent(tmp_path: Path) -> None:
    assert extract_recent_notes(tmp_path, ["Notes"], TODAY) == ([], [])


def test_a_note_that_is_not_utf8_is_reported_rather_than_raised_or_dropped(
    tmp_path: Path,
) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "good.md", "read up on agents\n")
    bad = _write(notes, "bad.md", "")
    bad.write_bytes(b"\xff\n")
    _touch(bad, TODAY)
    found, unreadable = extract_recent_notes(tmp_path, ["Notes"], TODAY)
    assert [n.name for n in found] == ["good"]
    assert [u["path"] for u in unreadable] == ["Notes/bad.md"]


def test_a_note_whose_time_cannot_be_read_is_reported(tmp_path: Path) -> None:
    # A dangling symlink lists as a note and has no modification time to window by,
    # so nothing would otherwise tell it from a note outside the window.
    notes = tmp_path / "Notes"
    _write(notes, "good.md", "read up on agents\n")
    (notes / "gone.md").symlink_to(tmp_path / "nowhere.md")
    found, unreadable = extract_recent_notes(tmp_path, ["Notes"], TODAY)
    assert [n.name for n in found] == ["good"]
    assert [u["path"] for u in unreadable] == ["Notes/gone.md"]


def test_a_notes_dir_that_cannot_be_listed_is_one_entry_for_the_folder(tmp_path: Path) -> None:
    notes = tmp_path / "Notes"
    _write(notes, "a.md", "read up on agents\n")
    notes.chmod(0o000)
    try:
        found, unreadable = extract_recent_notes(tmp_path, ["Notes"], TODAY)
    finally:
        notes.chmod(0o755)
    assert found == []
    assert [(u["path"], u["error"].split(":")[0]) for u in unreadable] == [("Notes", "refused")]


def test_what_cannot_be_read_in_one_folder_costs_the_others_nothing(tmp_path: Path) -> None:
    _write(tmp_path / "Notes" / "Shut", "a.md", "read up on agents\n")
    _write(tmp_path / "Desk", "b.md", "read up on search\n")
    bad = _write(tmp_path / "Notes" / "Open", "bad.md", "")
    bad.write_bytes(b"\xff\n")
    _touch(bad, TODAY)
    shut = tmp_path / "Notes" / "Shut"
    shut.chmod(0o000)
    try:
        found, unreadable = extract_recent_notes(
            tmp_path, ["Notes/Shut", "Gone", "Notes/Open", "Desk"], TODAY
        )
    finally:
        shut.chmod(0o755)
    assert [n.name for n in found] == ["b"]
    # Named by its path in the vault, since two folders can share a last name.
    assert [u["path"] for u in unreadable] == ["Notes/Shut", "Notes/Open/bad.md"]


def test_a_note_outside_the_window_is_not_reported_even_if_unreadable(tmp_path: Path) -> None:
    # Only what is in scope can be missed: an unreadable note last touched before
    # the window carries no signal either way.
    notes = tmp_path / "Notes"
    old = _write(notes, "old.md", "", modified=date(2026, 1, 1))
    old.write_bytes(b"\xff\n")
    _touch(old, date(2026, 1, 1))
    assert extract_recent_notes(tmp_path, ["Notes"], TODAY) == ([], [])
