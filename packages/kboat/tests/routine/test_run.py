"""The order of a day's phases, how each is started, what ends the run, and its log."""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from kboat.routine.order import SECONDS
from kboat.routine.phase import Ended, launch
from kboat.routine.run import run

from .world import LOCKED, Launcher, broken, capture, distilled, ended, filled, repo

TODAY = "2026-12-25"
ORDER = ["doctor", "auth", "ingest", "refresh", "distill", "pick", "notebooks", "validate"]


@pytest.fixture(autouse=True)
def _logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))


def _run(launcher: Any) -> dict[str, Any]:
    """The log of a run whose phases `launcher` ends."""
    log = run(TODAY, launcher, retry_s=0)
    assert log is not None
    return json.loads(Path(log).read_text(encoding="utf-8"))


def test_every_phase_is_run_once_in_order_by_its_command() -> None:
    launcher = Launcher()
    _run(launcher)
    python = [sys.executable, "-P", "-m"]
    dated = ["--today", TODAY]
    beside = os.path.join(os.path.dirname(sys.executable), "notebooklm")
    assert launcher.launched == [
        ("doctor", [*python, "kboat.doctor"]),
        ("auth", [beside, "auth", "refresh", "--verify", "--quiet"]),
        ("ingest", [*python, "kboat.ingest", "queue", *dated]),
        ("refresh", [*python, "kboat.repos", "refresh", *dated]),
        ("distill", [*python, "kboat.distill", "run", *dated]),
        ("pick", [*python, "kboat.pick", "run", *dated]),
        ("notebooks", [*python, "kboat.notebooks", "health"]),
        ("validate", [*python, "kboat.validate", "--stats", *dated]),
    ]


def test_each_phase_gets_its_own_time_and_no_other_s() -> None:
    launcher = Launcher(broken("auth"))
    _run(launcher)
    assert launcher.limits == [("doctor", 300), ("auth", 300), ("auth", 300)]
    launcher = Launcher()
    _run(launcher)
    assert launcher.limits == list(SECONDS.items())
    assert len(set(SECONDS.values())) > 1


def test_a_phase_that_broke_does_not_keep_the_later_ones_from_running() -> None:
    launcher = Launcher(broken("ingest"), broken("refresh"), broken("distill"), broken("pick"))
    assert _run(launcher)["not_run"] == []
    assert launcher.phases == ORDER


def test_a_phase_refused_the_lock_does_not_keep_the_later_ones_from_running() -> None:
    launcher = Launcher(Ended("distill", "kboat-distill run", 1, dict(LOCKED), "", None, 1.0))
    kept = {e["phase"]: e for e in _run(launcher)["phases"]}
    assert launcher.phases == ORDER
    assert (kept["distill"]["report"], kept["distill"]["broke"]) == (LOCKED, None)


_NO_LOCK = "cannot take the vault lock: [Errno 13] Permission denied"


@pytest.mark.parametrize(
    ("end", "ran"),
    [
        (broken("doctor"), 1),
        (broken("auth"), 2),
        (ended("ingest", captures=[capture("needs_human", reason=_NO_LOCK)]), 3),
        (ended("ingest", repos=[repo("needs_human", reason=_NO_LOCK)]), 3),
        (broken("refresh", stderr=f"vault lock unavailable: {_NO_LOCK}"), 4),
        (ended("pick", 1, written={"status": "lock_unavailable", "error": _NO_LOCK}), 6),
    ],
)
def test_a_run_that_cannot_go_on_ends_there_and_logs_what_did_not_run(end: Ended, ran: int) -> None:
    launcher = Launcher(end)
    kept = _run(launcher)
    assert list(dict.fromkeys(launcher.phases)) == ORDER[:ran]
    assert [phase["phase"] for phase in kept["phases"]] == ORDER[:ran]
    assert kept["not_run"] == ORDER[ran:]


@pytest.mark.parametrize(
    "end",
    [
        ended("ingest", captures=[capture("needs_human", reason="no usable link")]),
        ended("ingest", repos=[repo("needs_human", reason="the name is taken")]),
        ended("pick", 1, written=dict(LOCKED)),
        # A page's own words are no word of the lock.
        ended("ingest", captures=[capture("blocked", reason=_NO_LOCK)]),
    ],
)
def test_a_write_that_failed_for_itself_alone_does_not_end_the_run(end: Ended) -> None:
    launcher = Launcher(end)
    _run(launcher)
    assert launcher.phases == ORDER


def test_the_login_is_tried_again_only_after_a_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[object] = []
    failing = Launcher(broken("auth"))

    def launch_recorded(phase: str, argv: list[str], *, seconds: float) -> Ended:
        events.append(phase)
        return failing(phase, argv, seconds=seconds)

    monkeypatch.setattr(time, "sleep", events.append)
    run(TODAY, launch_recorded, retry_s=7)
    assert events == ["doctor", "auth", 7, "auth"]


