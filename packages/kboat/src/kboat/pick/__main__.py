"""CLI entry point: `kboat-pick`.

`kboat-pick run [--dry-run] [--model M]` makes the whole daily pick (`kboat.pick.run`):
it shortlists the active web sources against the reader's recent notes and open-questions
backlog, reads the shortlisted bodies from NotebookLM, chooses at most two, then records
each body read and sets `picked`, under one hold of the vault lock. `--model` is the model
that shortlists and chooses; each body is read by a cheaper one. With `--dry-run` nothing is
written. `--vault` defaults to `$OBSIDIAN_VAULT_PATH`, and `--today` is for reproducibility,
mirroring `kboat-lifecycle`. Its report:

- `stopped`, why no pick was made, or null;
- `interests`, what the reader was inferred to want, each with its signal;
- `picks` and `dropped`, each candidate with its `reason`, a dropped one with the
  `stage` (`shortlist` or `final`) that left it out;
- `reads`, each shortlisted body read: its `outcome` (`read`, `no_body`, `not_read`),
  `why` where it was not read, and what the read found;
- `notebooks`, each candidate whose notebook no longer holds its original, with its
  `state` (`lost`, `ambiguous`, `gone`), for the notebook-health phase;
- `notebooklm`, why NotebookLM could not be opened, or null;
- `calls`, each model call's `purpose`, `session_id` and `error`, a body read's with
  its `slug`;
- `written`, what the write recorded (`assessed`, the slugs whose body read was recorded,
  beside `picked`, `missing`, `reset` and `anomalies`), a `{status: locked, holder}` or
  `{status: lock_unavailable, error}` record where the lock was not had, or null in a dry
  run and wherever `stopped` is set;
- `anomalies`, what could not be read;
- `log`, the file holding the same report with each call's answer and cost.

It exits 0 with its report, 1 with it where `stopped` says why, where the lock was not had,
or where `Sources/` could not be read by the time `picked` was set.
"""

import argparse
from pathlib import Path

from kboat.cli import (
    add_today_argument,
    add_vault_argument,
    vault_path,
)
from kboat.judgement import call_runner
from kboat.nblm import open_notebooklm
from kboat.run_report import emit

from .recentnotes import DEFAULT_LOOKBACK_DAYS
from .run import run

# The model that makes the shortlist and the final choice, and how long one such call may
# take; it reads every candidate and the recent notes, so it is given longer than a body read.
DECIDING_MODEL = "sonnet"
DECIDING_SECONDS = 180


def _cmd_run(vault: Path, args: argparse.Namespace) -> int:
    report, failed = run(
        vault,
        today=args.today,
        lookback_days=args.lookback_days,
        deciding=call_runner("pick", model=args.model, timeout=DECIDING_SECONDS),
        reading=call_runner("pick"),
        open_nblm=open_notebooklm,
        dry_run=args.dry_run,
    )
    # Each call cut to what finds it again, and the candidate a body read was of.
    kept = ("purpose", "slug", "session_id", "error")
    calls = [{k: c[k] for k in kept if k in c} for c in report["calls"]]
    emit("pick", report, {**report, "calls": calls})
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-pick",
        description="The K-Boat daily pick.",
    )
    add_vault_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser(
        "run",
        help="Run the whole daily pick: shortlist, read the bodies, choose, and write the pick.",
    )
    add_today_argument(p_run)
    p_run.add_argument(
        "--lookback-days",
        type=int,
        default=DEFAULT_LOOKBACK_DAYS,
        help=(
            "Days of note modifications to consider, counting back from today, "
            f"inclusive (default {DEFAULT_LOOKBACK_DAYS}). Notes last modified earlier "
            "are out of scope."
        ),
    )
    p_run.add_argument(
        "--model",
        default=DECIDING_MODEL,
        help=f"The model that shortlists and makes the final choice (default {DECIDING_MODEL}).",
    )
    p_run.add_argument(
        "--dry-run", action="store_true", help="Write nothing; print the report a run would make."
    )

    args = parser.parse_args(argv)

    vault = vault_path(parser, args)

    # No gate on `Sources/` ahead of the scan, for the reason `kboat-lifecycle`
    # gives at its own: the scan reports absent, not-a-directory and refused
    # itself, where an `is_dir()` answered "no such directory" for all three and
    # ended the run with no JSON.
    if args.lookback_days < 0:
        parser.error(f"--lookback-days must be >= 0, got {args.lookback_days}")
    return _cmd_run(vault, args)


if __name__ == "__main__":
    raise SystemExit(main())
