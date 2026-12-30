"""CLI entry point: `kboat-routine`.

The whole daily run, for a scheduler to start: the vault's preconditions, one refresh of the
NotebookLM login, the ingest queue, the repository refresh, the quizzes, the distillation, the
daily pick, the notebooks' health, and the validation with its backlog counts. Each is the
console script a person runs, as a process of its own under a time limit, and one that fails
leaves the later ones to run, but where none of them could work: a precondition that does not
hold, a login that is no longer good, or a vault lock that cannot be operated.

Its report goes to the top of the day's `Reviews/` note, on every day; where the
vault does not take it, to the logs' folder. The log (`kboat.run_report`), whose path is on
stderr, keeps what each phase printed on stdout whole, and the end of its stderr.

It prints at most one line, for the scheduler to notify as it is, and only one of
`kboat.routine.verdict`'s fixed ones. That module says what is not worth it; all else is
notified. It exits 0 whatever the phases did, so a nonzero exit means that the run itself
failed or was stopped. One told to stop ends the phase it is in, giving it time to clean up,
and logs the phases that had ended.

Mutating, as the commands it runs are.
"""

import argparse
import os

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
    vault = vault_path(parser, args)
    # Every phase takes the vault from here.
    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault)
    end_phase_when_stopped()
    line = run(vault, args.today, launch)
    if line is not None:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
