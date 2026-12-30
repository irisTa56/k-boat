"""The order of a day's phases, how each is started, what ends the run, its log, and
the one line it notifies."""

import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from kboat.ingest.__main__ import START_WITHIN_SECONDS
from kboat.routine.order import SECONDS
from kboat.routine.phase import Ended, launch
from kboat.routine.run import run
from kboat.routine.verdict import ANOMALY, LOGIN

from .world import (
    CALL,
    LOCKED,
    Launcher,
    broken,
    capture,
    checked,
    distilled,
    ended,
    filled,
    quizzed,
    repo,
    stats,
)

TODAY = "2026-12-25"
ORDER = ["doctor", "auth", "ingest", "refresh", "studio", "distill"]
ORDER += ["pick", "notebooks", "validate"]


@pytest.fixture(autouse=True)
def _logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBOAT_LOG_DIR", str(tmp_path / "logs"))
    (_vault() / "Reviews").mkdir(parents=True)


def _vault() -> Path:
    """An empty vault beside the logs."""
    return Path(os.environ["KBOAT_LOG_DIR"]).parent / "vault"


def _run(launcher: Any) -> dict[str, Any]:
    """The log of a run whose phases `launcher` ends."""
    notified = run(_vault(), TODAY, launcher, retry_s=0)
    [log] = Path(os.environ["KBOAT_LOG_DIR"]).glob("routine-*.json")
    kept = json.loads(log.read_text(encoding="utf-8"))
    assert kept["notified"] == notified
    return kept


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
        ("studio", [*python, "kboat.studio", "run", *dated]),
        ("distill", [*python, "kboat.distill", "run", *dated]),
        ("pick", [*python, "kboat.pick", "run", *dated]),
        ("notebooks", [*python, "kboat.notebooks", "health"]),
        ("validate", [*python, "kboat.validate", "--stats", *dated]),
    ]


def test_each_phase_gets_its_own_time_and_no_other_s() -> None:
    launcher = Launcher()
    _run(launcher)
    assert launcher.limits == list(SECONDS.items())
    assert len(set(SECONDS.values())) > 1


def test_the_login_tried_again_gets_the_same_time() -> None:
    launcher = Launcher(broken("auth"))
    _run(launcher)
    assert launcher.limits == [("doctor", 300), ("auth", 300), ("auth", 300)]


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
        (ended("studio", quizzes=[quizzed("broke", reason=_NO_LOCK)]), 5),
        (ended("pick", 1, written={"status": "lock_unavailable", "error": _NO_LOCK}), 7),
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
    run(_vault(), TODAY, launch_recorded, retry_s=7)
    assert events == ["doctor", "auth", 7, "auth"]


def test_a_login_that_works_the_second_time_lets_the_run_go_on() -> None:
    quiet = Launcher()

    def refused_once(phase: str, argv: list[str], *, seconds: float) -> Ended:
        end = quiet(phase, argv, seconds=seconds)
        return broken("auth") if phase == "auth" and quiet.phases.count("auth") == 1 else end

    assert _run(refused_once)["not_run"] == []


def test_the_distillation_is_told_which_sources_are_to_get_no_quiz() -> None:
    lasting = ("not_made", "unread", "broke")
    quizzes = [
        *(quizzed(o, slug=f"none-{o}", quiz_id=None) for o in (*lasting, "retry")),
        *(quizzed(o, slug=f"has-{o}") for o in (*lasting, "retry", "made", "due")),
    ]
    launcher = Launcher(ended("studio", quizzes=quizzes))
    _run(launcher)
    argv = dict(launcher.launched)["distill"]
    assert argv[-2:] == ["--without-quiz", "none-not_made,none-unread,none-broke"]


