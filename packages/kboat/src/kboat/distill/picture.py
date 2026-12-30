"""An infographic as the image the vault keeps."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

# macOS's own image tool, which spares the package an imaging library: a run needs this
# machine's vault and login anyway.
SIPS = "/usr/bin/sips"
# The longer side of the image kept, and its JPEG quality in percent: the text in an
# infographic stays legible at a tenth of what NotebookLM's own file weighs.
LONGER_SIDE = 1600
QUALITY = 80
_REDUCE_SECONDS = 60


def reduced(image: bytes) -> bytes:
    """`image`, a PNG, as a smaller JPEG.

    Raises `OSError` or `subprocess.SubprocessError` where it cannot be made.
    """
    with TemporaryDirectory() as folder:
        given, made = Path(folder) / "given.png", Path(folder) / "made.jpg"
        given.write_bytes(image)
        options = ["-s", "format", "jpeg", "-s", "formatOptions", str(QUALITY)]
        command = [SIPS, *options, "-Z", str(LONGER_SIDE), str(given), "--out", str(made)]
        subprocess.run(command, check=True, capture_output=True, timeout=_REDUCE_SECONDS)
        return made.read_bytes()
