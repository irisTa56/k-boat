"""CLI entry point: `kboat-repos <subcommand>`.

Three subcommands, all printing JSON on stdout:

- `add <url>` — fetch one repository's metadata, have a model classify it, and write its
  `Repos/<slug>.md` note, as `kboat-ingest queue` does for a captured one.
- `refresh` — re-fetch every `Repos/*.md` note's GitHub-derived frontmatter and
  recompute `status`, adopting renames, preserving the judgement layer and body.
- `backfill --dry-run|--apply` — write each backfilled field (`readme`, `gone`)
  a repo note has no line for, at its schema default.

The one-time migration of the legacy catalogue is deliberately NOT a subcommand
— it was a throwaway script that imports this package's helpers, run once and
deleted. `backfill` is the exception: it rewrites every note in the live
catalogue, so it is tested like the rest rather than run as an untested script,
and it is run again for a note the first run could not mark (`kboat-notes`
"Procedure: backfill repo fields").
"""

import sys

from . import add, backfill, refresh

_COMMANDS = {
    "add": add.main,
    "refresh": refresh.main,
    "backfill": backfill.main,
}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help"):
        sys.stderr.write(f"usage: kboat-repos {{{','.join(_COMMANDS)}}} ...\n")
        return 0 if args[:1] in ([], ["-h"], ["--help"]) else 2
    command, rest = args[0], args[1:]
    handler = _COMMANDS.get(command)
    if handler is None:
        sys.stderr.write(
            f"unknown subcommand: {command!r} (expected one of {', '.join(_COMMANDS)})\n"
        )
        return 2
    return handler(rest)


if __name__ == "__main__":
    raise SystemExit(main())
