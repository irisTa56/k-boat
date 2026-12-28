"""Tests for the daily pick's vault I/O: `gather`, `set_picks` and `record_read`."""

import os
from collections.abc import Callable
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pytest
import yaml

from kboat.frontmatter import repeated_keys
from kboat.lock import vault_lock
from kboat.pick.notes import Value, parse_frontmatter
from kboat.pick.vault import gather, record_read, set_picks
from kboat.schema import questions_file

TODAY = date(2026, 6, 12)


def _source(
    slug: str,
    *,
    source_type: str = "web_page",
    picked: bool = False,
    reading: bool = False,
    **flags: bool,
) -> str:
    f = {"distill": False, "keep": False, "dismiss": False, "blocked": False, **flags}
    return (
        "---\n"
        "type: source\n"
        f"title: {slug} title\n"
        f"source_type: {source_type}\n"
        f"url: https://example.com/{slug}\n"
        f"reading_link: https://example.com/{slug}\n"
        f"summary: summary of {slug}.\n"
        "topics:\n"
        f"  - topic-{slug}\n"
        "added_date: 2026-06-01\n"
        f"reading: {str(reading).lower()}\n"
        f"distill: {str(f['distill']).lower()}\n"
        f"keep: {str(f['keep']).lower()}\n"
        f"dismiss: {str(f['dismiss']).lower()}\n"
        f"blocked: {str(f['blocked']).lower()}\n"
        f"picked: {str(picked).lower()}\n"
        f"notebooklm_id: id-{slug}\n"
        "---\n"
    )


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    sources = tmp_path / "Sources"
    sources.mkdir()
    (sources / "web1.md").write_text(_source("web1"), encoding="utf-8")
    (sources / "web2.md").write_text(_source("web2"), encoding="utf-8")
    (sources / "kept.md").write_text(_source("kept", keep=True), encoding="utf-8")
    (sources / "doc.md").write_text(_source("doc", source_type="pdf"), encoding="utf-8")
    # An in-progress read that was picked on a prior run (started since): no longer
    # a candidate, yet its stale `picked` must still be cleared by `set_picks`.
    (sources / "reading1.md").write_text(
        _source("reading1", reading=True, picked=True), encoding="utf-8"
    )
    notes = tmp_path / "Notes"
    notes.mkdir()
    _note(notes / "2026-06-04.md", "---\ntags: [daily]\n---\n\ncurious about agentic workflows\n")
    questions = tmp_path / questions_file()
    questions.parent.mkdir()
    questions.write_text(
        "- how do agents plan?\n    - the deliberate signal\n- what is a MoE?\n",
        encoding="utf-8",
    )
    return tmp_path


def _note(path: Path, text: str | bytes, modified: str = "2026-06-04") -> None:
    """Write a note last modified at noon, local time, on `modified`."""
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    stamp = datetime.combine(date.fromisoformat(modified), time(12)).timestamp()
    os.utime(path, (stamp, stamp))


def _gather(vault: Path, *, unread: bool, lookback_days: int = 14) -> Any:
    out, got_unread = gather(vault, TODAY, lookback_days)
    assert got_unread is unread
    return out


def _where(out: Any) -> list[tuple[str, str]]:
    """Each anomaly as its path and the word its error leads with."""
    return [(a["path"], a["error"].split(":")[0]) for a in out["anomalies"]]


def _fm(vault: Path, name: str) -> dict[str, Value]:
    return parse_frontmatter((vault / "Sources" / name).read_text(encoding="utf-8"))


def _set(vault: Path, slugs: list[str], *, unread: bool = False) -> Any:
    out, got_unread = set_picks(vault, slugs)
    assert got_unread is unread
    return out


def test_gather_lists_only_active_web_plus_recent_notes(vault: Path) -> None:
    out = _gather(vault, unread=False)
    slugs = {c["slug"] for c in out["candidates"]}
    # kept (disposition), doc (pdf), and reading1 (in-progress) all excluded.
    assert slugs == {"web1", "web2"}
    # Frontmatter is stripped; the body carries the human's interest signal.
    assert out["recent_notes"] == [
        {"name": "2026-06-04", "modified": "2026-06-04", "body": "curious about agentic workflows"}
    ]
    # The open-questions backlog: ordered by list position (rank 1 = top interest),
    # each with its nested sub-bullet as the note.
    assert out["questions"] == [
        {"rank": 1, "question": "how do agents plan?", "note": "the deliberate signal"},
        {"rank": 2, "question": "what is a MoE?", "note": ""},
    ]
    assert out["candidates"][0]["topics"] == ["topic-web1"]
    # `added_date` (the diversification key) and `notebooklm_id` (the Stage 2
    # fulltext handle) survive the parser → candidate → JSON round-trip.
    assert out["candidates"][0]["added_date"] == "2026-06-01"
    assert out["candidates"][0]["notebooklm_id"] == "id-web1"


