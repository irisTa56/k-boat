"""CLI entry point: `kboat-pick`.

`run` makes the whole daily pick (`kboat.pick.run`); three deterministic subcommands do
its vault I/O one step at a time:

- `run [--dry-run] [--model M]` — shortlist the candidates `candidates` reads, read the
  shortlisted bodies from NotebookLM, choose at most two, then record each body read
  and set `picked` as `assess` and `set` do, under one hold of the vault lock. `--model`
  is the model that shortlists and chooses; each body is read by a cheaper one. With
  `--dry-run` nothing is written. Its report:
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
  - `written`, the `set` report with `assessed` beside it, a `{status: locked, holder}`
    or `{status: lock_unavailable, error}` record where the lock was not had, or null in
    a dry run and wherever `stopped` is set;
  - `anomalies`, what could not be read;
  - `log`, the file holding the same report with each call's answer and cost.

- `candidates` — read the two interest signals (the bodies of the notes in `Notes/`
  modified within a `--lookback-days` window, newest-first, and the open-questions
  backlog from `Boards/Questions.md`) and the active web inbox, and print them as
  JSON for the ranker, which infers the human's current interests from the notes
  and questions.
- `set --slugs a,b` — reset `picked` to false on every source, then set it true on
  the chosen slugs (at most two). An empty `--slugs` just clears the spotlight.
  It is the writing half, so it holds the vault lock and reports a `locked`
  record rather than racing another run; `candidates` reads only and takes none.
- `assess --slug s --body-chars n --act-early yes|no` — record what the body read
  of one candidate found on its source note (kboat-notes "Daily pick"), under the
  vault lock like `set`.

Each defaults the vault to `$OBSIDIAN_VAULT_PATH`, and `candidates` and `run` accept
`--today` for reproducibility, mirroring `kboat-lifecycle`.

`run` exits 0 with its report, 1 with it where `stopped` says why, where the lock was not
had, or where `Sources/` could not be read by the time `picked` was set.

A required input `candidates` or `set` could not read — `Sources/` absent, not a directory, or
refused, or for `candidates` a `Boards/Questions.md` it could not read — is an `anomalies`
entry under its own name and exit 1, with the report still printed
(`kboat-vault-conventions` "Vault preconditions"). `assess` reads one note
rather than a required input, so a note it could not write is an `anomalies`
entry with exit 0, as a note `set` could not write is.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from kboat.cli import (
    add_today_argument,
    add_vault_argument,
    emit_lock_unavailable,
    emit_locked,
    vault_path,
)
from kboat.judgement import call_runner
from kboat.lock import VaultLockedError, VaultLockUnavailableError, vault_lock
from kboat.nblm import open_notebooklm
from kboat.run_report import emit
from kboat.write import BadInputError, filename_slug

from .recentnotes import DEFAULT_LOOKBACK_DAYS
from .run import run
from .vault import gather, record_read, set_picks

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
        description="Daily-pick mechanics: gather the interest signals (recently modified notes + open-questions backlog) and web candidates, set the picked flag, and record a body read.",
    )
    add_vault_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)

    p_cand = sub.add_parser(
        "candidates",
        help="Print the interest signals (recent note bodies + open-questions backlog) and the active web inbox as JSON.",
    )
    add_today_argument(p_cand)
    p_cand.add_argument(
        "--lookback-days",
        type=int,
        default=DEFAULT_LOOKBACK_DAYS,
        help=(
            "Days of note modifications to consider, counting back from today, "
            f"inclusive (default {DEFAULT_LOOKBACK_DAYS}). Notes last modified earlier "
            "are out of scope."
        ),
    )

    p_set = sub.add_parser(
        "set", help="Reset picked on every source, then set it on the chosen slugs."
    )
    p_set.add_argument(
        "--slugs",
        default="",
        help="Comma-separated slugs to mark picked (at most two). Empty clears all picks.",
    )

    p_assess = sub.add_parser(
        "assess", help="Record one candidate's body read (length and act-early) on its source."
    )
    p_assess.add_argument("--slug", required=True, help="The source read.")
    p_assess.add_argument(
        "--body-chars", type=int, required=True, help="The body's character count."
    )
    p_assess.add_argument(
        "--act-early",
        choices=("yes", "no"),
        required=True,
        help="Whether the body's value is perishable (the Tier 0 test).",
    )

    p_run = sub.add_parser(
        "run",
        help="Run the whole daily pick: shortlist, read the bodies, choose, and write the pick.",
    )
    add_today_argument(p_run)
    p_run.add_argument(
        "--lookback-days",
        type=int,
        default=DEFAULT_LOOKBACK_DAYS,
        help=f"As for `candidates` (default {DEFAULT_LOOKBACK_DAYS}).",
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
    if args.command == "run":
        if args.lookback_days < 0:
            parser.error(f"--lookback-days must be >= 0, got {args.lookback_days}")
        return _cmd_run(vault, args)
    if args.command == "candidates":
        today = date.fromisoformat(args.today)
        if args.lookback_days < 0:
            parser.error(f"--lookback-days must be >= 0, got {args.lookback_days}")
        output, unread = gather(vault, today, args.lookback_days)
    elif args.command == "assess":
        # The slug is joined under `Sources/`, so the writer's own check of a
        # filename keeps one naming a path from writing anywhere else.
        try:
            filename_slug(args.slug)
        except BadInputError as exc:
            parser.error(str(exc))
        if args.body_chars < 0:
            parser.error(f"--body-chars must be >= 0, got {args.body_chars}")
        try:
            with vault_lock(vault):
                output = record_read(vault, args.slug, args.body_chars, args.act_early == "yes")
        except VaultLockedError as exc:
            return emit_locked(exc)
        except VaultLockUnavailableError as exc:
            return emit_lock_unavailable(exc)
        # A note it could not write is reported, not failed, as `set` reports one:
        # exit 1 is the required-input family's, which a single note is not.
        unread = False
    else:
        slugs = [s.strip() for s in args.slugs.split(",") if s.strip()]
        try:
            with vault_lock(vault):
                output, unread = set_picks(vault, slugs)
        except VaultLockedError as exc:
            return emit_locked(exc)
        except VaultLockUnavailableError as exc:
            return emit_lock_unavailable(exc)

    json.dump(output, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
