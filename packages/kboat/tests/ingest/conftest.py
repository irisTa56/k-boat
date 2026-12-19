from pathlib import Path

import pytest

from .world import World


@pytest.fixture
def world(tmp_path: Path) -> World:
    (tmp_path / "Sources").mkdir()
    (tmp_path / "PDFs").mkdir()
    return World(tmp_path)
