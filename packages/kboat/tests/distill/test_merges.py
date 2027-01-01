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


def ids(vault: Path, capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    """The id of each candidate `merges` lists, by its text."""
    return {c["candidate"]: c["id"] for c in listed(vault, capsys)[1]["chosen"]}


def merged(vault: Path, which: str) -> int:
    return cli.main(["--vault", str(vault), "merged", which, "--today", TODAY])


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

    code, told = listed(vault, capsys)
    assert (code, told["unread"]) == (0, [])
    assert [(c["review"], c["candidate"]) for c in told["chosen"]] == [
        ("2026-12-20.md", "A and B"),
        ("Reviews.md", "C and D"),
    ]


def test_an_id_holds_nothing_a_shell_acts_on(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    review(vault, "2026-12-20.md", candidate("Little's law and '$(touch x)'", merge="x"))
    (which,) = ids(vault, capsys).values()
    assert which.isalnum()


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


def test_a_folder_whose_name_is_taken_is_not_told_as_absent(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (vault / "Reviews").rmdir()
    (vault / "Reviews").symlink_to(vault / "nowhere")
    (unread,) = listed(vault, capsys)[1]["unread"]
    assert unread["error"].startswith("not a directory")


def test_a_merged_candidate_says_when_and_is_listed_no_more(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = review(
        vault, "2026-12-20.md", candidate("A and B", merge="x"), candidate("C and D", merge="x")
    )
    held = path.read_text(encoding="utf-8")

    assert merged(vault, ids(vault, capsys)["A and B"]) == 0

    was = candidate("A and B", merge="x")
    assert path.read_text(encoding="utf-8") == held.replace(was, f"{was}  - merged {TODAY}\n")
    assert list(ids(vault, capsys)) == ["C and D"]


def test_a_candidate_is_found_by_its_id_wherever_it_stands_by_then(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = review(vault, "Reviews.md", candidate("A and B", merge="x"))
    which = ids(vault, capsys)["A and B"]
    path.rename(path.with_name("2026-12-20.md"))
    review(vault, "2026-12-24.md", candidate("A and B", merge="x"))

    assert merged(vault, which) == 0

    for name in ("2026-12-20.md", "2026-12-24.md"):
        assert f"  - merged {TODAY}\n" in (vault / "Reviews" / name).read_text(encoding="utf-8")


def test_an_id_of_no_candidate_waiting_to_be_merged_is_refused(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = review(vault, "2026-12-20.md", candidate("A and B", merge="x"))
    which = ids(vault, capsys)["A and B"]
    held = path.read_text(encoding="utf-8").replace("[x] merge", "[ ] merge")
    path.write_text(held, encoding="utf-8")
    with pytest.raises(SystemExit) as ended:
        merged(vault, which)
    assert ended.value.code == 2
    assert path.read_text(encoding="utf-8") == held


def ended_with(vault: Path, which: str) -> str | int | None:
    """The exit status of `merged`, whether returned or raised as `SystemExit`."""
    try:
        return merged(vault, which)
    except SystemExit as ended:
        return ended.code


def test_a_candidate_only_in_a_review_that_cannot_be_read_is_not_said_to_be_nowhere(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = review(vault, "2026-12-19.md", candidate("A and B", merge="x"))
    which = ids(vault, capsys)["A and B"]
    held = path.read_bytes() + b"\xff"
    path.write_bytes(held)

    code = ended_with(vault, which)

    told = capsys.readouterr().err
    assert code not in (0, 2), told
    assert path.name in told
    assert path.read_bytes() == held


def test_a_merge_is_not_a_full_success_where_a_review_cannot_be_read(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unread = review(vault, "2026-12-19.md", candidate("A and B", merge="x"))
    read = review(vault, "2026-12-20.md", candidate("A and B", merge="x"))
    which = ids(vault, capsys)["A and B"]
    unread.write_bytes(unread.read_bytes() + b"\xff")

    code = ended_with(vault, which)

    assert f"  - merged {TODAY}\n" in read.read_text(encoding="utf-8")
    told = capsys.readouterr().err
    assert code not in (0, 2), told
    assert unread.name in told


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_vault_another_run_holds_is_not_written(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = review(vault, "2026-12-20.md", candidate("A and B", merge="x"))
    which = ids(vault, capsys)["A and B"]
    held = path.read_text(encoding="utf-8")
    with vault_lock(vault):
        assert merged(vault, which) == 1
    assert path.read_text(encoding="utf-8") == held


def written(first: str = "", merge: str = "", between: str = "", keep: str = "") -> str:
    """A candidate with what its reader wrote: `merge` and `keep` after a box's label, `first`
    and `between` as lines of their own above each box, and `{m}` and `{k}` for the two ticks.
    """
    return (
        f"- `merge candidate:` {{name}}\n{first}"
        f"  - [{{m}}] merge{merge}\n{between}"
        f"  - [{{k}}] keep separate{keep}\n"
    )


WRITTEN = [
    pytest.param(written(merge=" (keep the title A)"), id="words after merge"),
    pytest.param(written(merge="（A を残す）"), id="japanese directly after merge"),  # noqa: RUF001
    pytest.param(written(keep=" (not this)"), id="words after keep separate"),
    pytest.param(written(keep="（これではない）"), id="japanese directly after keep separate"),  # noqa: RUF001
    pytest.param(written(first="  - A is the older one\n"), id="an item under the first line"),
    pytest.param(written(first="  A is the older one\n"), id="a line under the first line"),
    pytest.param(written(between="    - keep the title A\n"), id="an item under a box"),
    pytest.param(written(between="  keep the title A\n"), id="a line between the boxes"),
    pytest.param(written(between="\n"), id="a blank line between the boxes"),
    pytest.param(written(first="A is the older one\n"), id="an unindented line above the boxes"),
    pytest.param(written(first="- A is the older one\n"), id="an unindented item above the boxes"),
    pytest.param(written(between="keep the title A\n"), id="an unindented line between the boxes"),
    pytest.param(written(between="\nkeep the title A\n\n"), id="a paragraph between the boxes"),
]
WRITTEN_BELOW = pytest.param(
    written() + "    - keep the title A\n", id="an item under the last box"
)


def assert_recorded(held: str, now: str) -> None:
    """`now` says once that a merge was made, and holds every line of `held` in its order."""
    assert now.count(f"merged {TODAY}") == 1
    rest = iter(now.splitlines())
    assert all(line in rest for line in held.splitlines()), now


@pytest.mark.parametrize("shape", [*WRITTEN, WRITTEN_BELOW])
def test_a_candidate_its_reader_wrote_in_is_listed_and_then_recorded_as_merged(
    vault: Path, capsys: pytest.CaptureFixture[str], shape: str
) -> None:
    path = review(vault, "2026-12-20.md", shape.format(name="A and B", m="x", k=" "))
    held = path.read_text(encoding="utf-8")
    found = ids(vault, capsys)
    assert list(found) == ["A and B"]

    assert merged(vault, found["A and B"]) == 0

    assert_recorded(held, path.read_text(encoding="utf-8"))
    assert ids(vault, capsys) == {}


@pytest.mark.parametrize("shape", [*WRITTEN, WRITTEN_BELOW])
@pytest.mark.parametrize(
    ("merge", "keep"), [(" ", " "), ("x", "x"), (" ", "x")], ids=["neither", "both", "keep"]
)
def test_a_candidate_its_reader_wrote_in_is_not_listed_unless_merge_alone_is_ticked(
    vault: Path, capsys: pytest.CaptureFixture[str], shape: str, merge: str, keep: str
) -> None:
    review(vault, "2026-12-20.md", shape.format(name="A and B", m=merge, k=keep))
    assert ids(vault, capsys) == {}


@pytest.mark.parametrize("shape", [pytest.param(written(), id="as offered"), *WRITTEN])
@pytest.mark.parametrize("at", [0, 1, 2], ids=["first", "middle", "last"])
def test_an_answer_is_read_from_its_own_candidate_only(
    vault: Path, capsys: pytest.CaptureFixture[str], shape: str, at: int
) -> None:
    names = ["A and B", "C and D", "E and F"]
    chosen_one = names[at]
    path = review(
        vault,
        "2026-12-20.md",
        *(shape.format(name=n, m="x" if n == chosen_one else " ", k=" ") for n in names),
    )
    held = path.read_text(encoding="utf-8")
    found = ids(vault, capsys)
    assert list(found) == [chosen_one]

    assert merged(vault, found[chosen_one]) == 0

    assert_recorded(held, path.read_text(encoding="utf-8"))
    assert ids(vault, capsys) == {}
