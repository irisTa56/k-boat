"""Behavior tests for the infographic a distillation brings into the vault."""

import struct
import zlib
from collections.abc import Callable
from pathlib import Path

import pytest

from kboat.distill import picture

from .test_run import Judge, run
from .world import SLUG, URL, Account, World, extraction, reconciliation

EMBED = f"Source: {URL}\n\n> [!info]- Infographic\n> ![[{SLUG}.jpg]]\n\n#### Basic Memory Report\n"


def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    rows = (b"\0" + b"\x80\x20\x40" * width) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def account() -> Account:
    account = Account()
    account.picture = png(2000, 1000)
    return account


@pytest.fixture
def reduced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool in `sips`'s place, for a machine that has none: it writes to its last argument."""
    tool = tmp_path / "sips"
    tool.write_text('#!/bin/sh\nfor last; do :; done\nprintf reduced > "$last"\n', encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr(picture, "SIPS", str(tool))


def saved(world: World) -> Path:
    return world.vault / "Infographics" / f"{SLUG}.jpg"


@pytest.mark.skipif(not Path(picture.SIPS).exists(), reason="sips is macOS's own")
def test_the_infographic_is_saved_as_a_small_jpeg(world: World, account: Account) -> None:
    report = run(world, account)

    assert (report["outcome"], report["warnings"]) == ("distilled", [])
    held = saved(world).read_bytes()
    assert held.startswith(b"\xff\xd8")
    # The frame header of a baseline JPEG: its height, then its width.
    at = held.index(b"\xff\xc0")
    assert struct.unpack(">HH", held[at + 5 : at + 9]) == (800, 1600)


@pytest.mark.usefixtures("reduced")
def test_the_review_shows_the_infographic_folded(world: World, account: Account) -> None:
    run(world, account)
    assert saved(world).read_bytes() == b"reduced"
    assert EMBED in world.review.read_text(encoding="utf-8")


def test_a_notebook_without_one_is_distilled_with_no_word_of_it(
    world: World, account: Account
) -> None:
    account.picture = None
    report = run(world, account)
    assert (report["outcome"], report["warnings"]) == ("distilled", [])
    assert "Infographic" not in world.review.read_text(encoding="utf-8")
    assert not saved(world).exists()


def _refused(world: World, account: Account, patch: pytest.MonkeyPatch) -> None:
    account.failing.add("infographic")


def _cookies_missing(world: World, account: Account, patch: pytest.MonkeyPatch) -> None:
    account.failing.add("infographic cookies")


def _no_folder(world: World, account: Account, patch: pytest.MonkeyPatch) -> None:
    saved(world).parent.rmdir()


def _tool_fails(world: World, account: Account, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(picture, "SIPS", "/usr/bin/false")


def _no_tool(world: World, account: Account, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(picture, "SIPS", "/no/such/tool")


@pytest.mark.usefixtures("reduced")
@pytest.mark.parametrize(
    "change",
    [_refused, _cookies_missing, _no_folder, _tool_fails, _no_tool],
)
def test_an_infographic_that_cannot_be_had_holds_nothing_back_and_is_told(
    world: World,
    account: Account,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[World, Account, pytest.MonkeyPatch], None],
) -> None:
    change(world, account, monkeypatch)

    report = run(world, account)

    assert report["outcome"] == "distilled"
    [warning] = report["warnings"]
    assert "infographic" in warning
    assert "Infographic" not in world.review.read_text(encoding="utf-8")
    # Nor is a folder the vault lacks made for it.
    assert not saved(world).exists()


@pytest.mark.usefixtures("reduced")
def test_an_infographic_finished_while_the_model_judges_is_saved(
    world: World, account: Account
) -> None:
    # Still being made when the distillation starts.
    account.failing.add("infographic")
    judge = Judge(
        extraction(),
        reconciliation(),
        meanwhile=lambda: account.failing.discard("infographic"),
    )

    report = run(world, account, judge=judge)

    assert report["outcome"] == "distilled", report
    assert saved(world).exists(), report["warnings"]
    assert saved(world).read_bytes() == b"reduced"
    assert EMBED in world.review.read_text(encoding="utf-8")


@pytest.mark.usefixtures("reduced")
def test_a_dry_run_saves_none(world: World, account: Account) -> None:
    run(world, account, dry_run=True)
    assert not saved(world).exists()