@pytest.mark.parametrize("studio", [broken("studio"), ended("studio", 1, stopped="no session")])
def test_the_distillation_is_told_of_none_where_the_quizzes_were_not_looked_into(
    studio: Ended,
) -> None:
    launcher = Launcher(studio)
    _run(launcher)
    assert "--without-quiz" not in dict(launcher.launched)["distill"]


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
        # Read by the backlog
        pytest.param(ended("distill", sources=None), id="no list of readings"),
        pytest.param(
            Ended("distill", "kboat-distill run", 0, {"sources": []}, "", None, 1.0),
            id="no books key",
        ),
        pytest.param(ended("validate", stats="x"), id="stats is a string"),
        pytest.param(
            ended("validate", stats=stats(blocked_oldest_age_days="x")),
            id="an age that is no number",
        ),
        pytest.param(
            ended("validate", stats=stats(ripe_undistilled="x")),
            id="a ripe count that is no number",
        ),
        # Read by what settles a notebook
        pytest.param(ended("notebooks", sources="x"), id="a string of looks"),
        pytest.param(ended("notebooks", sources=None), id="no list of looks"),
        pytest.param(
            ended("notebooks", sources=[checked("walled", slug=[])]), id="an unhashable slug"
        ),
        # Read by the count of model calls
        pytest.param(ended("validate", calls="x"), id="a string for a list of calls"),
        pytest.param(ended("pick", calls=None), id="no list of calls"),
        pytest.param(ended("pick", calls=[{}]), id="a call without keys"),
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


def test_a_report_of_another_shape_is_notified() -> None:
    assert _run(Launcher(ended("ingest", captures=None)))["notified"] == ANOMALY


def test_a_quiet_day_notifies_nothing_and_leaves_nothing() -> None:
    kept = _run(Launcher())
    assert (kept["notified"], kept["findings"]) == (None, [])


def test_a_failure_is_notified_by_a_fixed_line_and_its_words_go_to_the_log() -> None:
    kept = _run(Launcher(ended("ingest", captures=[capture("needs_human", reason="its words")])))
    assert kept["notified"] == ANOMALY
    [found] = kept["findings"]
    assert "its words" in found["text"]


def test_a_quiet_ending_is_logged_beside_what_is_notified() -> None:
    kept = _run(Launcher(ended("ingest", captures=[capture("blocked"), capture("needs_human")])))
    assert [f["notify"] for f in kept["findings"]] == [False, True]


def test_a_login_no_longer_good_is_notified_by_what_renews_it() -> None:
    assert _run(Launcher(broken("auth")))["notified"] == LOGIN


@pytest.mark.parametrize("broke", ["cut off after 300 s", "could not be started: no such file"])
def test_a_refresh_that_did_not_run_its_course_is_not_notified_as_a_login(broke: str) -> None:
    end = replace(broken("auth", exit_code=None, stderr=""), broke=broke)
    assert _run(Launcher(end))["notified"] == ANOMALY


@pytest.mark.parametrize(
    ("last_error", "notified"),
    [pytest.param("overloaded", ANOMALY, id="none answered"), pytest.param(None, None, id="one")],
)
def test_a_run_no_model_answered_is_notified_though_each_phase_took_it_for_passing(
    last_error: str | None, notified: str | None
) -> None:
    calls = [{**CALL, "error": "overloaded"}, {**CALL, "error": last_error}]
    kept = _run(Launcher(ended("ingest", captures=[capture("retry", calls=calls)])))
    assert kept["notified"] == notified


_JUDGED_COUNTS = [
    "blocked_oldest_age_days",
    "stalled_summaries",
    "unrefreshed_repo_oldest_age_days",
    "queued_oldest_age_days",
    "ripe_undistilled",
    "ripe_undistilled_kindles",
]


@pytest.mark.parametrize("count", _JUDGED_COUNTS)
def test_a_count_the_backlog_is_judged_by_is_missed_and_may_be_null(count: str) -> None:
    held = stats()
    del held[count]
    assert run(_vault(), TODAY, Launcher(ended("validate", stats=held)), retry_s=0) == ANOMALY
    null = ended("validate", stats=stats(**{count: None}))
    assert run(_vault(), TODAY, Launcher(null), retry_s=0) is None


def test_a_backlog_is_told_beyond_what_the_distillation_of_the_day_said_of_it() -> None:
    ripe = ended("validate", stats=stats(ripe_undistilled=1))
    kept = _run(Launcher(ended("distill", sources=[distilled("left_ripe")]), ripe))
    assert [f["phase"] for f in kept["findings"]] == ["distill"]


def test_the_ingest_starts_sources_for_most_of_its_time_and_ends_before_it_is_cut_off() -> None:
    # What is left is for the last source started, which a cut-off would leave half made, and
    # the day's ingest without a report.
    assert SECONDS["ingest"] / 2 <= START_WITHIN_SECONDS <= SECONDS["ingest"] * 2 / 3
