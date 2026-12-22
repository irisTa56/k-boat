"""CLI entry point: `kboat-lifecycle`.

Reads every `Sources/*.md` note in the vault, maintains the cooldown clock
(Phase A — stamps/clears `filed_date` on disk unless `--dry-run`), and prints
the resulting plan as JSON on stdout. `kboat-distill run` makes the same pass itself
before it acts on the plan.

An applying run holds the vault lock across its read and its writes, and reports
a `locked` record rather than racing a run that already has it; a `--dry-run`
writes nothing, so it takes no lock and reads a vault another run is writing.

Alongside the cooldown work sets it emits `needs_summary`: sources with a live
notebook but an empty `summary`/`topics`, the recovery set the ingest pass
retries (re-fetch the source guide while the notebook still exists). It is a
read-only listing, no writes being tied to it; `kboat-ingest queue` works the same
set out for itself.

It also scans `Kindles/*.md` and emits the ripe Kindle set under
`kindles.ripe`. Kindle notes have no cooldown and no notebook, so the tool makes
no on-disk writes for them — it only selects which are ripe (`distill` &&
`distilled_date` empty).

`Sources/` and `Kindles/` are both in the vault's required set, so either one
absent, not a directory, or refused is an `anomalies` entry under the folder's own
name and exit 1, with the rest of the report still printed and acted on
(`kboat-vault-conventions` "Vault preconditions").
"""

import argparse
import json
import sys
from datetime import date

from kboat.cli import (
    add_today_argument,
    add_vault_argument,
    emit_lock_unavailable,
    emit_locked,
    vault_path,
)
from kboat.lock import VaultLockedError, VaultLockUnavailableError, vault_lock

from .advance import advance


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-lifecycle",
        description="Maintain the K-Boat cooldown clock and compute the distill work sets.",
    )
    add_vault_argument(parser)
    add_today_argument(parser)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute the plan without writing any filed_date changes.",
    )
    args = parser.parse_args(argv)

    vault = vault_path(parser, args)
    today = date.fromisoformat(args.today)

    # No gate on `Sources/` ahead of the scan: an `is_dir()` there answered "no
    # such directory" for one that is there and unreadable — its `stat` goes
    # through the parent — and ended the run with no JSON before the scan that
    # would have said which it was. The scan reports all three states itself.
    #
    # A `--dry-run` writes nothing, so it takes no lock and reads a vault
    # another run is writing; an applying run holds the lock over read and write
    # alike, and reports rather than waits when another run already has it.
    if args.dry_run:
        output, unread = advance(vault, today, dry_run=True)
    else:
        try:
            with vault_lock(vault):
                output, unread = advance(vault, today, dry_run=False)
        except VaultLockedError as exc:
            return emit_locked(exc)
        except VaultLockUnavailableError as exc:
            return emit_lock_unavailable(exc)

    json.dump(output, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
