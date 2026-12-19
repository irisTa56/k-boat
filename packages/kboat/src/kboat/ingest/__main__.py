"""CLI entry point: `kboat-ingest url <url> [--title <link text>]`.

Ingests one captured web page into its source note and its own NotebookLM notebook
(`kboat.ingest.run`), and prints the report as JSON:

- `url`, `slug`, and `outcome`, one of `kboat.ingest.run.Outcome`;
- `reason`, why the source was not ingested, and `warnings`, what went wrong besides;
- `evidence`, what each decision rested on;
- `calls`, each model call with its `purpose`, `session_id` and `error`;
- `log`, the file holding the same report with each call's answer and cost.

Exit 0 is a capture a note now stands for, 1 one that has to be kept, or a run that could
not start and printed no report, and 2 a usage error. A URL no parser can take is one of
those, and so is a GitHub URL, since `kboat-repos gather` decides first whether it is a
source at all.

Mutating: it takes the vault lock for each note write. It makes a notebook in the stored
NotebookLM account, and deletes it again where the source did not get that far.
"""

import argparse
import json
import os
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.ingest.judgement import Calls
from kboat.ingest.page import build_client
from kboat.ingest.run import UNSETTLED, ingest_page
from kboat.io_utils import atomic_write_text
from kboat.model_call import SdkRunner
from kboat.naming import note_slug
from kboat.nblm import NotebookLMUnavailableError, open_notebooklm

# Where every call's session runs; why one fixed directory is `SdkRunner`'s to say.
CALL_CWD = Path("/tmp/kboat-ingest")
MODEL = "haiku"


def _log_dir() -> Path:
    override = os.environ.get("KBOAT_LOG_DIR")
    return Path(override) if override else Path.home() / ".k-boat" / "logs"


def _write_log(report: dict[str, Any]) -> str | None:
    """Write the full report to a file of its own and return its path, if that worked."""
    path = _log_dir() / f"ingest-{datetime.now().astimezone():%Y%m%dT%H%M%S.%f}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    except OSError as exc:
        # The ingest is done and its report still prints, so this costs only the detail.
        sys.stderr.write(f"log not written: {exc}\n")
        return None
    return str(path)


def _url(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-ingest url", description="Ingest one web page into the vault."
    )
    parser.add_argument("url")
    parser.add_argument(
        "--title", default="", help="The capture's link text, for a page that names no title."
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Build the notebook again for a source whose note stands without one.",
    )
    add_vault_argument(parser)
    add_today_argument(parser)
    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    try:
        note_slug(args.url)
        host = urlsplit(args.url).hostname or ""
    except ValueError as exc:
        parser.error(f"not a usable URL: {args.url!r} ({exc})")
    if host.removeprefix("www.") == "github.com":
        parser.error("a GitHub URL goes to `kboat-repos gather` first")
    calls = Calls(SdkRunner(model=MODEL, cwd=CALL_CWD, server="kboat"))
    try:
        with open_notebooklm() as nblm, build_client() as http:
            done = ingest_page(
                args.url,
                args.title,
                vault=vault,
                today=args.today,
                http=http,
                nblm=nblm,
                calls=calls,
                rebuild=args.rebuild,
            )
    except NotebookLMUnavailableError as exc:
        sys.stderr.write(f"NotebookLM could not be opened: {exc}\n")
        return 1
    report = asdict(done)
    log = _write_log({**report, "calls": calls.records})
    shown = [{k: c[k] for k in ("purpose", "session_id", "error")} for c in calls.records]
    json.dump({**report, "calls": shown, "log": log}, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if done.outcome in UNSETTLED else 0


_COMMANDS = {"url": _url}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    handler = _COMMANDS.get(args[0]) if args else None
    if handler is None:
        sys.stderr.write(f"usage: kboat-ingest {{{','.join(_COMMANDS)}}} ...\n")
        return 0 if args[:1] in ([], ["-h"], ["--help"]) else 2
    return handler(args[1:])


if __name__ == "__main__":
    raise SystemExit(main())
