"""CLI entry point: `kboat-routine`.

The whole daily run, for a scheduler to start: the vault's preconditions, one refresh of the
NotebookLM login, the ingest queue, the repository refresh, the distillation, the daily
pick, the notebooks' health, and the validation with its backlog counts. Each is the console
script a person runs, as a process of its own under a time limit, and one that fails leaves
the later ones to run, but where none of them could work: a precondition that does not hold,
a login that is no longer good, or a vault lock that cannot be operated.

It prints nothing on stdout. The log (`kboat.run_report`), whose path is on stderr, keeps
how each phase ended, what it printed on stdout whole, and the end of its stderr. It exits 0
whatever the phases did, and 1 where the log was not written. One told to stop ends the phase
it is in, giving it time to clean up, and logs the phases that had ended.

Mutating, as the commands it runs are.
"""

import argparse
import os
import sys

from kboat.cli import add_today_argument, add_vault_argument, vault_path

from .phase import end_phase_when_stopped, launch
from .run import run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-routine", description="Run every phase of the K-Boat daily run once."
    )
    add_vault_argument(parser)
    add_today_argument(parser)
    args = parser.parse_args(argv)
    # Every phase takes the vault from here.
    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault_path(parser, args))
    end_phase_when_stopped()
    log = run(args.today, launch)
    if log is None:
        return 1
    sys.stderr.write(f"log: {log}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