def test_the_questions_come_from_the_file_the_environment_names(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = vault / "Desk" / "❓ Open questions.md"
    named.parent.mkdir()
    named.write_text("- where did it move?\n", encoding="utf-8")
    monkeypatch.setenv("KBOAT_QUESTIONS_FILE", "Desk/❓ Open questions.md")
    out = _gather(vault, unread=False)
    assert [q["question"] for q in out["questions"]] == ["where did it move?"]


def test_a_missing_named_questions_file_is_not_made_up_for_by_the_default_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KBOAT_QUESTIONS_FILE", "Desk/gone.md")
    out = _gather(vault, unread=True)
    assert _where(out) == [("Desk/gone.md", "absent")]
    assert out["questions"] == []


def test_the_recent_notes_come_from_each_folder_the_environment_names(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for folder in ("Notes/Journal", "Desk", "Notes/Old"):
        (vault / folder).mkdir()
    _note(vault / "Notes" / "Journal" / "today.md", "newest\n", modified="2026-06-12")
    _note(vault / "Desk" / "topic.md", "oldest\n", modified="2026-06-01")
    _note(vault / "Notes" / "Old" / "past.md", "in a folder not named\n", modified="2026-06-12")
    monkeypatch.setenv("KBOAT_NOTES_DIRS", "Notes:Notes/Journal:Desk")
    out = _gather(vault, unread=False)
    # One newest-first list, not one per folder.
    assert [n["name"] for n in out["recent_notes"]] == ["today", "2026-06-04", "topic"]


@pytest.mark.parametrize("named", ["", ":", "Notes:"], ids=["empty", "separator", "trailing"])
def test_an_empty_name_among_the_folders_is_neither_the_vault_root_nor_no_folder(
    vault: Path, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    _note(vault / "at the root.md", "not one of the notes\n")
    monkeypatch.setenv("KBOAT_NOTES_DIRS", named)
    out = _gather(vault, unread=False)
    assert [n["name"] for n in out["recent_notes"]] == ["2026-06-04"]


def test_a_folder_the_environment_names_is_reported_where_it_is_not_one(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Named, so it was there to be read: silence would hide a mistyped or moved one.
    (vault / "Desk").write_text("a file\n", encoding="utf-8")
    monkeypatch.setenv("KBOAT_NOTES_DIRS", "Notes/Gone:Desk:Notes")
    out = _gather(vault, unread=False)
    assert _where(out) == [("Notes/Gone", "absent"), ("Desk", "not a directory")]
    assert [n["name"] for n in out["recent_notes"]] == ["2026-06-04"]


def test_a_note_with_a_named_property_true_is_not_read(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = vault / "Notes"
    _note(notes / "finished.md", "---\nproject-done: true\n---\nover\n")
    _note(notes / "dropped.md", "---\ndropped: true\n---\nover\n")
    _note(notes / "open.md", "---\nproject-done: false\ndropped:\n---\ngoing\n", "2026-06-05")
    monkeypatch.setenv("KBOAT_NOTES_SKIP_PROPERTIES", "project-done:dropped")
    out = _gather(vault, unread=False)
    assert [n["name"] for n in out["recent_notes"]] == ["open", "2026-06-04"]
    assert out["anomalies"] == []


def test_a_source_note_that_is_not_utf8_is_an_anomaly_and_not_a_dead_gather(vault: Path) -> None:
    (vault / "Sources" / "bad.md").write_bytes(b"---\ntype: source\ntitle: \xff\n---\n")
    out = _gather(vault, unread=False)
    assert [a["path"] for a in out["anomalies"]] == ["Sources/bad.md"]


def test_gather_reports_a_source_note_it_cannot_parse(vault: Path) -> None:
    # Dropped silently, the note would only be absent from a pick that reads whole.
    (vault / "Sources" / "broken.md").write_text("no frontmatter here\n", encoding="utf-8")
    out = _gather(vault, unread=False)
    assert [a["path"] for a in out["anomalies"]] == ["Sources/broken.md"]
    assert {c["slug"] for c in out["candidates"]} == {"web1", "web2"}


def test_an_unreadable_recent_note_is_an_anomaly_and_the_pick_still_runs(vault: Path) -> None:
    # The notes are the ambient signal the pick degrades over, so one that could
    # not be read is reported without marking a required input unread.
    _note(vault / "Notes" / "groceries.md", b"\xff\n", modified="2026-06-11")
    out = _gather(vault, unread=False)
    assert [a["path"] for a in out["anomalies"]] == ["Notes/groceries.md"]


@pytest.mark.parametrize(
    ("make", "word"),
    [
        (lambda q: q.unlink(), "absent"),
        (lambda q: q.write_bytes(b"- what about \xff\n"), "not UTF-8"),
        (lambda q: (q.unlink(), q.mkdir()), "not a file"),
        (lambda q: q.chmod(0o000), "refused"),
    ],
    ids=["absent", "not-utf8", "not-a-file", "refused"],
)
def test_a_questions_file_the_pick_cannot_read_is_a_required_input_unread(
    vault: Path, make: Callable[[Path], object], word: str
) -> None:
    # The backlog is the pick's deliberate signal: a pick made without it would
    # read exactly like one steered by it, so no way of losing it is an empty one.
    questions = vault / questions_file()
    make(questions)
    try:
        out = _gather(vault, unread=True)
    finally:
        if questions.is_file():
            questions.chmod(0o644)
    assert _where(out) == [(questions_file(), word)]
    assert out["questions"] == []
    assert {c["slug"] for c in out["candidates"]} == {"web1", "web2"}


def test_an_absent_notes_dir_is_silent_and_does_not_fail(vault: Path) -> None:
    for note in (vault / "Notes").iterdir():
        note.unlink()
    (vault / "Notes").rmdir()
    out = _gather(vault, unread=False)
    assert out["anomalies"] == []
    assert out["recent_notes"] == []


def test_a_notes_dir_the_os_will_not_list_is_reported_without_failing(vault: Path) -> None:
    notes = vault / "Notes"
    notes.chmod(0o000)
    try:
        out = _gather(vault, unread=False)
    finally:
        notes.chmod(0o755)
    assert _where(out) == [("Notes", "refused")]


def _absent_sources(vault: Path) -> None:
    for note in (vault / "Sources").iterdir():
        note.unlink()
    (vault / "Sources").rmdir()


@pytest.mark.parametrize("which", ["gather", "set_picks"])
def test_an_absent_sources_dir_is_reported_not_raised(vault: Path, which: str) -> None:
    _absent_sources(vault)
    out = _gather(vault, unread=True) if which == "gather" else _set(vault, [], unread=True)
    assert _where(out) == [("Sources", "absent")]


@pytest.mark.parametrize("which", ["gather", "set_picks"])
def test_a_vault_that_is_a_regular_file_reports_sources_as_not_a_directory(
    tmp_path: Path, which: str
) -> None:
    # The parent is the file — the route a `Sources` that is itself a file misses.
    vault = tmp_path / "vault"
    vault.write_text("mis-typed --vault\n", encoding="utf-8")
    out = _gather(vault, unread=True) if which == "gather" else _set(vault, [], unread=True)
    assert _where(out)[0] == ("Sources", "not a directory")


def test_a_sources_name_held_by_a_file_is_not_a_directory_to_set(vault: Path) -> None:
    _absent_sources(vault)
    (vault / "Sources").write_text("not a folder\n", encoding="utf-8")
    out = _set(vault, ["web1"], unread=True)
    assert _where(out) == [("Sources", "not a directory")]
    # Not "missing": nothing was read to be missing from.
    assert out["missing"] == []


@pytest.mark.parametrize("which", ["gather", "set_picks"])
def test_a_sources_dir_the_os_will_not_list_is_refused(vault: Path, which: str) -> None:
    sources = vault / "Sources"
    sources.chmod(0o000)
    try:
        out = _gather(vault, unread=True) if which == "gather" else _set(vault, [], unread=True)
    finally:
        sources.chmod(0o755)
    assert _where(out) == [("Sources", "refused")]


def test_an_unreadable_vault_root_is_not_reported_as_a_missing_sources(vault: Path) -> None:
    # `Sources/` is there and the root above it will not be traversed: an `is_dir()`
    # gate answered "no Sources/ directory" and ended the run with no JSON.
    vault.chmod(0o000)
    try:
        out = _gather(vault, unread=True)
    finally:
        vault.chmod(0o755)
    assert ("Sources", "refused") in _where(out)
    assert (questions_file(), "refused") in _where(out)


def test_gather_lookback_window_drops_stale_notes(vault: Path) -> None:
    # The fixture's only note is dated 2026-06-04; an 8-day-back date with a
    # 3-day window is out of scope, so no notes surface (candidates still do).
    out = _gather(vault, unread=False, lookback_days=3)
    assert out["recent_notes"] == []
    assert {c["slug"] for c in out["candidates"]} == {"web1", "web2"}


def test_gather_reads_a_locked_vault(vault: Path, brief_lock_wait: None) -> None:
    # Read-only, so it neither takes the lock nor waits on one.
    with vault_lock(vault):
        out = _gather(vault, unread=False)
    assert [c["slug"] for c in out["candidates"]] == ["web1", "web2"]


def test_set_marks_chosen_and_resets_rest(vault: Path) -> None:
    out = _set(vault, ["web1"])
    assert out["picked"] == ["web1"]
    assert out["reset"] == 4  # web2, kept, doc, reading1
    assert out["missing"] == []
    assert _fm(vault, "web1.md")["picked"] is True
    assert _fm(vault, "web2.md")["picked"] is False
    assert _fm(vault, "kept.md")["picked"] is False
    # The in-progress read is excluded from candidates yet still gets its stale
    # `picked` reset, since `set_picks` resets every source unconditionally.
    assert _fm(vault, "reading1.md")["picked"] is False


def test_set_reports_missing_slug(vault: Path) -> None:
    out = _set(vault, ["web1", "ghost"])
    assert out["picked"] == ["web1"]
    assert out["missing"] == ["ghost"]


def test_set_does_not_report_a_pick_no_reader_of_the_note_sees(vault: Path) -> None:
    # Two `picked` lines, and every reader takes the last. Rewriting the first would
    # leave the note reading `false` under a report that named it picked.
    note = vault / "Sources" / "web1.md"
    note.write_text(
        note.read_text(encoding="utf-8").replace(
            "picked: false\n", "picked: true\npicked: false\n"
        ),
        encoding="utf-8",
    )

    out = _set(vault, ["web1", "web2"])

    assert out["picked"] == ["web2"]
    assert out["missing"] == []
    assert [a["path"] for a in out["anomalies"]] == ["Sources/web1.md"]
    assert "picked" in out["anomalies"][0]["error"]
    assert parse_frontmatter(note.read_text(encoding="utf-8"))["picked"] is False


@pytest.mark.parametrize("held", ['"picked": true', "picked : true"])
def test_set_does_not_give_a_note_a_second_picked_line(vault: Path, held: str) -> None:
    # The note names `picked` in a shape the reader cannot decode. Inserting a plain
    # line beside it leaves the note naming the key twice, a fault of the pick's own
    # making that `kboat-validate` would then report.
    note = vault / "Sources" / "web2.md"
    before = note.read_text(encoding="utf-8").replace("picked: false\n", f"{held}\n")
    note.write_text(before, encoding="utf-8")

    out = _set(vault, [])

    assert [a["path"] for a in out["anomalies"]] == ["Sources/web2.md"]
    assert repeated_keys(note.read_text(encoding="utf-8")) == {}


def test_set_reports_a_picked_flag_it_could_not_write(vault: Path) -> None:
    # A `Sources/` that refuses new files fails the atomic rewrite of both notes whose
    # flag changes. Unreported, the new pick would be neither picked nor missing,
    # and the stale one would stand.
    sources = vault / "Sources"
    sources.chmod(0o555)
    try:
        out = _set(vault, ["web1"])
    finally:
        sources.chmod(0o755)
    assert out["picked"] == []
    assert out["missing"] == []
    paths = sorted(a["path"] for a in out["anomalies"])
    assert paths == ["Sources/reading1.md", "Sources/web1.md"]
    assert all(a["error"].startswith("picked write failed") for a in out["anomalies"])


def test_set_reports_a_note_that_turns_unreadable_between_load_and_write(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The vault lock is advisory, so a note can change between the load's read and the write's.
    real_read_text = Path.read_text
    reads: list[Path] = []

    def flaky_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == "web2.md":
            reads.append(self)
            if len(reads) > 1:  # the write loop's read, after `load_sources`'s
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return real_read_text(self, *args, **kwargs)  # ty: ignore[invalid-argument-type]

    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    out = _set(vault, ["web1"])
    assert [a["path"] for a in out["anomalies"]] == ["Sources/web2.md"]
    assert out["anomalies"][0]["error"].startswith("picked write failed")


def test_empty_slugs_clears_all(vault: Path) -> None:
    _set(vault, ["web1"])
    out = _set(vault, [])
    assert out["picked"] == []
    assert out["reset"] == 5
    assert _fm(vault, "web1.md")["picked"] is False


def test_the_picked_flag_goes_through_the_atomic_writer(vault: Path) -> None:
    # The flag is flipped by replacing the note, never by writing over it, so a
    # rewrite that stopped using `os.replace` would silently give up atomicity on
    # a note the routine touches every day.
    replaced: list[str] = []
    real_replace = os.replace

    def spy(src: object, dst: object) -> None:
        replaced.append(str(dst))
        real_replace(src, dst)  # ty: ignore[invalid-argument-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "replace", spy)
        _set(vault, ["web1"])

    sources = vault / "Sources"
    # Exactly the two notes whose `picked` changed — the new pick and the stale one
    # being cleared — and each of them by a replace rather than a write in place.
    assert sorted(replaced) == sorted([str(sources / "web1.md"), str(sources / "reading1.md")])
    assert _fm(vault, "web1.md")["picked"] is True
    assert _fm(vault, "reading1.md")["picked"] is False


def test_record_read_records_the_body_read_on_its_source(vault: Path) -> None:
    out: Any = record_read(vault, "web1", 4321, False)
    assert out["assessed"] is True
    assert out["anomalies"] == []
    fm = _fm(vault, "web1.md")
    assert fm["body_chars"] == "4321"
    assert fm["act_early"] == "no"


def test_a_later_record_rewrites_rather_than_adding_lines(vault: Path) -> None:
    record_read(vault, "web1", 4321, False)
    assert record_read(vault, "web1", 5000, True)["assessed"] is True
    text = (vault / "Sources" / "web1.md").read_text(encoding="utf-8")
    assert not repeated_keys(text)
    fm = parse_frontmatter(text)
    assert (fm["body_chars"], fm["act_early"]) == ("5000", "yes")


def test_a_record_for_a_slug_with_no_note_is_not_assessed(vault: Path) -> None:
    out: Any = record_read(vault, "ghost", 10, False)
    assert out["assessed"] is False
    assert [a["path"] for a in out["anomalies"]] == ["Sources/ghost.md"]
    assert not (vault / "Sources" / "ghost.md").exists()


def test_gather_carries_what_a_past_body_read_recorded(vault: Path) -> None:
    record_read(vault, "web1", 4321, False)
    by_slug = {c["slug"]: c for c in _gather(vault, unread=False)["candidates"]}
    assert (by_slug["web1"]["body_chars"], by_slug["web1"]["act_early"]) == (4321, "no")
    # Never read: nothing recorded, rather than a value a reader would act on.
    assert (by_slug["web2"]["body_chars"], by_slug["web2"]["act_early"]) == (None, None)


@pytest.mark.parametrize("act_early", [True, False])
def test_a_record_writes_values_every_yaml_reader_decodes_alike(
    vault: Path, act_early: bool
) -> None:
    record_read(vault, "web1", 4321, act_early)
    text = (vault / "Sources" / "web1.md").read_text(encoding="utf-8")
    loaded = yaml.safe_load(text.split("---\n")[1])
    word = "yes" if act_early else "no"
    assert loaded["act_early"] == word
    assert loaded["body_chars"] == 4321
    assert parse_frontmatter(text)["act_early"] == word


@pytest.mark.parametrize(
    ("name", "content"),
    [
        (
            "repeated",
            b"---\ntype: source\npicked: false\nact_early: no\nact_early: yes\n---\n",
        ),
        ("notutf8", b"---\ntype: source\ntitle: \xff\npicked: false\n---\n"),
    ],
)
def test_a_record_reports_a_note_it_cannot_write_and_leaves_it_alone(
    vault: Path, name: str, content: bytes
) -> None:
    path = vault / "Sources" / f"{name}.md"
    path.write_bytes(content)
    out: Any = record_read(vault, name, 10, False)
    assert out["assessed"] is False
    assert [a["path"] for a in out["anomalies"]] == [f"Sources/{name}.md"]
    assert path.read_bytes() == content
