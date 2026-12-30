"""CLI entry point: `kboat-studio`.

`run` has a quiz made for each source marked `distill`, says where the
quizzes made before stand, and discards the notebook of a distilled source whose quiz is
done with (`kboat-notes`, "Studio outputs"). It calls no model of its own. Its report:

- `stopped`, why NotebookLM was not opened, or null;
- `quizzes`, one for each source with a quiz or to get one, with its `slug`, `title`,
  `notebooklm_id`, `quiz_id`, `outcome` (one of `kboat.studio.phase.Outcome`), `reason`,
  `round`, `grades`, `warnings` and `notebook` (`{state, reason}`, or null where the quiz
  still holds it);
- `anomalies`, what of the vault could not be read;
- `log`, the file holding the same report (`kboat.run_report`).

It exits 0 with its report, whatever became of each quiz, and 1 with it where `stopped` says
why, or where the sources or the reviews could not be listed. The vault lock is taken around
each write.
"""

import argparse

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.nblm import open_notebooklm
from kboat.run_report import emit

from .phase import run_phase


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-studio",
        description="Make the quizzes that review what was read, and see where each stands.",
    )
    add_vault_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="Make the quizzes that are missing, and tell which are due.")
    add_today_argument(p_run)
    args = parser.parse_args(argv)
    report, failed = run_phase(
        vault=vault_path(parser, args), today=args.today, open_nblm=open_notebooklm
    )
    emit("studio", report, report)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
