"""A phase's time limit that passes once the phase is where a test wants it cut off."""

import subprocess
import time
from pathlib import Path

import pytest

# What a test that calls `pass_limit_once_written` gives `launch`.
LIMIT = 30.0


def written(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def pass_limit_once_written(monkeypatch: pytest.MonkeyPatch, path: Path) -> list[float | None]:
    """Have `LIMIT` pass as soon as the phase has written `path`, and return a list that takes
    the length of each wait after that one, as `launch` asks for it.

    A limit by the clock would have to outlast the start of an interpreter on a busy machine,
    and be waited out on every other. Only the first wait of each process is cut short, so
    the grace and the wait after the kill are `launch`'s own. The first has to be for `LIMIT`,
    or a wrong limit would be cut short like the right one.
    """

    later: list[float | None] = []

    class Limited(subprocess.Popen[str]):
        limited = False

        def communicate(
            self, input: str | None = None, timeout: float | None = None
        ) -> tuple[str, str]:
            if not self.limited:
                self.limited = True
                assert timeout == LIMIT
                until = time.monotonic() + LIMIT
                while not written(path) and time.monotonic() < until:
                    time.sleep(0.01)
                timeout = 0.05
            else:
                later.append(timeout)
            return super().communicate(input, timeout)

    monkeypatch.setattr("kboat.routine.phase.subprocess.Popen", Limited)
    return later
