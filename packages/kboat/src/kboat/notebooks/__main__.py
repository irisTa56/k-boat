"""CLI entry point: `kboat-notebooks`.

`health` and `check` open NotebookLM and look into sources' notebooks for the original
each was made for, by the same code (`kboat.notebooks.health`). One that is gone is added
back into its notebook, and deleted again unless it proves to be the article or the file.

- `health --backfill <slugs|none> --distill <slugs|none> --pick <slugs|none>` checks every
  source being read that nothing else watches, and those the three phases named, as
  comma-separated slugs. Its report:
  - `reports`, what each phase was said to have named, `not_given` where the flag was left
    out;
  - `stopped`, why no notebook was looked into, or null;
  - `counts`, how many notes store a notebook id (`stored_ids`) and how many of those the
    account lists (`resolved_ids`);
  - `sources`, each with its `slug`, `title`, `notebooklm_id`, `found_by`, `outcome` (one of
    `kboat.notebooks.restore.Outcome`), `reason`, `warnings`, `evidence`, `left` (what a
    restore added that still stands) and `calls`;
  - `unreferenced`, the owned notebooks no note references, or null where none of the
    vault's ids resolved to compare with;
  - `anomalies`, what could not be read;
  - `log`, the file holding the same report with each call's answer and cost.
- `check <slug or url> [--text <file>]` does it for one source, whatever its dispositions,
  and prints the same keys but `reports` and `unreferenced`. With `--text`, an original
  that is gone is restored from the file's text, for a page only a person's browser gets.

Each exits 0 with its report, whatever became of each source, and 1 with it where
`stopped` says why; 1 with no report where NotebookLM could not be opened; and 2 on a
usage error. They write nothing to the vault and take no lock.

The other two are read-only and call NotebookLM never. Both read the vault's stored
`notebooklm_id`s against a listing the caller saved with
`notebooklm --quiet list --json 2>/dev/null > <file>`, given as `--notebooks`.

- `sweep` — `kboat-notebook-health`'s routine opening: the set to check, every
  stored id the listing lacks, the owned notebooks no note references, and the
  counts that tell a notebook gone from a listing fetched under another account.
- `resolve --id <id>…` — whether each given id is in the listing, beside the same
  counts, for a step that has one source's id in hand (`kboat-notes`, the restore
  procedure's step 1).

Both read `Sources/` through `kboat-note list`'s reader, so what the answer leaves
out is in `anomalies`, and a `Sources/` that could not be read is one entry under
its own name and exit 1 with the report still printed (`kboat-vault-conventions`
"Vault preconditions"). A `--notebooks` file that is not a listing is exit 2 and an
empty stdout: nothing can be read against it.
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

from .core import (
    ID_FIELDS,
    MEMBERSHIP_FIELDS,
    SHOWN_FIELDS,
    NotAListingError,
    Notebook,
    Source,
    parse_listing,
    resolve,
    sweep,
)
from .health import PHASES, check, health

# How long after its start a run still starts a restore. The agent that runs it is cut off
# at ten minutes, and the rest is for what the last restore started may take.
RESTORE_WITHIN_SECONDS = 120
_SLUG = re.compile(r"[\w-]+")


def _read_listing(path: Path) -> list[Notebook]:
    try:
        return parse_listing(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError) as exc:
        raise NotAListingError(str(exc)) from exc
    except json.JSONDecodeError as exc:
        raise NotAListingError(f"not JSON ({exc})") from exc


def _entries(report: dict[str, object], key: str) -> list[dict]:
    entries = report[key]
    assert isinstance(entries, list)
    return entries


def _cmd_resolve(
    vault: Path, notebooks: list[Notebook], ids: list[str]
) -> tuple[dict[str, object], bool]:
    report, unread = list_notes(vault, "source", fields=ID_FIELDS)
    sources = [Source(n["slug"], n["frontmatter"], {}) for n in _entries(report, "notes")]
    return {**resolve(sources, notebooks, ids), "anomalies": report["anomalies"]}, unread


def _cmd_sweep(vault: Path, notebooks: list[Notebook]) -> tuple[dict[str, object], bool]:
    """Two reads of `Sources/`, so each `anomalies` entry means what its reader takes
    it for: a note whose id or membership could not be read, anywhere in the vault,
    or a field the report shows, on a note it shows. A shown field no entry carries
    is no gap in the answer, and one read would report it for every note alike."""
    report, unread = list_notes(vault, "source", fields=MEMBERSHIP_FIELDS)
    shown_report, shown_unread = list_notes(vault, "source", fields=SHOWN_FIELDS)
    shown = {n["slug"]: n["frontmatter"] for n in _entries(shown_report, "notes")}
    notes = _entries(report, "notes")
    sources = [Source(n["slug"], n["frontmatter"], shown.get(n["slug"], {})) for n in notes]
    output = sweep(sources, notebooks)
    slugs = {e["slug"] for key in ("sweep_set", "absent") for e in _entries(output, key)}
    paths = {n["path"] for n in notes if n["slug"] in slugs}
    output["anomalies"] = [
        *_entries(report, "anomalies"),
        # A second read that met no folder holds that one entry, and every entry
        # the report shows is then without the fields this read was for. Where the
        # first met none either, its own entry already says so.
        *(
            a
            for a in _entries(shown_report, "anomalies")
            if (shown_unread and not unread) or a["path"] in paths
        ),
    ]
    return output, unread or shown_unread


def _slugs(value: str) -> list[str]:
    """What a phase named: comma-separated slugs, or `none`."""
    if value == "none":
        return []
    slugs = [s.strip() for s in value.split(",")]
    if not all(_SLUG.fullmatch(s) for s in slugs):
        raise argparse.ArgumentTypeError(f"not comma-separated slugs, or `none`: {value!r}")
    return slugs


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
    """Run `health` or `check` against NotebookLM."""
    runner = call_runner("notebooks")
    try:
        with open_notebooklm() as nblm:
            if args.command == "health":
                reported = {phase: getattr(args, phase) for phase in PHASES}
                report, stopped = health(
                    vault,
                    nblm=nblm,
                    runner=runner,
                    reported=reported,
                    seconds=RESTORE_WITHIN_SECONDS,
                )
            else:
                report, stopped = check(
                    vault, args.source, nblm=nblm, runner=runner, text=args.text
                )
    except NotebookLMUnavailableError as exc:
        sys.stderr.write(f"NotebookLM could not be opened: {exc}\n")
        return 1
    emit("notebooks", report, {**report, "sources": [short(s) for s in report["sources"]]})
    return 1 if stopped else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-notebooks",
        description="Check the notebooks the vault's sources name, and restore a lost original.",
    )
    add_vault_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    p_health = sub.add_parser(
        "health", help="Check the notebooks of the sources being read, restoring lost originals."
    )
    for phase in PHASES:
        p_health.add_argument(
            f"--{phase}",
            type=_slugs,
            metavar="SLUGS",
            help=f"The slugs the {phase} phase reported, comma-separated, or `none`.",
        )
    p_check = sub.add_parser("check", help="Check one source's notebook, restoring its original.")
    p_check.add_argument("source", type=_slug, metavar="SLUG_OR_URL")
    p_check.add_argument(
        "--text",
        type=_text,
        metavar="FILE",
        help="Restore from this file's text rather than from the page at the URL.",
    )
    p_sweep = sub.add_parser(
        "sweep",
        help="Print the notebook-health sweep set, the stored ids the listing lacks, and the notebooks no note references.",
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
    for p in (p_sweep, p_resolve):
        p.add_argument(
            "--notebooks",
            required=True,
            type=Path,
            metavar="FILE",
            help="The saved output of `notebooklm --quiet list --json`.",
        )

    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    if args.command in ("health", "check"):
        return _cmd_live(vault, args)
    try:
        notebooks = _read_listing(args.notebooks)
    except NotAListingError as exc:
        sys.stderr.write(f"{args.notebooks}: not a notebook listing: {exc}\n")
        return 2

    if args.command == "sweep":
        output, unread = _cmd_sweep(vault, notebooks)
    else:
        output, unread = _cmd_resolve(vault, notebooks, args.ids)
    json.dump(output, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
