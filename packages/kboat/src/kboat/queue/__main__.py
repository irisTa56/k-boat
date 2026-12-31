"""CLI entry point: `kboat-queue`.

- `list` — parse every capture in the vault's queue folder into `{path, url, title}`
  JSON, as `kboat-ingest queue` reads them. Read-only: it takes no lock and deletes
  nothing. A malformed capture comes back with `url: null` so the caller can
  report it rather than guess a URL: `error: "no_url"` for one with no parseable
  `http(s)` link, `error: "unsafe_url"` for one whose link holds a character a
  shell acts on inside quotes. What never became a capture is in `anomalies`: a
  `.md` file whose name is not the bookmarklet's `kboat-queue-<digits>.md`, left
  unread, one the OS refused to read, and a queue folder that is absent, not a
  directory, or refused, which also exits 1, the folder being in the vault's required
  set.
- `remove <path>` — delete one capture `list` printed, once ingest has reached
  its commit point, under the vault lock. It prints `{path, status}`: `status`
  is `removed`, or `absent` when the capture was already gone.
  It refuses, with a usage error and nothing deleted, any path that is not a
  capture name directly in the queue folder.

Defaults the vault to `$OBSIDIAN_VAULT_PATH` and the folder to `Queue`, mirroring the
other kboat tools.
"""

import argparse
import json
import sys
from pathlib import PurePosixPath

from kboat.cli import (
    add_vault_argument,
    emit_lock_unavailable,
    emit_locked,
    vault_path,
)
from kboat.lock import VaultLockedError, VaultLockUnavailableError
from kboat.schema import QUEUE_DIR

from .captures import list_captures, remove_capture
from .parse import is_capture_name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-queue",
        description="Read the vault's Queue/ capture notes for ingest, and delete a drained one.",
    )
    add_vault_argument(parser)
    parser.add_argument(
        "--folder",
        default=QUEUE_DIR,
        help=f"Vault-relative queue folder to read (default: {QUEUE_DIR}).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="Print each Queue/*.md capture as {path, url, title} JSON.")

    remove = sub.add_parser("remove", help="Delete one drained capture.")
    remove.add_argument("path", help="The capture's vault-relative path, as `list` prints it.")

    args = parser.parse_args(argv)

    vault = vault_path(parser, args)

    if args.command == "remove":
        rel = PurePosixPath(args.path)
        # The allow rule that lets an unattended run call this names the command,
        # not the path, so the command itself keeps the deletion to one capture.
        if rel.parts[:-1] != PurePosixPath(args.folder).parts or not is_capture_name(rel.name):
            parser.error(f"not a capture directly under {args.folder}/: {args.path}")
        try:
            report = remove_capture(vault, args.path)
        except VaultLockedError as exc:
            return emit_locked(exc)
        except VaultLockUnavailableError as exc:
            return emit_lock_unavailable(exc)
        except OSError as exc:
            sys.stderr.write(f"remove failed: {exc}\n")
            return 1
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0

    output, unread = list_captures(vault, args.folder)
    json.dump(output, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
