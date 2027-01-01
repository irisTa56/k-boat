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


def _site(site_id: str = "s", **status: Any) -> dict[str, Any]:
    return {
        "site_id": site_id,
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
