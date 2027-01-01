"""Which notification a scheduled run calls for, given what earlier runs told."""

from collections.abc import Sequence
from typing import Any

import pytest

from feed_filter.scheduled import (
    ANOMALY,
    ARTICLES_FAILED,
    FORUM_FAILED,
    PassResult,
    Told,
    after_passes,
)


def _site(site_id: str = "s", **status: Any) -> dict[str, Any]:
    return {
        "site_id": site_id,
        "zero_links": False,
        "persistent": False,
        "unexpected_error": False,
        "consecutive_failures": 0,
        **status,
    }


def _report(
    *, sites: Sequence[dict[str, Any]] = (), outcomes: Sequence[str] = ()
) -> dict[str, Any]:
    return {
        "stopped": None,
        "sites": list(sites),
        "entries": [
            {
                "outcome": o,
                "write": {"path": f"Feeds/{i}.md", "keys": ["title"]}
                if o == "repeated_key"
                else None,
            }
            for i, o in enumerate(outcomes)
        ],
    }


def notification(articles: PassResult, forum: PassResult) -> str | None:
    """What a run notifies with nothing told before it."""
    return after_passes({}, articles, forum, now=0)[0]


def told_at(*runs: tuple[float, PassResult, PassResult]) -> list[str | None]:
    """What each of these runs, given with the hour it comes at, notifies."""
    told: Told = {}
    lines = []
    for hour, articles, forum in runs:
        line, told = after_passes(told, articles, forum, now=int(hour * 3600))
        lines.append(line)
    return lines


def told_by(*runs: tuple[PassResult, PassResult]) -> list[str | None]:
    """What each of these runs, an hour apart, notifies."""
    return told_at(*((hour, *run) for hour, run in enumerate(runs)))


CLEAN = PassResult(0, _report(sites=[_site()], outcomes=["kept", "dropped", "locked"]))


def test_clean_passes_call_for_nothing() -> None:
    assert notification(CLEAN, CLEAN) is None


@pytest.mark.parametrize("flag", ["unexpected_error", "persistent", "zero_links"])
@pytest.mark.parametrize("phase", ["articles", "forum"])
def test_an_anomalous_site_in_either_pass_is_named_with_its_kind(flag: str, phase: str) -> None:
    odd = PassResult(0, _report(sites=[_site("fine"), _site("odd", **{flag: True})]))
    passes = (odd, CLEAN) if phase == "articles" else (CLEAN, odd)

    assert notification(*passes) == f"anomaly at odd ({flag}) — check the run reports"


@pytest.mark.parametrize("phase", ["articles", "forum"])
def test_a_repeated_key_alone_is_an_anomaly_at_no_site(phase: str) -> None:
    odd = PassResult(0, _report(sites=[_site()], outcomes=["kept", "repeated_key"]))
    passes = (odd, CLEAN) if phase == "articles" else (CLEAN, odd)

    assert notification(*passes) == ANOMALY


@pytest.mark.parametrize("other", ["persistent", "zero_links"])
def test_an_unclassified_error_is_the_kind_named_over_another_flag(other: str) -> None:
    odd = PassResult(0, _report(sites=[_site("odd", unexpected_error=True, **{other: True})]))

    assert notification(odd, CLEAN) == "anomaly at odd (unexpected_error) — check the run reports"


def test_a_failed_pass_outranks_an_anomaly_and_the_article_pass_the_forum_pass() -> None:
    odd = PassResult(0, _report(sites=[_site(persistent=True)]))
    failed = PassResult(1, None)

    assert notification(odd, failed) == FORUM_FAILED
    assert notification(failed, failed) == ARTICLES_FAILED


@pytest.mark.parametrize("more", [1, 2])
def test_further_anomalous_sites_are_counted_across_both_passes(more: int) -> None:
    further = [_site("b", unexpected_error=True), _site("c", zero_links=True)][:more]
    articles = PassResult(0, _report(sites=[_site("a", persistent=True), *further[1:]]))
    forum = PassResult(0, _report(sites=further[:1]))

    assert notification(articles, forum) == (
        f"anomaly at a (persistent) and {more} more — check the run reports"
    )


@pytest.mark.parametrize("phase", ["articles", "forum"])
def test_an_anomalous_site_is_named_over_a_repeated_key(phase: str) -> None:
    site = PassResult(0, _report(sites=[_site("odd", persistent=True)]))
    key = PassResult(0, _report(outcomes=["repeated_key"]))
    passes = (site, key) if phase == "articles" else (key, site)

    assert notification(*passes) == "anomaly at odd (persistent) — check the run reports"


# --- across runs --------------------------------------------------------------

FAILED = PassResult(1, None)


def _articles(*sites: dict[str, Any], outcomes: Sequence[str] = ("dropped",)) -> PassResult:
    return PassResult(0, _report(sites=sites, outcomes=outcomes))


