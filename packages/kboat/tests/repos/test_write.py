"""Tests for `write_note` — the translation from a gather record to a `REPO` upsert.

The write contract itself (merge, stamps, body preservation, the collision
check) is `upsert`'s and is tested in `tests/test_upsert.py`; what is checked
here is that a repo record reaches it intact.
"""

from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from kboat.frontmatter import parse_frontmatter
from kboat.naming import note_slug
from kboat.repos.gather import github_fields
from kboat.repos.write import Classification, write_note
from kboat.schema import REPO
from kboat.validate.core import check_note

# The writer verifies a record's slug against its `url`, so the fixture names the
# note the way `gather` does — through the one oracle.
URL = "https://github.com/google/A2A"
SLUG = note_slug(URL)

RECORD: dict[str, Any] = {
    "slug": SLUG,
    "url": URL,
    "title": "google/A2A",
    "fields": {
        "homepage": "https://a2a-protocol.org/",
        "description": "An open protocol: agents talk.",
        "language": ["Shell"],
        "topics": ["a2a", "agents"],
        "stars": 100,
        "archived": False,
        "created_at": "2025-03-25",
        "last_commit": "2026-05-01",
        "license": "apache-2.0",
        "status": "recent",
    },
    "readme_error": None,
}
JUDGED = Classification("framework", ("ai-agents",), "エージェント間通信のプロトコル。")


def _note(vault: Path) -> Path:
    return vault / "Repos" / f"{SLUG}.md"


def test_write_creates_note(tmp_path: Path) -> None:
    result = write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    assert result["status"] == "created"
    note = _note(tmp_path).read_text()
    fm = parse_frontmatter(note)
    assert fm["type"] == "repo"
    assert fm["role"] == "framework"
    assert fm["status"] == "recent"
    assert fm["reading"] is False  # the always-present booleans the Bases filter on
    assert fm["gone"] is False
    assert fm["added_date"] == "2026-06-06"
    assert fm["refreshed_date"] == "2026-06-06"
    assert fm["stars"] == "100"  # the parser returns scalars as strings
    assert fm["archived"] is False
    assert 'description: "An open protocol: agents talk."' in note  # quoted, valid YAML
    assert "topics: [a2a, agents]" in note  # repo lists render inline, one line each
    assert "domain: [ai-agents]" in note
    assert note.rstrip().endswith("## Notes")  # somewhere to put notes, still empty


def test_a_record_whose_readme_fetch_failed_writes_a_note_marked_unavailable(
    tmp_path: Path,
) -> None:
    # The classification was made from the metadata alone, and the note is the
    # only place that survives the run, so the note has to say so.
    write_note(
        {**RECORD, "readme_error": "HTTP 403: rate limited"},
        JUDGED,
        tmp_path,
        today_iso="2026-06-06",
    )

    note = _note(tmp_path).read_text()
    fm = parse_frontmatter(note)
    assert fm["readme"] == "unavailable"
    # The mark is the fact of the failure; `gh`'s message is untrusted text and
    # stays out of the vault.
    assert "rate limited" not in note
    assert check_note("repo", dict(fm), f"Repos/{SLUG}.md") == []


def test_a_record_whose_readme_was_fetched_writes_a_note_marked_fetched(tmp_path: Path) -> None:
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")

    assert parse_frontmatter(_note(tmp_path).read_text())["readme"] == "fetched"


def test_cataloguing_a_repo_again_marks_the_note_for_the_new_classification(
    tmp_path: Path,
) -> None:
    # A second write re-judges `role`/`domain`/`summary`, so the mark follows the
    # record that judged them rather than the one before.
    write_note(
        {**RECORD, "readme_error": "HTTP 404: Not Found"}, JUDGED, tmp_path, today_iso="2026-06-06"
    )
    write_note(RECORD, JUDGED, tmp_path, today_iso="2027-01-01")

    assert parse_frontmatter(_note(tmp_path).read_text())["readme"] == "fetched"


@pytest.mark.parametrize(
    "description",
    [
        "true",  # would parse as bool without quoting
        "- 1: a, b",  # leading dash + colon + comma
        'He said "hi" to all',  # embedded double quotes
        r"path C:\Users\x and a \ slash",  # embedded backslashes
        '"',  # a lone quote
        "ends with backslash \\",
        "tag: #grounded, value",
        "tabbed\tdescription",  # interior tab — bare YAML would reject the line
    ],
)
def test_a_github_description_survives_the_round_trip(tmp_path: Path, description: str) -> None:
    # A GitHub `description` is arbitrary text on the note's most YAML-hostile
    # line, and it is written unattended — a shape that breaks the block would
    # take the whole note out of the Repos Base.
    write_note(
        {**RECORD, "fields": {**RECORD["fields"], "description": description}},
        JUDGED,
        tmp_path,
        today_iso="2026-06-06",
    )
    assert parse_frontmatter(_note(tmp_path).read_text())["description"] == description


