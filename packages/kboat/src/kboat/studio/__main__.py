"""CLI entry point: `kboat-studio`.

`run` has a quiz and an infographic made for each source marked `distill`, says where the
quizzes made before stand, and discards the notebook of a distilled source whose quiz is
done with (`kboat-notes`, "Studio outputs"). With `--check`, a model looks for errors in each
quiz it offers, once for each. Its report:

- `stopped`, why NotebookLM was not opened, or null;
- `quizzes`, one for each source with a quiz or to get one, with its `slug`, `title`,
  `notebooklm_id`, `quiz_id`, `outcome` (one of `kboat.studio.phase.Outcome`), `reason`,
  `round`, `warnings`, `notebook` (`{state, reason}`: what became of it once the quiz no
  longer held it, or `lost`, `ambiguous` or `gone` where it does not show the original; null
  otherwise), `check`, `open_errors` and `calls`, each model call's `purpose`, `session_id`,
  `model` and `error`;
  - `check` is null where this run made none, since it was not asked to, or the quiz is not
    offered or was checked before, and else has its `state` (one of
    `kboat.studio.check.State`), the `reason` it was not made and the `faults` found, each by
    `question` number with what it `asks` and `what` is wrong, which are kept with a check
    whose findings the vault did not take, told as one not made;
  - `open_errors` is the numbers of the questions with a note that says what may be wrong and
    that the reader has not marked `done`;
- `anomalies`, what of the vault could not be read;
- `log`, the file holding the same report with each call whole (`kboat.run_report`).

It exits 0 with its report, whatever became of each quiz, and 1 with it where `stopped` says
why, or where the sources could not be listed. The vault lock is taken around
each write.
"""

import argparse

from kboat.cli import add_today_argument, add_vault_argument, vault_path
from kboat.judgement import call_runner
from kboat.nblm import open_notebooklm
from kboat.run_report import emit, short

from .check import CALL_SECONDS, CHECKING_EFFORT, CHECKING_MODEL
from .phase import run_phase


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kboat-studio",
        description="Make a quiz and an infographic of what is read, and see where each quiz stands.",
    )
    add_vault_argument(parser)
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="Make what is missing, and tell which quizzes are due.")
    add_today_argument(p_run)
    p_run.add_argument(
        "--check",
        action="store_true",
        help="Look for errors in each quiz, as `kboat-routine` does. What is "
        "found gives answers away.",
    )
    args = parser.parse_args(argv)
    report, failed = run_phase(
        vault=vault_path(parser, args),
        today=args.today,
        open_nblm=open_notebooklm,
        runner=call_runner(
            "studio", model=CHECKING_MODEL, timeout=CALL_SECONDS, effort=CHECKING_EFFORT
        )
        if args.check
        else None,
    )
    emit("studio", report, {**report, "quizzes": [short(q) for q in report["quizzes"]]})
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
