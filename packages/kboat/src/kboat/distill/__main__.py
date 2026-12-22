"""CLI entry point: `kboat-distill source <slug>`.

`source` distils one ripe source into the knowledge base (`kboat.distill.run`): it reads
the source's notebook, has a model draw the claims and place them, writes the concept
notes, the day's review and `distilled_date`, and discards the notebook unless the source
is marked `keep`. With `--dry-run` it writes and discards nothing, and takes a source that
is not ripe yet. `--create` names a note the cap put off and the reader approved. Its report:

- `slug`, `title`, `url` and `dry_run`;
- `outcome`: `distilled`; `left_ripe`, where some of what it set out to write is not
  written, so the source has no date and keeps its notebook for the next run;
  `not_distilled`, where nothing was written; or `dry_run`;
- `reason`, why the outcome is not the one asked for, or null, and `warnings`, what went
  wrong without changing it;
- `created` and `appended`, each note by `title` with `why` its claims go there;
- `not_made`, each note whose write did not land, by `title`, `action` and `why`, and
  `deferred`, each note past the number one source may create, by `title` and what it is
  `about`;
- `review`, the `path` of the review note the section went into, or null;
- `notebook`, as `{state, reason}`: what became of it (`discarded`, `retained`,
  `discard_failed`), or, where it does not show the original, what a look found (`lost`,
  `ambiguous`, `gone`, `failed`); null where it was not reached;
- `calls`, each model call's `purpose`, `session_id` and `error`;
- `log`, the file holding the same report with the text of the notes a dry run composed, the
  review section, and each call's answer and cost.

It exits 0 for `distilled` and `dry_run`, 1 with its report otherwise, and 2 on a usage
error, a slug no source note stands at among them.

Mutating: it holds a lock on the knowledge base throughout, and takes the vault lock
around its writes to the vault.
"""

import argparse
import os
from pathlib import Path
from typing import Any

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.concept.note import FormatError, check_title
from kboat.judgement import call_runner
from kboat.nblm import open_notebooklm
from kboat.run_report import emit, short

from .run import UnknownSourceError, distil_source

# The model that draws and places the claims, and how long one of its calls may take.
JUDGING_MODEL = "opus"
JUDGING_SECONDS = 600


def _printed(report: dict[str, Any]) -> dict[str, Any]:
    """The report without the texts the log keeps."""

    def cut(entry: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in entry.items() if k != "text"}

    notes = {key: [cut(note) for note in report[key]] for key in ("created", "appended")}
    review = report["review"]
    return short({**report, **notes, "review": review and review["path"]})


def _title(value: str) -> str:
    try:
        check_title(value)
    except FormatError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-distill", description="Distil what was read into the knowledge base."
    )
    add_vault_argument(parser)
    parser.add_argument(
        "--knowledge",
        default=os.environ.get("KBOAT_KNOWLEDGE_PATH"),
        help="Knowledge base root (defaults to $KBOAT_KNOWLEDGE_PATH).",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("source", help="Distil one ripe source.")
    one.add_argument("slug", help="The source note's filename, without `.md`.")
    add_today_argument(one)
    one.add_argument(
        "--model",
        default=JUDGING_MODEL,
        help=f"The model that draws and places the claims (default {JUDGING_MODEL}).",
    )
    one.add_argument(
        "--dry-run",
        action="store_true",
        help="Write and discard nothing; log what a run would write.",
    )
    one.add_argument(
        "--create",
        action="append",
        default=[],
        type=_title,
        metavar="TITLE",
        help="Make a note the reader approved, whatever the cap on new notes; repeatable.",
    )
    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    if not args.knowledge:
        parser.error("no knowledge base: pass --knowledge or set KBOAT_KNOWLEDGE_PATH")
    try:
        report = distil_source(
            args.slug,
            vault=vault,
            knowledge=Path(args.knowledge).expanduser(),
            today=args.today,
            judging=call_runner("distill", model=args.model, timeout=JUDGING_SECONDS),
            checking=call_runner("distill"),
            open_nblm=open_notebooklm,
            dry_run=args.dry_run,
            approved=args.create,
        )
    except UnknownSourceError as exc:
        parser.error(str(exc))
    emit("distill", report, _printed(report))
    return 0 if report["outcome"] in ("distilled", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
