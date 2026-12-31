"""CLI entry point: `kboat-notebooks`.

`health`, `check` and `restore` open NotebookLM and look into sources' notebooks for the
original each was made for, by the same code (`kboat.notebooks.health`). Only `restore`
changes anything there.

- `health` looks into the notebook of every source being read that nothing else watches. Its
  report:
  - `stopped`, why no notebook was looked into, or null;
  - `counts`, how many notes store a notebook id (`stored_ids`) and how many of those the
    account lists (`resolved_ids`);
  - `sources`, each with its `slug`, `title`, `notebooklm_id`, `outcome` (one of
    `kboat.notebooks.restore.Outcome`), `reason` and `warnings`;
  - `unreferenced`, the owned notebooks no note references but those made within the last
    hour, or null where none of the vault's ids resolved to compare with;
  - `anomalies`, what could not be read;
  - `log`, the file holding the same report.
- `check <slug or url>` does it for one source, whatever its dispositions, and prints the
  same keys but `unreferenced`.
- `restore <slug or url> [--text <file>]` does the same, and adds an original that is gone
  back into its notebook, deleting it again unless it proves to be the article or the file.
  With `--text` it is added from the file's text, for a page only a person's browser gets.
  A source has `evidence`, `left` (what was added and still stands) and `calls` besides, and
  the log holds each call whole (`kboat.run_report`).

Each exits 0 with its report, whatever became of each source, and 1 with it where
`stopped` says why; 1 with no report where NotebookLM could not be opened; and 2 on a
usage error. They write nothing to the vault and take no lock.

`resolve --notebooks <file> --id <id>…` calls NotebookLM never: it says whether each given
id is in a listing the caller saved with
`notebooklm --quiet list --json 2>/dev/null > <file>`, beside the same counts, for a step
that has one source's id in hand (`kboat-notes`, "Procedure: confirm a stored notebook id").
It reads `Sources/` through `kboat-note list`'s reader, so what the answer leaves out is in
`anomalies`, and a `Sources/` that could not be read is one entry under its own name and
exit 1 with the report still printed (`kboat-vault-conventions` "Vault preconditions"). A
file that is not a listing is exit 2 and an empty stdout: nothing can be read against it.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from kboat.cli import add_vault_argument, vault_path
from kboat.judgement import call_runner
from kboat.naming import note_slug
from kboat.nblm import NotebookLMUnavailableError, open_notebooklm
from kboat.note.listing import list_notes
from kboat.run_report import emit, short

from .core import ID_FIELDS, NotAListingError, Notebook, Source, parse_listing, resolve
from .health import check, health, restore

# Whatever a note's file may be named: iCloud, for one, puts a number after a space on a
# conflicted copy. A comma would be a list, and one source is taken at a time.
_SLUG = re.compile(r"[^/,]+")


def _read_listing(path: Path) -> list[Notebook]:
    try:
        return parse_listing(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError) as exc:
        raise NotAListingError(str(exc)) from exc
    except json.JSONDecodeError as exc:
        raise NotAListingError(f"not JSON ({exc})") from exc


def _cmd_resolve(
    vault: Path, notebooks: list[Notebook], ids: list[str]
) -> tuple[dict[str, object], bool]:
    report, unread = list_notes(vault, "source", fields=ID_FIELDS)
    notes = report["notes"]
    assert isinstance(notes, list)
    sources = [Source(n["slug"], n["frontmatter"]) for n in notes]
    return {**resolve(sources, notebooks, ids), "anomalies": report["anomalies"]}, unread


def _slug(value: str) -> str:
    """The slug `value` is, or the one of the URL it is."""
    if "://" not in value:
        if not _SLUG.fullmatch(value):
            raise argparse.ArgumentTypeError(f"not a slug or a URL: {value!r}")
        return value
    try:
        return note_slug(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a usable URL: {value!r} ({exc})") from exc


def _text(value: str) -> str:
    """The article in the file `value` names."""
    try:
        text = Path(value).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise argparse.ArgumentTypeError(f"{value}: {exc}") from exc
    if not text.strip():
        raise argparse.ArgumentTypeError(f"{value}: the file holds no text")
    return text


def _cmd_live(vault: Path, args: argparse.Namespace) -> int:
    """Run `health`, `check` or `restore` against NotebookLM."""
    try:
        with open_notebooklm() as nblm:
            if args.command == "health":
                report, stopped = health(vault, nblm=nblm)
            elif args.command == "check":
                report, stopped = check(vault, args.source, nblm=nblm)
            else:
                runner = call_runner("notebooks")
                report, stopped = restore(
                    vault, args.source, nblm=nblm, runner=runner, text=args.text
                )
    except NotebookLMUnavailableError as exc:
        sys.stderr.write(f"NotebookLM could not be opened: {exc}\n")
        return 1
    # Only a restore calls a model.
    shown = [short(s) if "calls" in s else s for s in report["sources"]]
    emit("notebooks", report, {**report, "sources": shown})
    return 1 if stopped else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-notebooks",
        description="Look into the notebooks the vault's sources name, and restore a lost original.",
    )
    add_vault_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health", help="Look into the notebooks of the sources being read.")
    p_check = sub.add_parser("check", help="Look into one source's notebook.")
    p_check.add_argument("source", type=_slug, metavar="SLUG_OR_URL")
    p_restore = sub.add_parser("restore", help="Add one source's lost original back.")
    p_restore.add_argument("source", type=_slug, metavar="SLUG_OR_URL")
    p_restore.add_argument(
        "--text",
        type=_text,
        metavar="FILE",
        help="Restore from this file's text rather than from the page at the URL.",
    )
    p_resolve = sub.add_parser(
        "resolve", help="Print whether each given notebook id is in the listing."
    )
    p_resolve.add_argument(
        "--id",
        dest="ids",
        action="append",
        required=True,
        metavar="NOTEBOOKLM_ID",
        help="A notebook id to look for (repeatable).",
    )
    p_resolve.add_argument(
        "--notebooks",
        required=True,
        type=Path,
        metavar="FILE",
        help="The saved output of `notebooklm --quiet list --json`.",
    )

    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    if args.command in ("health", "check", "restore"):
        return _cmd_live(vault, args)
    try:
        notebooks = _read_listing(args.notebooks)
    except NotAListingError as exc:
        sys.stderr.write(f"{args.notebooks}: not a notebook listing: {exc}\n")
        return 2

    output, unread = _cmd_resolve(vault, notebooks, args.ids)
    json.dump(output, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
