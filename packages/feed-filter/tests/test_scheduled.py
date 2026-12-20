"""Which notification a scheduled run's two passes call for."""

from collections.abc import Sequence
from typing import Any

import pytest

from feed_filter.scheduled import (
    ANOMALY,
    ARTICLES_FAILED,
    FORUM_FAILED,
    PassResult,
    notification,
)


def _site(**status: Any) -> dict[str, Any]:
    return {
        "site_id": "s",
        "zero_links": False,
        "persistent": False,
        "unexpected_error": False,
        **status,
    }


def _report(
    *, sites: Sequence[dict[str, Any]] = (), outcomes: Sequence[str] = ()
) -> dict[str, Any]:
    return {
        "stopped": None,
        "sites": list(sites),
        "entries": [{"outcome": o} for o in outcomes],
    }


CLEAN = PassResult(0, _report(sites=[_site()], outcomes=["kept", "dropped", "locked"]))


def test_clean_passes_call_for_nothing() -> None:
    assert notification(CLEAN, CLEAN) is None


@pytest.mark.parametrize(
    "report",
    [
        _report(sites=[_site(persistent=True)]),
        _report(sites=[_site(zero_links=True)]),
        _report(outcomes=["kept", "repeated_key"]),
    ],
    ids=["persistent", "zero_links", "repeated_key"],
)
@pytest.mark.parametrize("phase", ["articles", "forum"])
def test_an_anomaly_in_either_pass_calls_for_a_look(report: dict[str, Any], phase: str) -> None:
    odd = PassResult(0, report)
    passes = (odd, CLEAN) if phase == "articles" else (CLEAN, odd)

    assert notification(*passes) == ANOMALY


def test_a_failed_pass_outranks_an_anomaly_and_the_article_pass_the_forum_pass() -> None:
    odd = PassResult(0, _report(sites=[_site(persistent=True)]))
    failed = PassResult(1, None)

    assert notification(odd, failed) == FORUM_FAILED
    assert notification(failed, failed) == ARTICLES_FAILED


@pytest.mark.parametrize("phase", ["articles", "forum"])
def test_an_unclassified_error_alone_calls_for_a_look(phase: str) -> None:
    # A site whose gather raises every run never becomes persistent, so only this flag
    # tells a person.
    odd = PassResult(0, _report(sites=[_site(unexpected_error=True)]))
    passes = (odd, CLEAN) if phase == "articles" else (CLEAN, odd)

    assert notification(*passes) == ANOMALY
