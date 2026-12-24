"""CLI entry points: `kboat-ingest url <url>` and `kboat-ingest queue`.

Both ingest by the same code (`kboat.ingest.run`) and print a JSON report.

`url` ingests one captured web page or PDF into its source note and its own NotebookLM
notebook. Its report:

- `url`, `slug`, and `outcome`, one of `kboat.ingest.run.Outcome`;
- `reason`, why the source is not there to be read and asked about, and `warnings`, what
  went wrong besides;
- `evidence`, what each decision rested on;
- `calls`, each model call with its `purpose`, `session_id`, `model` and `error`;
- `log`, the file holding the same report with each call whole (`kboat.run_report`).

It exits 0 for a capture a note now stands for, 1 for one that has to be kept, and 2 on a
usage error. A URL no parser can take is one of those, and so is a GitHub URL, since the
queue asks first whether it is a repository, which is no source. `--rebuild` takes one:
it builds the notebook again for a source whose note stands without one.

`queue` does the same for every capture in the queue, removing each one a note now stands
for, a GitHub repository's among them, and then fills in the description earlier sources
lack. Its report:

- `captures`, each with the keys above but `log`, its `path`, and what became of the
  `capture`;
- `repos`, each GitHub repository, with the keys `kboat-repos add` prints but `log`, and
  its `path` and `capture` as above;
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
import sys
from dataclasses import asdict

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.ingest.drain import drain, is_github
from kboat.ingest.page import build_client
from kboat.ingest.run import UNSETTLED, ingest_page
from kboat.judgement import Calls, call_runner
from kboat.naming import note_slug
from kboat.nblm import NotebookLMUnavailableError, open_notebooklm
from kboat.repos.gather import gather
from kboat.run_report import emit, short

# How long after its start a queue run still starts another source. The daily run
# cuts it off at an hour (`kboat.routine.order`), and the rest is for the last source
# started: the upload of a PDF alone may take six minutes, and NotebookLM's client tries
# again by itself.
START_WITHIN_SECONDS = 2400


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
        parser.error(
            "a GitHub URL is not taken here: `kboat-repos add` catalogues a repository, "
            "and a page on GitHub is read by capturing it into the queue"
        )
    calls = Calls(call_runner("ingest"))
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
    emit("ingest", report, short(report))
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
                runner=call_runner("ingest"),
                gather=gather,
                seconds=START_WITHIN_SECONDS,
            )
    except NotebookLMUnavailableError as exc:
        return _unavailable(exc)
    emit(
        "ingest",
        report,
        {**report, **{k: [short(e) for e in report[k]] for k in ("captures", "repos", "backfill")}},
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