def test_a_login_that_works_the_second_time_lets_the_run_go_on() -> None:
    quiet = Launcher()

    def refused_once(phase: str, argv: list[str], *, seconds: float) -> Ended:
        end = quiet(phase, argv, seconds=seconds)
        return broken("auth") if phase == "auth" and quiet.phases.count("auth") == 1 else end

    assert _run(refused_once)["not_run"] == []


@pytest.mark.parametrize("state", ["lost", "ambiguous", "gone"])
def test_the_health_phase_is_told_what_the_earlier_ones_found(state: str) -> None:
    lost = {"state": state, "reason": "empty"}
    launcher = Launcher(
        ended("ingest", backfill=[filled(state), filled("filled"), filled("retry")]),
        ended("distill", sources=[distilled("not_distilled", notebook=lost)]),
        ended("pick", notebooks=[{"slug": "ffffffffffff", "state": "gone", "reason": "why"}]),
    )
    _run(launcher)
    argv = dict(launcher.launched)["notebooks"]
    assert argv[-6:] == [
        *("--backfill", "cccccccccccc", "--distill", "dddddddddddd", "--pick", "ffffffffffff")
    ]


def test_a_phase_that_named_no_notebook_has_its_flag_left_out() -> None:
    launcher = Launcher(
        ended("ingest", backfill=[filled("filled"), filled("retry")]),
        ended("distill", sources=[distilled("not_distilled", notebook=None)]),
        broken("pick"),
    )
    kept = {e["phase"]: e for e in _run(launcher)["phases"]}
    assert dict(launcher.launched)["notebooks"][-1] == "health"
    assert kept["distill"]["report"] is not None


def test_a_failure_for_a_person_that_is_not_of_the_lock_does_not_end_the_run() -> None:
    launcher = Launcher(
        ended("ingest", captures=[capture("needs_human")], repos=[repo("needs_human")])
    )
    _run(launcher)
    assert launcher.phases == ORDER


@pytest.mark.parametrize(
    ("phase", "ran"), [("doctor", ORDER[:1]), ("auth", ["doctor", *["auth"] * 2])]
)
def test_a_check_whose_answer_cannot_be_read_ends_the_run(phase: str, ran: list[str]) -> None:
    unread = Ended(phase, phase, 0, None, "", "what it printed is not JSON", 1.0)
    launcher = Launcher(unread)
    _run(launcher)
    assert launcher.phases == ran


def test_the_log_keeps_each_phase_s_end_and_report() -> None:
    kept = _run(Launcher(ended("ingest", repos=[repo("created")]), broken("pick", stderr="oh")))
    assert kept["today"] == TODAY
    ends = {e["phase"]: e for e in kept["phases"]}
    assert list(ends) == ORDER
    assert ends["ingest"]["report"]["repos"][0]["outcome"] == "created"
    assert (ends["pick"]["exit_code"], ends["pick"]["stderr"]) == (1, "oh")


@pytest.mark.parametrize(
    "printed",
    [
        pytest.param(
            'stray-words\n{"captures": [], "note": "trailing-words"}', id="a line before the report"
        ),
        pytest.param('["stray-words", "trailing-words"]', id="a list"),
    ],
)
def test_the_log_keeps_what_a_phase_printed_that_is_no_report(tmp_path: Path, printed: str) -> None:
    quiet = Launcher()
    # Printed from a file, since the log also holds the command, which must not be what
    # names the text.
    said = tmp_path / "said"
    said.write_text(printed)
    code = "import sys; print(open(sys.argv[1]).read())"

    def ingest_prints(phase: str, argv: list[str], *, seconds: float) -> Ended:
        if phase != "ingest":
            return quiet(phase, argv, seconds=seconds)
        return launch(phase, [sys.executable, "-c", code, str(said)], seconds=30)

    kept = json.dumps(_run(ingest_prints))
    assert "stray-words" in kept
    assert "trailing-words" in kept


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(ended("ingest", captures=None), id="no list of captures"),
        pytest.param(ended("ingest", captures="x"), id="a string of captures"),
        pytest.param(
            ended("ingest", captures=[capture("needs_human", reason=1)]),
            id="a reason that is no string",
        ),
        pytest.param(ended("pick", written="x"), id="written is a string"),
        pytest.param(
            ended("ingest", backfill=[filled("lost") | {"slug": None}]), id="a slug that is none"
        ),
        pytest.param(ended("distill", sources=[{}]), id="a reading without keys"),
        # What no UTF-8 file takes, as JSON may still spell it
        pytest.param(ended("pick", stopped="\ud800"), id="a lone surrogate"),
    ],
)
def test_a_report_of_another_shape_costs_its_phase_and_not_the_log(end: Ended) -> None:
    launcher = Launcher(end)
    kept = {e["phase"]: e for e in _run(launcher)["phases"]}
    assert launcher.phases == ORDER
    assert kept[end.phase]["report"] is None
    assert "could not be read" in kept[end.phase]["broke"]
    assert json.loads(kept[end.phase]["printed"]) == end.report


def test_a_log_that_could_not_be_written_is_told_to_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "file" / "logs"))
    assert run(TODAY, Launcher(), retry_s=0) is None