def test_write_update_preserves_body_reading_and_added_date(tmp_path: Path) -> None:
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    path = _note(tmp_path)
    # Simulate the human editing the body and checking `reading`.
    path.write_text(
        path.read_text().replace("reading: false", "reading: true") + "\nmy hand notes\n"
    )

    bumped = {**RECORD, "fields": {**RECORD["fields"], "stars": 999}}
    judged = replace(JUDGED, summary="新しい要約。")
    result = write_note(bumped, judged, tmp_path, today_iso="2027-01-01")
    assert result["status"] == "updated"
    note = path.read_text()
    fm = parse_frontmatter(note)
    assert fm["stars"] == "999"  # refreshed
    assert fm["reading"] is True  # preserved
    assert fm["added_date"] == "2026-06-06"  # original kept, not bumped to 2027
    assert fm["refreshed_date"] == "2027-01-01"
    assert "summary: 新しい要約。" in note
    assert "my hand notes" in note  # body preserved


def test_cataloguing_a_repository_ticked_gone_again_clears_the_tick_and_says_so(
    tmp_path: Path,
) -> None:
    # A record reaches the writer only after `gather` found GitHub showing the
    # repository, so the tick is false by then; left in place, every refresh would
    # skip the repository the human just catalogued again, and nothing would say so.
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    path = _note(tmp_path)
    path.write_text(path.read_text().replace("gone: false", "gone: true"))

    result = write_note(RECORD, JUDGED, tmp_path, today_iso="2027-01-01")

    assert result["status"] == "updated"
    assert result["gone_cleared"] is True
    assert parse_frontmatter(path.read_text())["gone"] is False


def test_a_write_to_a_note_not_ticked_gone_reports_no_clearing(tmp_path: Path) -> None:
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")

    assert "gone_cleared" not in write_note(RECORD, JUDGED, tmp_path, today_iso="2027-01-01")


def test_a_refused_write_clears_nothing(tmp_path: Path) -> None:
    # A note at the slug that is not this repository is refused, so neither its
    # tick nor the report may claim a clearing that never landed.
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    path = _note(tmp_path)
    path.write_text(
        path.read_text()
        .replace("gone: false", "gone: true")
        .replace(f"url: {URL}", "url: https://github.com/someone/else")
    )

    result = write_note(RECORD, JUDGED, tmp_path, today_iso="2027-01-01")

    assert result["status"] == "collision"
    assert "gone_cleared" not in result
    assert parse_frontmatter(path.read_text())["gone"] is True


def test_write_update_keeps_prose_above_the_notes_section(tmp_path: Path) -> None:
    # `## Notes` is the writer's section; anything above it is the human's and
    # is not pulled down into it.
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    path = _note(tmp_path)
    path.write_text(path.read_text().replace("## Notes", "why I saved this\n\n## Notes\n\nverdict"))

    write_note(RECORD, JUDGED, tmp_path, today_iso="2027-01-01")

    assert path.read_text().rstrip().endswith("why I saved this\n\n## Notes\n\nverdict")


def test_write_collision_refuses_overwrite(tmp_path: Path) -> None:
    # Same slug, different repo url → 48-bit collision; must not overwrite. No
    # pair of URLs hashes alike, so the clash is staged: this repo's note is
    # moved onto the slug the other one names.
    clone = "https://github.com/evil/clone"
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    _note(tmp_path).rename(tmp_path / "Repos" / f"{note_slug(clone)}.md")
    other = {
        **RECORD,
        "slug": note_slug(clone),
        "url": clone,
        "title": "evil/clone",
    }
    result = write_note(other, JUDGED, tmp_path, today_iso="2026-06-06")
    assert result["status"] == "collision"
    assert result["reason"] == "identity_differs"
    # Original note untouched.
    note = tmp_path / "Repos" / f"{note_slug('https://github.com/evil/clone')}.md"
    assert parse_frontmatter(note.read_text())["title"] == "google/A2A"


def test_write_refuses_a_url_it_cannot_compare(tmp_path: Path) -> None:
    # A `url` hand-edited into a list (two clicks in Obsidian) decodes fine and
    # still cannot be matched against a string, so nothing shows the note to be
    # this repo — not even the record naming the very URL it was written from.
    # The check exists to refuse, so it fails closed rather than writing over
    # whatever is there.
    write_note(RECORD, JUDGED, tmp_path, today_iso="2026-06-06")
    path = _note(tmp_path)
    path.write_text(path.read_text().replace(f"url: {RECORD['url']}", f"url:\n  - {RECORD['url']}"))
    before = path.read_text()

    result = write_note(RECORD, JUDGED, tmp_path, today_iso="2027-01-01")

    assert result["status"] == "collision"
    assert result["reason"] == "unreadable_identity"
    assert path.read_text() == before


def test_every_field_gather_produces_is_one_the_note_declares(tmp_path: Path) -> None:
    # `upsert` appends a field the schema does not know, so one added to `github_fields`
    # alone would reach the notes undeclared.
    record = {**RECORD, "fields": github_fields({}, today=date(2026, 6, 6))}

    write_note(record, JUDGED, tmp_path, today_iso="2026-06-06")

    fm = parse_frontmatter(_note(tmp_path).read_text())
    assert set(fm) == {f.name for f in REPO.fields}
    assert check_note("repo", dict(fm), f"Repos/{SLUG}.md") == []
