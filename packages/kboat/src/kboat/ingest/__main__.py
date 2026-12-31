"""CLI entry points: `kboat-ingest url <url>`, `queue`, `backfill` and `run-scheduled`.

The first two ingest by the same code (`kboat.ingest.run`), and all but the last print a
JSON report.

`url` ingests one captured web page or PDF into its source note and its own NotebookLM
notebook. Its report:

- `url`, `slug`, and `outcome`, one of `kboat.ingest.run.Outcome`;
- `reason`, why the source is not there to be read and asked about, and `warnings`, what
  went wrong besides;
- `evidence`, what each decision rested on;
- `calls`, each model call with its `purpose`, `session_id`, `model` and `error`;
- `log`, the file holding the same report with each call whole (`kboat.run_report`).

It exits 0 for a page a note now stands for, 1 for one that has none, and 2 on a
usage error. A URL no parser can take is one of those, and so is a GitHub URL, since the
queue asks first whether it is a repository, which is no source. `--rebuild` takes one:
it builds the notebook again for a source whose note stands without one.

`queue` does the same for every capture in the queue, a GitHub repository's among them. It
removes each one a note now stands for, and moves each other one it tried to the queue's
folder for failed ones, which no run reads. Its report:

- `captures`, each with the keys above but `log`, its `path`, and what became of the
  `capture` (`kboat.ingest.drain.drain`);
- `repos`, each GitHub repository, with the keys `kboat-repos add` prints but `log`, and
  its `path` and `capture` as above;
- `anomalies`, what could not be read in the vault;
- `log`, as above.

It exits 1 with every capture left as it is where the queue, or a folder a capture is
ingested into, could not be read, and 0 otherwise, whatever became of each capture.

`backfill` describes the sources whose notebook stands and whose `summary` or `topics` an
ingest did not get. Its report:

- `backfill`, each such source by `slug` and `title`, with its `outcome`, one of
  `kboat.ingest.backfill.Filled`, its `reason` and its `calls`;
- `anomalies`, what could not be read among the sources;
- `log`, as above.

It exits 1 where the sources could not be read, and 0 otherwise.

Each of the three exits 1 with no report where NotebookLM could not be opened.

`run-scheduled` is for a scheduler to start every few minutes (`kboat.ingest.scheduled`).
It refreshes the login and runs `queue` where a capture waits. It prints at most one line,
for the scheduler to notify as it is, and only a fixed one. It exits 1, with why on
stderr, where the queue could not be taken up, where the run did not end, and where a
capture could not be taken out of the queue and it has no line to print; and 0 otherwise.
What fails a run can fail every one until it is put right, so the scheduler has to notify
it once and not at each run.

Mutating: they take the vault lock for each write. They make notebooks in the stored
NotebookLM account, and delete one again where its source did not get that far.
"""

import argparse
import os
import sys
from dataclasses import asdict

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.ingest.backfill import backfill_all
from kboat.ingest.drain import drain, is_github
from kboat.ingest.page import build_client
from kboat.ingest.run import UNSETTLED, ingest_page
from kboat.ingest.scheduled import RunFailedError
from kboat.ingest.scheduled import run as run_scheduled
from kboat.judgement import Calls, call_runner
from kboat.naming import note_slug
from kboat.nblm import NotebookLMUnavailableError, open_notebooklm
from kboat.repos.gather import gather
from kboat.routine.phase import end_phase_when_stopped
from kboat.run_report import emit, short

# How long after its start a queue run still starts another source. The scheduled run
# cuts it off (`kboat.ingest.scheduled`), and the rest is for the last source started: the
# upload of a PDF alone may take six minutes, and NotebookLM's client tries again by itself.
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
        {**report, **{k: [short(e) for e in report[k]] for k in ("captures", "repos")}},
    )
    return 1 if unread else 0


def _backfill(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-ingest backfill",
        description="Describe every source whose notebook stands and whose description is missing.",
    )
    add_vault_argument(parser)
    add_today_argument(parser)
    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    try:
        with open_notebooklm() as nblm:
            report, unread = backfill_all(
                vault, today=args.today, nblm=nblm, runner=call_runner("ingest")
            )
    except NotebookLMUnavailableError as exc:
        return _unavailable(exc)
    emit("ingest", report, {**report, "backfill": [short(e) for e in report["backfill"]]})
    return 1 if unread else 0


def _scheduled(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-ingest run-scheduled",
        description="Ingest what waits in the queue, unattended, and print a line to notify.",
    )
    add_vault_argument(parser)
    add_today_argument(parser)
    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    # The queue run takes the vault from here.
    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault)
    end_phase_when_stopped()
    try:
        line = run_scheduled(vault, args.today)
    except RunFailedError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    if line is not None:
        print(line)
    return 0


_COMMANDS = {
    "url": _url,
    "queue": _queue,
    "backfill": _backfill,
    "run-scheduled": _scheduled,
}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    handler = _COMMANDS.get(args[0]) if args else None
    if handler is None:
        sys.stderr.write(f"usage: kboat-ingest {{{','.join(_COMMANDS)}}} ...\n")
        return 0 if args[:1] in ([], ["-h"], ["--help"]) else 2
    return handler(args[1:])


if __name__ == "__main__":
    raise SystemExit(main())
