"""Read the vault's queue folder, and take a capture out of it."""

from pathlib import Path

from kboat.cli import scan_required_dir
from kboat.frontmatter import PLAIN_READ_ERRORS
from kboat.lock import vault_lock
from kboat.schema import FAILED_DIR

from .parse import is_capture_name, parse_capture

NOT_A_CAPTURE_NAME = "not a capture name: the bookmarklet writes kboat-queue-<digits>.md"


def list_captures(vault: Path, folder: str) -> tuple[dict[str, object], bool]:
    """The queue report, and whether the queue folder itself could not be read.

    An unlistable folder may not read as a drained queue, which is what tells
    ingest there is nothing to do: it is an `anomalies` entry under the folder's
    name and exit 1. A capture the OS refused to read is one too, under its own path and
    with no exit 1: it says nothing of what the capture holds, and the others can be read.
    """
    files: list[dict[str, object]] = []
    found, anomalies, unread = scan_required_dir(vault, folder)
    for path in found:
        rel = path.relative_to(vault).as_posix()
        if not is_capture_name(path.name):
            anomalies.append({"path": rel, "error": NOT_A_CAPTURE_NAME})
            continue
        try:
            capture = parse_capture(path.read_text(encoding="utf-8"))
        except OSError as exc:
            anomalies.append({"path": rel, "error": str(exc)})
            continue
        except PLAIN_READ_ERRORS as exc:
            files.append({"path": rel, "url": None, "title": "", "error": str(exc)})
            continue
        entry: dict[str, object] = {"path": rel, "url": capture.url, "title": capture.title}
        if capture.error is not None:
            entry["error"] = capture.error
        files.append(entry)
    malformed = sum(1 for f in files if "error" in f)
    return {
        "vault": str(vault),
        "folder": folder,
        "files": files,
        "counts": {"total": len(files), "malformed": malformed},
        "anomalies": anomalies,
    }, unread


def remove_capture(vault: Path, rel: str) -> dict[str, object]:
    """Delete one capture under the vault lock, reporting whether it was still there."""
    capture = vault / rel
    with vault_lock(vault):
        try:
            capture.unlink()
        except FileNotFoundError:
            status = "absent"
        else:
            status = "removed"
    return {"path": rel, "status": status}


def put_aside(vault: Path, rel: str) -> bool:
    """Move one capture into the queue's folder for failed ones, under the vault lock, and
    say whether it was still there.

    Nothing reads that folder, so the capture is tried again only once a person moves it
    back. One of its name already there is an earlier copy of the same capture, whose name
    is the moment it was made, and is replaced.
    """
    capture = vault / rel
    with vault_lock(vault):
        aside = vault / FAILED_DIR
        aside.mkdir(exist_ok=True)
        try:
            capture.replace(aside / capture.name)
        except FileNotFoundError:
            return False
    return True
