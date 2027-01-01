"""CLI entry points: `kboat-distill run`, `kboat-distill source <slug>`,
`kboat-distill book <asin>`, `kboat-distill merges` and
`kboat-distill merged <id>`.

`source` distils one ripe source into the knowledge base (`kboat.distill.run`): it reads the
source's notebook, has a model draw the claims and place them, writes the concept notes, the
day's review and `distilled_in`, and discards the notebook unless the source is marked
`keep` or has a quiz, which holds it until `kboat-studio` lets it go. `book` does the same
for one ripe Kindle book, from the body of its note. With `--dry-run` either writes and
discards nothing, and takes one that is not ripe yet. The report:

- `slug`, `title`, `url` (null for a book, whose slug is its ASIN) and `dry_run`;
- `outcome`: `distilled`; `left_ripe`, where some of what it set out to write is not
  written; `not_distilled`, where nothing was written; or `dry_run`. All but `distilled`
  leave `distilled_in` empty, so a source keeps its notebook and the next run takes it again;
- `reason`, why it did not end as asked, or null, and `warnings`, what went wrong without
  changing that;
- `created` and `appended`, each note by `title` with `why` its claims go there;
- `not_made`, each note whose write did not land, by `title`, `action` and `why`;
- `review`, the `path` of the review note the section went into, or null;
- `notebook`, as `{state, reason}`: what became of it (`discarded`, `retained`,
  `discard_failed`), or, where it does not show the original, what a look found (`lost`,
  `ambiguous`, `gone`, `failed`); null where it was not reached;
- `calls`, each model call's `purpose`, `session_id`, `model` and `error`;
- `log`, the file holding the same report with the text of the notes a dry run composed, the
  review section, each call whole (`kboat.run_report`), and `guides`, each writing guide
  followed, by `path` and the `sha256` of what it held. A call that checked what was written
  against the sources has its `doubts`: each `statement` with what it was said to rest on
  (`from`), the `words` in doubt, `why`, and whether it was `kept` as it was, null where the
  writer gave no usable answer to it.

The model follows the reader's own guides to writing (`kboat.distill.guides`) that
`$KBOAT_WRITING_GUIDES` names, their paths separated by `:`. One that cannot be read leaves
the reading undistilled.

`source` and `book` exit 0 for `distilled` and `dry_run`, 1 with the report otherwise, and 2 on
a usage error, a slug or ASIN no note stands at among them.

`run` is the whole phase (`kboat.distill.phase`): it keeps the cooldown clock, discards the
notebooks of dismissed sources, and distils every ripe source and book. Its report:

- `today`, and `stopped`, why nothing was done but keeping the clock, or null;
- `lifecycle`, the `counts` and `anomalies` of `kboat-lifecycle` and each source it calls
  `ambiguous`, by `slug` and `title`;
- `discards`, each dismissed source by `slug` and `title`, with the `state` and `reason` that
  `notebook` has above;
- `sources` and `books`, each with the keys above but `log`; a source has the `outcome`
  `awaiting_quiz` too, where it was left since `kboat-studio` made no quiz of it yet;
- `unindexed`, each concept note that had no `permalink` when the run began, which Basic
  Memory gives every note it indexes;
- `log`, as above.

It exits 1 where the knowledge base, `Sources/`, `Kindles/`, `Reviews/` or a writing guide
could not be read, and 0 otherwise, whatever became of each source. A vault that could not
be locked for the clock ends it with nothing done, as it does `kboat-lifecycle`.

Mutating: these three hold a lock on the knowledge base while each source or book is
distilled, and take the vault lock around the writes to the vault.

`merges` and `merged` are for `kboat-curate`, which carries out the merges the reader chose in
the reviews (`kboat.distill.merges`). `merges` writes nothing and prints:

- `chosen`, each candidate to merge and not merged yet, by `id`, `review`, the note's
  filename, and `candidate`, its text, which one `id` stands for in whichever review;
- `unread`, each review that could not be read, or `Reviews` itself, by `path` and `error`.

It exits 1 where `unread` holds any, and 0 otherwise. `merged`
takes an `id` and writes below each candidate it stands for, under the vault lock, that it was
merged today. It exits 2 where no review holds one chosen and not merged yet, and 1 where a
review could not be read, named on stderr once the others are marked, or written.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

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
from kboat.run_report import emit, short
from kboat.write import BadInputError

from .merges import chosen, mark_merged
from .phase import run_phase
from .run import UnknownSourceError, distil_book, distil_source

# The model that draws and places the claims, and the one that checks what it wrote, at an
# effort of its own. Given the same statements to check, Sonnet 5.6 at high effort found
# more without support than Opus 5.6 at its default effort did. It also doubts more that a
# fair reader would let pass, which the writer weighs.
JUDGING_MODEL = "opus"
DOUBTING_MODEL = "sonnet"
DOUBTING_EFFORT = "high"
# How long one call of either may take.
JUDGING_SECONDS = 600


def _printed(report: dict[str, Any]) -> dict[str, Any]:
    """The report without the texts the log keeps."""

    def cut(entry: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in entry.items() if k != "text"}

    notes = {key: [cut(note) for note in report[key]] for key in ("created", "appended")}
    review = report["review"]
    shown = {k: v for k, v in report.items() if k != "guides"}
    return short({**shown, **notes, "review": review and review["path"]})


def _printed_run(report: dict[str, Any]) -> dict[str, Any]:
    lifecycle = report["lifecycle"]
    ambiguous = [{k: s[k] for k in ("slug", "title")} for s in lifecycle["ambiguous"]]
    told = {k: lifecycle[k] for k in ("counts", "anomalies")} | {"ambiguous": ambiguous}
    distilled = {key: [_printed(e) for e in report[key]] for key in ("sources", "books")}
    return {**report, "lifecycle": told, **distilled}


def _guides() -> list[Path]:
    """The files `$KBOAT_WRITING_GUIDES` names, separated as `$PATH` is."""
    named = os.environ.get("KBOAT_WRITING_GUIDES", "").split(os.pathsep)
    # `Path.expanduser` raises for a user it does not know; this leaves the name to be read.
    return [Path(os.path.expanduser(name)) for name in named if name]


def _list_merges(vault: Path) -> int:
    told = chosen(vault)
    json.dump(told, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if told["unread"] else 0


def _mark_merged(parser: argparse.ArgumentParser, vault: Path, args: argparse.Namespace) -> int:
    try:
        with vault_lock(vault):
            unread = mark_merged(vault, args.id, args.today)
    except BadInputError as exc:
        parser.error(str(exc))
    except VaultLockedError as exc:
        return emit_locked(exc)
    except VaultLockUnavailableError as exc:
        return emit_lock_unavailable(exc)
    except OSError as exc:
        sys.stderr.write(f"the review was not written: {exc}\n")
        return 1
    for review in unread:
        told = f"not read, so not marked if it holds the candidate: {review['path']}"
        sys.stderr.write(f"{told}: {review['error']}\n")
    return 1 if unread else 0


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
    phase = sub.add_parser("run", help="Keep the cooldown clock and distil all that is ripe.")
    source = sub.add_parser("source", help="Distil one ripe source.")
    source.add_argument("slug", help="The source note's filename, without `.md`.")
    book = sub.add_parser("book", help="Distil one ripe Kindle book.")
    book.add_argument("slug", metavar="asin", help="The book's ASIN, which names its note.")
    for command in (phase, source, book):
        add_today_argument(command)
        command.add_argument(
            "--model",
            default=JUDGING_MODEL,
            help=f"The model that draws and places the claims (default {JUDGING_MODEL}).",
        )
    for command in (source, book):
        command.add_argument(
            "--dry-run",
            action="store_true",
            help="Write and discard nothing; log what a run would write.",
        )
    sub.add_parser("merges", help="List the merges chosen in the reviews and not made yet.")
    merged = sub.add_parser("merged", help="Say in a review that a chosen merge was made.")
    merged.add_argument("id", help="The candidate's id, as `merges` gives it.")
    add_today_argument(merged)
    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    if args.command == "merges":
        return _list_merges(vault)
    if args.command == "merged":
        return _mark_merged(parser, vault, args)
    if not args.knowledge:
        parser.error("no knowledge base: pass --knowledge or set KBOAT_KNOWLEDGE_PATH")
    knowledge = Path(args.knowledge).expanduser()
    judging = call_runner("distill", model=args.model, timeout=JUDGING_SECONDS)
    doubting = call_runner(
        "distill", model=DOUBTING_MODEL, timeout=JUDGING_SECONDS, effort=DOUBTING_EFFORT
    )
    guides = _guides()

    if args.command == "run":
        try:
            report, unread = run_phase(
                vault=vault,
                knowledge=knowledge,
                today=args.today,
                judging=judging,
                doubting=doubting,
                checking=call_runner("distill"),
                open_nblm=open_notebooklm,
                guides=guides,
            )
        except VaultLockedError as exc:
            return emit_locked(exc)
        except VaultLockUnavailableError as exc:
            return emit_lock_unavailable(exc)
        emit("distill", report, _printed_run(report))
        return 1 if unread else 0

    try:
        if args.command == "book":
            report = distil_book(
                args.slug,
                vault=vault,
                knowledge=knowledge,
                today=args.today,
                judging=judging,
                doubting=doubting,
                dry_run=args.dry_run,
                guides=guides,
            )
        else:
            report = distil_source(
                args.slug,
                vault=vault,
                knowledge=knowledge,
                today=args.today,
                judging=judging,
                doubting=doubting,
                checking=call_runner("distill"),
                open_nblm=open_notebooklm,
                dry_run=args.dry_run,
                guides=guides,
            )
    except UnknownSourceError as exc:
        parser.error(str(exc))
    emit("distill", report, _printed(report))
    return 0 if report["outcome"] in ("distilled", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
