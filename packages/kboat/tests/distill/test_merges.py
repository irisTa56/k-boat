"""What becomes of a merge candidate once its reader has chosen: `kboat-distill merges`
and `kboat-distill merged`."""

import json
from pathlib import Path
from typing import Any

import pytest

from kboat.distill import __main__ as cli
from kboat.lock import vault_lock

TODAY = "2027-01-05"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    (tmp_path / "Reviews").mkdir()
    return tmp_path


def candidate(name: str, merge: str = " ", keep: str = " ", after: str = "") -> str:
    return f"- `merge candidate:` {name}\n  - [{merge}] merge\n  - [{keep}] keep separate\n{after}"


def review(vault: Path, name: str, *candidates: str) -> Path:
    path = vault / "Reviews" / name
    head = "---\ndate: 2026-12-20\ndone: true\n---\n\n#### To check\n\n"
    path.write_text(f"{head}{''.join(candidates)}\nmy own words\n", encoding="utf-8")
    return path


def listed(vault: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    code = cli.main(["--vault", str(vault), "merges"])
    return code, json.loads(capsys.readouterr().out)


def merged(vault: Path, name: str, text: str) -> int:
    return cli.main(["--vault", str(vault), "merged", name, text, "--today", TODAY])


def test_the_candidates_chosen_to_be_merged_are_listed_from_every_review(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    review(
        vault,
        "2026-12-20.md",
        candidate("A and B", merge="x"),
        candidate("undecided"),
        candidate("apart", keep="x"),
        candidate("both", merge="x", keep="x"),
        candidate("past", merge="x", after="  - merged 2026-12-22\n"),
    )
    review(vault, "Reviews.md", candidate("C and D", merge="x"))

    assert listed(vault, capsys) == (
        0,
        {
            "chosen": [
                {"review": "2026-12-20.md", "candidate": "A and B"},
                {"review": "Reviews.md", "candidate": "C and D"},
            ],
            "unread": [],
        },
    )


def test_a_review_that_cannot_be_read_is_told_beside_the_others(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (vault / "Reviews" / "2026-12-19.md").write_bytes(b"\xff")
    review(vault, "2026-12-20.md", candidate("A and B", merge="x"))
    code, told = listed(vault, capsys)
    assert code == 1
    assert [c["candidate"] for c in told["chosen"]] == ["A and B"]
    assert [u["path"] for u in told["unread"]] == ["Reviews/2026-12-19.md"]


def test_a_folder_that_is_not_there_is_told_as_unread(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (vault / "Reviews").rmdir()
    code, told = listed(vault, capsys)
    assert (code, told["chosen"], [u["path"] for u in told["unread"]]) == (1, [], ["Reviews"])


def test_a_merged_candidate_says_when_and_is_listed_no_more(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = review(
        vault, "2026-12-20.md", candidate("A and B", merge="x"), candidate("C and D", merge="x")
    )
    held = path.read_text(encoding="utf-8")

    assert merged(vault, "2026-12-20.md", "A and B") == 0

    was = candidate("A and B", merge="x")
    assert path.read_text(encoding="utf-8") == held.replace(was, f"{was}  - merged {TODAY}\n")
    capsys.readouterr()
    _, told = listed(vault, capsys)
    assert [c["candidate"] for c in told["chosen"]] == ["C and D"]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("2026-12-20.md", "undecided"),
        ("2026-12-20.md", "no such"),
        ("2026-12-21.md", "A and B"),
        ("../elsewhere.md", "A and B"),
    ],
)
def test_what_is_no_candidate_chosen_to_be_merged_is_refused(
    vault: Path, name: str, text: str
) -> None:
    path = review(vault, "2026-12-20.md", candidate("undecided"), candidate("A and B", merge="x"))
    (vault / "elsewhere.md").write_text(candidate("A and B", merge="x"), encoding="utf-8")
    held = path.read_text(encoding="utf-8"), (vault / "elsewhere.md").read_text(encoding="utf-8")
    with pytest.raises(SystemExit) as ended:
        merged(vault, name, text)
    assert ended.value.code == 2
    now = path.read_text(encoding="utf-8"), (vault / "elsewhere.md").read_text(encoding="utf-8")
    assert now == held


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_vault_another_run_holds_is_not_written(vault: Path) -> None:
    path = review(vault, "2026-12-20.md", candidate("A and B", merge="x"))
    held = path.read_text(encoding="utf-8")
    with vault_lock(vault):
        assert merged(vault, "2026-12-20.md", "A and B") == 1
    assert path.read_text(encoding="utf-8") == held
