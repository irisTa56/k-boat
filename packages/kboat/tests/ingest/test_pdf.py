"""Behavior tests for reading what a PDF calls itself (`kboat.ingest.pdf`)."""

import subprocess
from pathlib import Path

import pytest

from kboat.ingest.pdf import PdfHead, is_pdf_file, read_head

TITLED = Path(__file__).parent / "title.pdf"


def test_a_pdf_gives_its_title_and_its_first_page() -> None:
    head = read_head(TITLED)

    assert isinstance(head, PdfHead)
    assert head.title == "Fearless Pipelines"
    assert "A. Author, Example University" in head.first_page


def test_a_file_no_reader_can_take_says_why(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\n" + b"x" * 2_000)

    assert isinstance(read_head(broken), str)


def test_a_file_that_keeps_the_reader_busy_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*args: object, timeout: float, **_kw: object) -> None:
        raise subprocess.TimeoutExpired("reader", timeout)

    monkeypatch.setattr(subprocess, "run", hang)

    got = read_head(TITLED)

    assert isinstance(got, str) and "timed out" in got


@pytest.mark.parametrize(
    ("content", "usable"),
    [(b"%PDF-1.7\n" + b"x" * 2_000, True), (b"%PDF-1.7", False), (b"<html>" * 500, False)],
)
def test_a_usable_file_is_told_by_its_bytes(tmp_path: Path, content: bytes, usable: bool) -> None:
    path = tmp_path / "a.pdf"
    path.write_bytes(content)

    assert is_pdf_file(path) is usable