@pytest.mark.parametrize(
    "bad",
    [
        FAILED,
        _articles(_site("odd", persistent=True, consecutive_failures=3)),
        _articles(_site("odd", zero_links=True)),
        _articles(outcomes=["repeated_key"]),
    ],
)
@pytest.mark.parametrize("phase", ["articles", "forum"])
def test_what_lasts_is_told_once_and_told_again_after_it_cleared(
    bad: PassResult, phase: str
) -> None:
    fine = _articles(_site("odd"))
    runs = [bad, bad, bad, fine, bad]

    lines = told_by(*((r, CLEAN) if phase == "articles" else (CLEAN, r) for r in runs))

    assert [line is not None for line in lines] == [True, False, False, False, True]


def test_a_site_that_joins_one_already_told_is_told_alone() -> None:
    a = _site("a", persistent=True, consecutive_failures=3)
    b = _site("b", zero_links=True)

    assert told_by((_articles(a), CLEAN), (_articles(a, b), CLEAN)) == [
        "anomaly at a (persistent) — check the run reports",
        "anomaly at b (zero_links) — check the run reports",
    ]


def test_what_a_line_left_out_is_told_by_the_next_run() -> None:
    odd = _articles(_site("odd", zero_links=True), outcomes=["repeated_key"])

    assert told_by(*[(odd, FAILED)] * 4) == [
        FORUM_FAILED,
        "anomaly at odd (zero_links) — check the run reports",
        ANOMALY,
        None,
    ]


def test_a_site_a_run_could_not_reach_has_not_cleared() -> None:
    broken = _articles(_site("odd", zero_links=True))
    unreached = _articles(_site("odd", consecutive_failures=1))

    assert told_by((broken, CLEAN), (unreached, CLEAN), (broken, CLEAN))[1:] == [None, None]


def test_a_site_has_not_cleared_where_its_pass_left_no_report() -> None:
    broken = _articles(_site("odd", zero_links=True))

    assert told_by((broken, CLEAN), (FAILED, CLEAN), (broken, CLEAN)) == [
        "anomaly at odd (zero_links) — check the run reports",
        ARTICLES_FAILED,
        None,
    ]


def test_a_site_no_longer_gathered_has_cleared() -> None:
    _, told = after_passes({}, _articles(_site("odd", zero_links=True)), CLEAN, now=0)

    assert after_passes(told, _articles(), CLEAN, now=1) == (None, {})


def test_a_pass_with_nothing_to_judge_does_not_show_the_judge_working() -> None:
    """An expired login fails only a run that has something to judge, so the empty runs
    among them would otherwise have each failure told as a new one."""
    idle = _articles(outcomes=[])

    assert told_by((FAILED, CLEAN), (idle, CLEAN), (FAILED, CLEAN))[1:] == [None, None]


def test_a_note_has_not_cleared_where_a_pass_failed() -> None:
    bad = _articles(outcomes=["repeated_key"])

    assert told_by((bad, CLEAN), (CLEAN, FAILED), (bad, CLEAN)) == [ANOMALY, FORUM_FAILED, None]


def test_a_second_note_to_repair_is_told_of_as_well() -> None:
    one = _articles(outcomes=["repeated_key"])
    two = _articles(outcomes=["repeated_key", "repeated_key"])

    assert told_by((one, CLEAN), (two, CLEAN), (two, CLEAN)) == [ANOMALY, ANOMALY, None]


@pytest.mark.parametrize(
    "bad", [FAILED, _articles(_site("odd", zero_links=True)), _articles(outcomes=["repeated_key"])]
)
def test_what_lasts_is_told_again_each_time_a_day_has_passed(bad: PassResult) -> None:
    hours = (0, 23.99, 24, 47.99, 48)

    lines = told_at(*((h, bad, CLEAN) for h in hours))

    assert lines == [lines[0], None, lines[0], None, lines[0]]
    assert lines[0] is not None


def test_what_is_due_again_waits_for_a_run_that_meets_it() -> None:
    broken = _articles(_site("odd", zero_links=True))
    unreached = _articles(_site("odd", consecutive_failures=1))
    line = "anomaly at odd (zero_links) — check the run reports"

    assert told_at((0, broken, CLEAN), (30, unreached, CLEAN), (31, broken, CLEAN)) == [
        line,
        None,
        line,
    ]


def test_a_site_told_again_is_named_with_the_flag_it_raises_now() -> None:
    empty = _articles(_site("odd", zero_links=True))
    down = _articles(_site("odd", persistent=True, consecutive_failures=9))

    assert told_at((0, empty, CLEAN), (24, down, CLEAN))[1] == (
        "anomaly at odd (persistent) — check the run reports"
    )
