"""`kboat-repos add <url>`: catalogue one GitHub repository now.

Prints a JSON report:

- `url`, `slug`, and `outcome`, one of `kboat.repos.catalogue.Outcome`;
- `reason`, why no note came of it, and `warnings`, what else to know;
- `calls`, the model call with its `purpose`, `session_id`, `model` and `error`;
- `log`, the file holding the same report with the call whole (`kboat.run_report`).

It exits 0 where a note now stands for the repository, 1 where none does, and 2 on a
usage error. Mutating: it takes the vault lock for the write.
"""

import argparse
from dataclasses import asdict
from datetime import date

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.judgement import Calls, call_runner
from kboat.run_report import emit, short

from .catalogue import CATALOGUED, catalogue
from .gather import gather


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-repos add", description="Catalogue one GitHub repository into the vault."
    )
    parser.add_argument("url", help="The repository's own URL.")
    add_vault_argument(parser)
    add_today_argument(parser)
    args = parser.parse_args(argv)
    vault = vault_path(parser, args)
    calls = Calls(call_runner("repos"))
    record = gather(args.url, today=date.fromisoformat(args.today))
    done = catalogue(record, vault=vault, today=args.today, calls=calls)
    report = {**asdict(done), "calls": calls.records}
    emit("repos", report, short(report))
    return 0 if done.outcome in CATALOGUED else 1
