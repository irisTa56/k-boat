"""The day's review under a fixed name, and what becomes of it once the day is over."""

from pathlib import Path

import pytest

from kboat.lock import vault_lock
from kboat.routine.run import run
from kboat.routine.verdict import ANOMALY

from .world import Launcher

YESTERDAY = "2026-12-24"
TODAY = "2026-12-25"
TOMORROW = "2026-12-26"


@pytest.fixture
def reviews(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("KBOAT_LATEST_REVIEW_NAME", "Reviews")
    made = tmp_path / "vault" / "Reviews"
    made.mkdir(parents=True)
    return made


def _run(reviews: Path, today: str = TODAY) -> str | None:
    return run(reviews.parent, today, Launcher(), wait_s=0.01, retry_s=0)


def _names(reviews: Path) -> list[str]:
    return sorted(path.name for path in reviews.iterdir())


def _text(reviews: Path, name: str = "Reviews") -> str:
    return (reviews / f"{name}.md").read_text(encoding="utf-8")


def test_the_day_s_review_has_the_fixed_name_and_says_its_day(reviews: Path) -> None:
    assert _run(reviews) is None
    assert _names(reviews) == ["Reviews.md"]
    assert _text(reviews).startswith(f"---\ndate: {TODAY}\ndone: false\n---\n\n## Reading\n")


def test_a_second_run_of_the_day_writes_to_the_same_note(reviews: Path) -> None:
    _run(reviews)
    _run(reviews)
    assert _names(reviews) == ["Reviews.md"]
    assert _text(reviews).count("## Run ") == 2


def test_the_first_run_of_a_day_gives_the_earlier_review_its_date(reviews: Path) -> None:
    _run(reviews)
    held = _text(reviews)
    assert _run(reviews, TOMORROW) is None
    assert _names(reviews) == [f"{TODAY}.md", "Reviews.md"]
    assert _text(reviews, TODAY) == held.replace("done: false", "done: true")
    assert f"\ndate: {TOMORROW}\n" in _text(reviews)
    assert _text(reviews).count("## Run ") == 1


def _held(day: str | None) -> str:
    dated = "" if day is None else f"date: {day}\n"
    return f"---\n{dated}done: false\n---\n\nmine\n"


def _put(reviews: Path, name: str, held: str) -> None:
    (reviews / f"{name}.md").write_text(held, encoding="utf-8")


def _needs(reviews: Path, name: str) -> str:
    """What the report in the note says needs a person."""
    return _text(reviews, name).partition("#### Needs a person\n")[2].partition("\n> [!")[0]


def test_a_date_that_is_taken_keeps_both_notes_and_is_told(reviews: Path) -> None:
    held = _held(YESTERDAY).replace("mine", "- [ ] mine")
    _put(reviews, "Reviews", held)
    _put(reviews, YESTERDAY, "x\n")

    assert _run(reviews) == ANOMALY
    # The day's note is there already, as it is after a distillation.
    assert _run(reviews) == ANOMALY

    assert (_text(reviews), _text(reviews, YESTERDAY)) == (held, "x\n")
    assert f"Reviews/{YESTERDAY}.md" in _needs(reviews, TODAY)
    assert '`kboat-notes`, "A fixed name for the day\'s note"' in _needs(reviews, TODAY)


@pytest.mark.parametrize("day", [None, "", "yesterday", "2026-13-45", TOMORROW])
def test_a_note_of_no_day_gone_by_is_left_as_it_is_and_told(reviews: Path, day: str | None) -> None:
    _put(reviews, "Reviews", _held(day))

    assert _run(reviews) == ANOMALY

    assert _names(reviews) == [f"{TODAY}.md", "Reviews.md"]
    assert _text(reviews) == _held(day)
    assert "Reviews/Reviews.md" in _needs(reviews, TODAY)


def test_the_earlier_review_is_renamed_once_its_date_is_free(reviews: Path) -> None:
    _put(reviews, "Reviews", _held(YESTERDAY))
    _put(reviews, YESTERDAY, "x\n")
    _run(reviews)
    (reviews / f"{YESTERDAY}.md").unlink()

    assert _run(reviews) is None
    # The note the day began in goes on under the fixed name.
    assert _names(reviews) == [f"{YESTERDAY}.md", "Reviews.md"]
    assert _text(reviews).count("## Run ") == 2


def test_a_name_set_partway_through_a_day_makes_it_no_second_note(
    reviews: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KBOAT_LATEST_REVIEW_NAME")
    _run(reviews)
    monkeypatch.setenv("KBOAT_LATEST_REVIEW_NAME", "Reviews")
    assert _run(reviews) is None
    assert _names(reviews) == ["Reviews.md"]
    assert _text(reviews).count("## Run ") == 2


@pytest.mark.parametrize("held", [_held(None), "mine\n"], ids=["no date", "no frontmatter"])
def test_a_dated_note_of_the_day_that_does_not_say_so_keeps_its_name(
    reviews: Path, held: str
) -> None:
    _put(reviews, TODAY, held)
    assert _run(reviews) is None
    assert _run(reviews) is None
    assert _names(reviews) == [f"{TODAY}.md"]
    assert _text(reviews, TODAY).count("## Run ") == 2


@pytest.mark.parametrize("blank", ["", "\n  \n"])
def test_a_note_with_nothing_in_it_gives_the_date_up(reviews: Path, blank: str) -> None:
    held = _held(YESTERDAY).replace("mine", "- [ ] mine")
    _put(reviews, "Reviews", held)
    _put(reviews, YESTERDAY, blank)
    assert _run(reviews) is None
    assert _names(reviews) == [f"{YESTERDAY}.md", "Reviews.md"]
    assert _text(reviews, YESTERDAY) == held


def test_an_empty_note_made_from_a_link_to_the_day_does_not_take_the_day_over(
    reviews: Path,
) -> None:
    _run(reviews)
    _put(reviews, TODAY, "")
    _run(reviews)
    assert _text(reviews, TODAY) == ""
    assert _text(reviews).count("## Run ") == 2


@pytest.mark.parametrize("held", ["not utf-8", "nothing", "a dangling link", "a folder"])
def test_a_fixed_name_that_holds_no_note_to_read_is_left_and_told(reviews: Path, held: str) -> None:
    path = reviews / "Reviews.md"
    if held == "not utf-8":
        path.write_bytes(b"\xff\n")
    elif held == "nothing":
        path.touch()
    elif held == "a dangling link":
        path.symlink_to(reviews / "nowhere.md")
    else:
        path.mkdir()
    before = path.lstat()

    assert _run(reviews) == ANOMALY

    assert (path.lstat().st_ino, path.lstat().st_mode) == (before.st_ino, before.st_mode)
    assert "Reviews/Reviews.md" in _needs(reviews, TODAY)


def test_a_dangling_link_at_the_date_is_not_replaced(reviews: Path) -> None:
    _put(reviews, "Reviews", _held(YESTERDAY))
    (reviews / f"{YESTERDAY}.md").symlink_to(reviews / "nowhere.md")
    assert _run(reviews) == ANOMALY
    assert (reviews / f"{YESTERDAY}.md").is_symlink()
    assert "date: 2026-12-24" in _text(reviews)


@pytest.mark.parametrize("name", ["Reviews/Reviews", "Reviews.md", YESTERDAY])
def test_a_variable_that_is_no_name_for_the_note_is_told(
    reviews: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("KBOAT_LATEST_REVIEW_NAME", name)
    assert _run(reviews) == ANOMALY
    assert _names(reviews) == [f"{TODAY}.md"]
    assert "KBOAT_LATEST_REVIEW_NAME" in _needs(reviews, TODAY)


def test_an_empty_variable_is_none(reviews: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBOAT_LATEST_REVIEW_NAME", "")
    assert _run(reviews) is None
    assert _names(reviews) == [f"{TODAY}.md"]
    assert _text(reviews, TODAY).startswith(f"---\ndate: {TODAY}\ndone: false\n---\n")


def test_a_review_the_rename_took_off_the_fixed_name_waits_for_its_boxes(reviews: Path) -> None:
    held = _held(YESTERDAY).replace("mine", "- [ ] mine")
    _put(reviews, "Reviews", held)
    _put(reviews, "2026-12-20", _held(None))
    assert _run(reviews) is None
    assert _text(reviews, YESTERDAY) == held
    assert "\ndone: true\n" in _text(reviews, "2026-12-20")


def test_a_run_shut_out_of_the_vault_renames_nothing(reviews: Path) -> None:
    _put(reviews, "Reviews", _held(YESTERDAY))
    with vault_lock(reviews.parent):
        assert _run(reviews) == ANOMALY
    assert _names(reviews) == ["Reviews.md"]
    assert _text(reviews) == _held(YESTERDAY)


def test_a_review_that_says_it_is_of_the_day_stays_on_the_list_once_the_name_is_unset(
    reviews: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(reviews)
    monkeypatch.delenv("KBOAT_LATEST_REVIEW_NAME")
    _run(reviews)
    assert "\ndone: false\n" in _text(reviews)
    _run(reviews, TOMORROW)
    assert "\ndone: true\n" in _text(reviews)
