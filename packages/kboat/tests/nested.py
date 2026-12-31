"""A pytest run of its own under this suite's `conftest.py` and config, for a test of either."""

import shutil
import subprocess
import sys
from pathlib import Path

_TESTS = Path(__file__).parent
_CONFIG = _TESTS.parent / "pyproject.toml"


def run_nested(folder: Path, code: str, *, workers: int) -> tuple[int, str]:
    """Run `code` as a test module in `folder`, and return the exit status and the output."""
    shutil.copy(_TESTS / "conftest.py", folder)
    module = folder / "test_nested.py"
    module.write_text(code, encoding="utf-8")

    command = [sys.executable, "-m", "pytest", "-n", str(workers), "--no-cov"]
    command += ["-p", "no:cacheprovider", "-c", str(_CONFIG), "--rootdir", str(folder)]
    # Without it pytest takes the config's folder, and so lists every folder above `folder`,
    # the system's temporary one with all it holds among them.
    command += ["--confcutdir", str(folder)]
    # Without it the run shares the outer one's folder of numbered runs, and clears old ones away
    # as it ends, which can take seconds.
    command += ["--basetemp", str(folder / "basetemp"), str(module)]
    run = subprocess.run(
        command, cwd=folder, capture_output=True, text=True, timeout=60, check=False
    )
    return run.returncode, run.stdout + run.stderr
