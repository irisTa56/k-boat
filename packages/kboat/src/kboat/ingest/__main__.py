"""CLI entry points: `kboat-ingest url <url>` and `kboat-ingest queue`.

Both ingest by the same code (`kboat.ingest.run`) and print a JSON report.

`url` ingests one captured web page or PDF into its source note and its own NotebookLM
notebook. Its report:

- `url`, `slug`, and `outcome`, one of `kboat.ingest.run.Outcome`;
- `reason`, why the source is not there to be read and asked about, and `warnings`, what
  went wrong besides;
- `evidence`, what each decision rested on;
- `calls`, each model call with its `purpose`, `session_id` and `error`;
- `log`, the file holding the same report with each call's answer and cost.

It exits 0 for a capture a note now stands for, 1 for one that has to be kept, and 2 on a
usage error. A URL no parser can take is one of those, and so is a GitHub URL, since
`kboat-repos gather` decides first whether it is a source at all. `--rebuild` takes one:
it builds the notebook again for a source whose note stands without one.

`queue` does the same for every capture in the queue, removing each one a note now stands
for, and then fills in the description earlier sources lack. Its report:

- `captures`, each with the keys above but `log`, its `path`, and what became of the
  `capture`;
- `repos`, each GitHub repository as its capture's `path` and its `gather` `record`,
  neither catalogued nor removed here;
- `backfill`, each source that lacked its description, by `slug` and `title`, with its
  `outcome`, one of `kboat.ingest.backfill.Filled`, its `reason` and its `calls`;
- `anomalies`, what could not be read in the queue or among the sources;
- `log`, as above.

It exits 1 where one of those two folders could not be read, and 0 otherwise, whatever
became of each capture.

Either exits 1 with no report where NotebookLM could not be opened.

Mutating: they take the vault lock for each write. They make notebooks in the stored
NotebookLM account, and delete one again where its source did not get that far.
"""

import argparse
import json
import os
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.ingest.drain import drain, is_github
from kboat.ingest.judgement import Calls
from kboat.ingest.page import build_client
from kboat.ingest.run import UNSETTLED, ingest_page
from kboat.io_utils import atomic_write_text
from kboat.model_call import SdkRunner
from kboat.naming import note_slug
from kboat.nblm import NotebookLMUnavailableError, open_notebooklm
from kboat.repos.gather import gather

# Where every call's session runs; why one fixed directory is `SdkRunner`'s to say.
CALL_CWD = Path("/tmp/kboat-ingest")
MODEL = "haiku"
# How long one model call may take. One answers in seconds where nothing is wrong.
CALL_SECONDS = 90
# How long after its start a queue run still starts another source. The agent that runs it
# is cut off at ten minutes, and the rest is what the slowest source started may take.
START_WITHIN_SECONDS = 300


def _runner() -> SdkRunner:
    return SdkRunner(model=MODEL, cwd=CALL_CWD, server="kboat", timeout=CALL_SECONDS)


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


def _emit(report: dict[str, Any], shown: dict[str, Any]) -> None:
    """Log the whole `report` and print `shown`, the same with its calls cut short."""
    log = _write_log(report)
    json.dump({**shown, "log": log}, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _short(entry: dict[str, Any]) -> dict[str, Any]:
    calls = [{k: c[k] for k in ("purpose", "session_id", "error")} for c in entry["calls"]]
    return {**entry, "calls": calls}


def _unavailable(exc: NotebookLMUnavailableError) -> int:
    sys.stderr.write(f"NotebookLM could not be opened: {exc}\n")
    return 1


def _url(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-ingest url", description="Ingest one web page or PDF into the vault."
    )
    parser.add_argument("url")
    parser.add_argument(
        "--title", default="", help="The capture's link text, for a source that names no title."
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
        github = is_github(args.url)
    except ValueError as exc:
        parser.error(f"not a usable URL: {args.url!r} ({exc})")
    if github and not args.rebuild:
        parser.error("a GitHub URL goes to `kboat-repos gather` first")
    calls = Calls(_runner())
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
        return _unavailable(exc)
    report = {**asdict(done), "calls": calls.records}
    _emit(report, _short(report))
    return 1 if done.outcome in UNSETTLED else 0


def _queue(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-ingest queue", description="Ingest every capture in the vault's queue."
    )
    add_vault_argument(parser)
    add_today_argument(parser)
    args = parser.parse_args(argv)
    try:
        with open_notebooklm() as nblm, build_client() as http:
            report, unread = drain(
                vault_path(parser, args),
                today=args.today,
                http=http,
                nblm=nblm,
                runner=_runner(),
                gather=gather,
                seconds=START_WITHIN_SECONDS,
            )
    except NotebookLMUnavailableError as exc:
        return _unavailable(exc)
    _emit(
        report, {**report, **{k: [_short(e) for e in report[k]] for k in ("captures", "backfill")}}
    )
    return 1 if unread else 0


_COMMANDS = {"url": _url, "queue": _queue}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    handler = _COMMANDS.get(args[0]) if args else None
    if handler is None:
        sys.stderr.write(f"usage: kboat-ingest {{{','.join(_COMMANDS)}}} ...\n")
        return 0 if args[:1] in ([], ["-h"], ["--help"]) else 2
    return handler(args[1:])


if __name__ == "__main__":
    raise SystemExit(main())
