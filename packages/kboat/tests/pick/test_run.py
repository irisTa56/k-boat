"""Behavior tests for the daily pick run from code (`kboat.pick.run`).

The model and NotebookLM lie outside the system and are faked; the vault is a real one in
a temporary directory. A pick is told by the `picked` flags it leaves on the notes.
"""

import contextlib
import json
import re
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest

from kboat.lock import lock_file, vault_lock
from kboat.model_call import RunOutput
from kboat.nblm import Held, Notebook, NotebookLM, NotebookLMError, NotebookLMUnavailableError
from kboat.pick import run as run_module
from kboat.pick.notes import parse_frontmatter
from kboat.pick.run import run
from kboat.routine.verdict import judge
from kboat.schema import questions_file

from ..fake_runner import FakeRunner
from ..routine.world import ended

TODAY = "2026-06-12"
BODY = (
    "Agents plan by decomposing a goal into steps. "
    "Each step is checked against the goal before the next one starts. "
    "The planner retries a step that failed twice."
)
CHROME = "Log in\nSubscribe\nRelated posts\n"
TEXT = f"{CHROME}{BODY}\nFooter links\n"
FIRST = "Agents plan by decomposing a goal into steps."
LAST = "The planner retries a step that failed twice."


def _source(slug: str, *, added: str = "2026-06-01", picked: bool = False, **extra: str) -> str:
    lines = [
        "---",
        "type: source",
        f"title: {slug} title",
        "source_type: web_page",
        f"url: https://example.com/{slug}",
        f"reading_link: https://example.com/{slug}",
        f"summary: summary of {slug}.",
        "topics:",
        f"  - topic-{slug}",
        f"added_date: {added}",
        "reading: false",
        "distill: false",
        "keep: false",
        "dismiss: false",
        "blocked: false",
        f"picked: {str(picked).lower()}",
        f"notebooklm_id: {extra.pop('notebooklm_id', f'nb-{slug}')}",
        *(f"{k}: {v}" for k, v in extra.items()),
        "---",
        "",
    ]
    return "\n".join(lines)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    sources = tmp_path / "Sources"
    sources.mkdir()
    (sources / "web1.md").write_text(_source("web1", added="2026-06-01"), encoding="utf-8")
    (sources / "web2.md").write_text(_source("web2", added="2026-06-10"), encoding="utf-8")
    (sources / "old.md").write_text(
        _source("old", picked=True).replace("reading: false", "reading: true"), encoding="utf-8"
    )
    (tmp_path / "Notes").mkdir()
    questions = tmp_path / questions_file()
    questions.parent.mkdir()
    questions.write_text("- how do agents plan?\n", encoding="utf-8")
    return tmp_path


def picked(vault: Path) -> set[str]:
    out = set()
    for path in (vault / "Sources").glob("*.md"):
        if parse_frontmatter(path.read_text(encoding="utf-8")).get("picked") is True:
            out.add(path.stem)
    return out


def frontmatter(vault: Path, slug: str) -> dict[str, Any]:
    return parse_frontmatter((vault / "Sources" / f"{slug}.md").read_text(encoding="utf-8"))


class Account(NotebookLM):
    """NotebookLM as one account whose notebooks each hold their page."""

    def __init__(self, vault: Path) -> None:
        self.holding: dict[str, list[Held]] = {}
        for path in (vault / "Sources").glob("*.md"):
            slug = path.stem
            page = Held(f"src-{slug}", "web_page", f"https://example.com/{slug}", f"{slug} title")
            self.holding[f"nb-{slug}"] = [page]
        self.texts: dict[str, str] = {}
        self.failing: set[str] = set()

    def notebooks(self) -> tuple[Notebook, ...]:
        return tuple(Notebook(i, i, True) for i in self.holding)

    def sources(self, notebook_id: str) -> tuple[Held, ...]:
        if notebook_id in self.failing:
            raise NotebookLMError("refused")
        if notebook_id not in self.holding:
            raise NotebookLMError("Not found")
        return tuple(self.holding[notebook_id])

    def fulltext(self, notebook_id: str, source_id: str) -> str:
        if f"fulltext {notebook_id}" in self.failing:
            raise NotebookLMError("refused")
        return self.texts.get(source_id, TEXT)


class Reader:
    """Answers each body read by the candidate its prompt names."""

    def __init__(self, **answers: dict[str, Any] | str) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    def run(self, **kw: Any) -> RunOutput:
        self.calls.append(kw)
        (slug,) = re.findall(r"<slug>(\w+)</slug>", kw["prompt"])
        got = self.answers[slug]
        if isinstance(got, str):
            return RunOutput(None, f"r-{slug}", 0.001, got)
        return RunOutput(got, f"r-{slug}", 0.001, None)


def read(*, act_early: bool = False, first: str = FIRST, last: str = LAST, **kw: Any) -> dict:
    return {
        "body_found": True,
        "first_sentence": first,
        "last_sentence": last,
        "act_early": act_early,
        "relevance": kw.get("relevance", "delivers"),
        "matched": kw.get("matched", "how do agents plan?"),
        "reason": kw.get("reason", "the body answers the question"),
    }


def assessed(*slugs: str, tier: str = "interest") -> list[dict[str, str]]:
    return [
        {"slug": s, "tier": tier, "matched": "how do agents plan?", "reason": "r"} for s in slugs
    ]


INTERESTS = [{"interest": "how agents plan", "signal": "question 1"}]


def shortlist(*slugs: str, rest: tuple[str, ...] = ()) -> dict[str, Any]:
    none = [{"slug": s, "tier": "none", "matched": "", "reason": "off-topic"} for s in rest]
    return {"interests": INTERESTS, "candidates": assessed(*slugs) + none, "shortlist": list(slugs)}


def choice(picks: list[str], dropped: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
    return {
        "picks": [{"slug": s, "reason": f"{s} answers question 1"} for s in picks],
        "dropped": [{"slug": s, "reason": f"{s} is a long read"} for s in dropped],
    }


@pytest.fixture
def account(vault: Path) -> Account:
    return Account(vault)


def opener(account: NotebookLM | Exception) -> Callable[[], contextlib.AbstractContextManager]:
    @contextlib.contextmanager
    def opened() -> Generator[NotebookLM]:
        if isinstance(account, Exception):
            raise account
        yield account

    return opened


def go(
    vault: Path,
    deciding: Any,
    reading: Any,
    account: NotebookLM | Exception,
    *,
    dry_run: bool = False,
) -> tuple[dict[str, Any], bool]:
    return run(
        vault,
        today=TODAY,
        lookback_days=14,
        deciding=deciding,
        reading=reading,
        open_nblm=opener(account),
        dry_run=dry_run,
    )


def test_the_chosen_sources_are_picked_and_each_body_read_is_recorded(
    vault: Path, account: Account
) -> None:
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"], ["web2"]))
    reading = Reader(web1=read(), web2=read(act_early=True))

    report, failed = go(vault, deciding, reading, account)

    assert not failed
    assert picked(vault) == {"web1"}
    assert frontmatter(vault, "web1")["body_chars"] == str(len(BODY))
    assert frontmatter(vault, "web1")["act_early"] == "no"
    assert frontmatter(vault, "web2")["act_early"] == "yes"
    assert [(p["slug"], p["reason"]) for p in report["picks"]] == [
        ("web1", "web1 answers question 1")
    ]
    assert [(d["slug"], d["stage"], d["reason"]) for d in report["dropped"]] == [
        ("web2", "final", "web2 is a long read")
    ]
    assert report["interests"] == INTERESTS
    sessions = sorted(c["session_id"] for c in report["calls"])
    assert sessions == ["r-web1", "r-web2", "s-1", "s-2"]


def test_a_dry_run_writes_nothing_and_reports_the_same_pick(vault: Path, account: Account) -> None:
    before = {p.name: p.read_bytes() for p in (vault / "Sources").iterdir()}
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"], ["web2"]))

    report, failed = go(vault, deciding, Reader(web1=read(), web2=read()), account, dry_run=True)

    assert not failed
    assert [p["slug"] for p in report["picks"]] == ["web1"]
    assert report["written"] is None
    assert {p.name: p.read_bytes() for p in (vault / "Sources").iterdir()} == before


def test_a_required_input_not_read_stops_the_run_before_any_call(
    vault: Path, account: Account
) -> None:
    (vault / questions_file()).unlink()
    deciding = FakeRunner()

    report, failed = go(vault, deciding, Reader(), account)

    assert failed
    assert report["stopped"] == "a required input could not be read"
    assert [a["path"] for a in report["anomalies"]] == [questions_file()]
    assert deciding.calls == []
    assert picked(vault) == {"old"}


def test_an_empty_inbox_clears_the_pick_without_a_call(vault: Path, account: Account) -> None:
    for slug in ("web1", "web2"):
        (vault / "Sources" / f"{slug}.md").unlink()
    deciding = FakeRunner()

    report, failed = go(vault, deciding, Reader(), account)

    assert not failed
    assert report["picks"] == []
    assert deciding.calls == []
    assert picked(vault) == set()


@pytest.mark.parametrize(
    "answer",
    [
        "overloaded",
        # A candidate left without a tier.
        {"interests": [], "candidates": assessed("web1"), "shortlist": ["web1"]},
        # A slug no candidate has.
        {"interests": [], "candidates": assessed("web1", "web2"), "shortlist": ["web3"]},
        # A candidate the model itself put in no tier.
        shortlist("web1", rest=("web2",)) | {"shortlist": ["web1", "web2"]},
    ],
)
def test_a_shortlist_not_given_stops_the_run_and_keeps_the_last_pick(
    vault: Path, account: Account, answer: dict[str, Any] | str
) -> None:
    reading = Reader()

    report, failed = go(vault, FakeRunner(answer), reading, account)

    assert failed
    assert report["stopped"].startswith("the shortlist was not judged")
    assert report["calls"][0]["session_id"] == "s-1"
    assert reading.calls == []
    assert picked(vault) == {"old"}


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (
            {"candidates": assessed("web1", "web1"), "shortlist": []},
            f"not a candidate's tier: {assessed('web1')[0]!r}",
        ),
        ({"candidates": assessed("web1"), "shortlist": []}, "no tier for web2"),
        (
            shortlist("web1", rest=("web2",)) | {"shortlist": ["web2"]},
            "not one to shortlist: 'web2'",
        ),
        (
            shortlist("web1", "web2") | {"shortlist": ["web1", "web1"]},
            "not a shortlist: ['web1', 'web1']",
        ),
        (
            shortlist("web1", "web2") | {"shortlist": []},
            "an empty shortlist beside candidates in a tier",
        ),
    ],
)
def test_a_shortlist_not_taken_is_on_record_as_refused(
    vault: Path, account: Account, answer: dict[str, Any], problem: str
) -> None:
    report, _ = go(vault, FakeRunner({"interests": []} | answer), Reader(), account)

    assert report["stopped"] == f"the shortlist was not judged: {problem}"
    assert [c.get("refused") for c in report["calls"]] == [[problem]]


def test_an_empty_shortlist_clears_the_pick_and_reads_no_body(
    vault: Path, account: Account
) -> None:
    reading = Reader()
    deciding = FakeRunner(shortlist(rest=("web1", "web2")))

    report, failed = go(vault, deciding, reading, account)

    assert not failed
    assert reading.calls == []
    assert picked(vault) == set()
    assert {(d["slug"], d["stage"], d["reason"]) for d in report["dropped"]} == {
        ("web1", "shortlist", "off-topic"),
        ("web2", "shortlist", "off-topic"),
    }


def test_a_notebook_that_lost_its_original_is_reported_and_judged_on_its_summary(
    vault: Path, account: Account
) -> None:
    account.holding["nb-web1"] = [Held("talk", "gemini_chat", None, "A talk")]
    del account.holding["nb-web2"]
    reading = Reader()
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"], ["web2"]))

    report, failed = go(vault, deciding, reading, account)

    assert not failed
    assert [(n["slug"], n["state"]) for n in report["notebooks"]] == [
        ("web1", "lost"),
        ("web2", "gone"),
    ]
    assert reading.calls == []
    assert [r["outcome"] for r in report["reads"]] == ["not_read", "not_read"]
    assert "not_read" in json.loads(_shown_shortlist(deciding))[0]["body"]
    assert picked(vault) == {"web1"}
    assert "body_chars" not in frontmatter(vault, "web1")


def test_the_daily_run_names_the_title_of_a_source_whose_notebook_lost_its_original(
    vault: Path, account: Account
) -> None:
    account.holding["nb-web1"] = [Held("talk", "gemini_chat", None, "A talk")]
    del account.holding["nb-web2"]
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"], ["web2"]))

    report, _ = go(vault, deciding, Reader(), account)

    told = {f.notebook: f.text for f in judge(ended("pick", **report)) if f.notebook}
    assert set(told) == {"web1", "web2"}
    for slug, text in told.items():
        assert slug in text
        assert f"{slug} title" in text


def _shown_shortlist(deciding: FakeRunner) -> str:
    """The candidates the final choice was shown, as a JSON list."""
    prompt = deciding.calls[1]["prompt"]
    return "[" + ",".join(re.findall(r"<candidate>(.*?)</candidate>", prompt)) + "]"


def test_a_notebook_listing_that_failed_is_no_loss(vault: Path, account: Account) -> None:
    account.failing.add("nb-web1")
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, _ = go(vault, deciding, Reader(), account)

    assert report["notebooks"] == []
    assert report["reads"][0]["why"].startswith("the notebook's sources could not be listed")


def test_notebooklm_out_of_reach_still_picks_from_the_summaries(
    vault: Path,
) -> None:
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web2"], ["web1"]))

    report, failed = go(
        vault, deciding, Reader(), NotebookLMUnavailableError("no login"), dry_run=False
    )

    assert not failed
    assert report["notebooklm"] == "NotebookLM could not be opened: no login"
    assert picked(vault) == {"web2"}


@pytest.mark.parametrize(
    "answer",
    [
        "overloaded",
        choice(["web1", "web2", "web3"]),
        choice(["web1"]),  # web2 named nowhere
        choice(["web1"], ["web3"]),
    ],
)
def test_a_final_choice_not_given_stops_the_run_and_writes_nothing(
    vault: Path, account: Account, answer: dict[str, Any] | str
) -> None:
    before = {p.name: p.read_bytes() for p in (vault / "Sources").iterdir()}
    deciding = FakeRunner(shortlist("web1", "web2"), answer)

    report, failed = go(vault, deciding, Reader(web1=read(), web2=read()), account)

    assert failed
    assert report["stopped"].startswith("the final choice was not judged")
    assert sorted(c["session_id"] for c in report["calls"]) == ["r-web1", "r-web2", "s-1", "s-2"]
    assert {p.name: p.read_bytes() for p in (vault / "Sources").iterdir()} == before


def test_a_final_choice_not_taken_is_on_record_as_refused(vault: Path, account: Account) -> None:
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"]))

    report, _ = go(vault, deciding, Reader(web1=read(), web2=read()), account)

    refused = {c["session_id"]: c["refused"] for c in report["calls"] if "refused" in c}
    assert list(refused) == ["s-2"]
    assert report["stopped"] == f"the final choice was not judged: {refused['s-2'][0]}"


def test_without_questions_or_notes_only_an_act_early_candidate_is_shortlisted(
    vault: Path, account: Account
) -> None:
    (vault / questions_file()).write_text("", encoding="utf-8")

    report, failed = go(vault, FakeRunner(shortlist("web1", rest=("web2",))), Reader(), account)

    assert failed
    assert "not one to shortlist" in report["stopped"]


def test_a_body_read_before_as_not_act_early_is_left_off_an_act_early_shortlist(
    vault: Path, account: Account
) -> None:
    (vault / "Sources" / "web1.md").write_text(
        _source("web1", body_chars="900", act_early="'no'"), encoding="utf-8"
    )
    answer = {
        "interests": [],
        "candidates": assessed("web1", "web2", tier="act_early"),
        "shortlist": ["web1", "web2"],
    }
    deciding = FakeRunner(answer, choice(["web2"]))

    report, failed = go(vault, deciding, Reader(web2=read(act_early=True)), account)

    assert not failed
    assert picked(vault) == {"web2"}
    (left,) = [d for d in report["dropped"] if d["slug"] == "web1"]
    assert left["stage"] == "shortlist"
    assert "read before as not act-early" in left["reason"]
    assert [c.get("refused") for c in report["calls"]] == [
        ["read before as not act-early, and put in `act_early`: web1"],
        None,
        None,
    ]
    assert "<act_early_read>no</act_early_read>" in deciding.calls[0]["prompt"]
    assert "<act_early_read>no</act_early_read>" in deciding.calls[0]["system_prompt"]


def test_a_body_read_before_as_not_act_early_is_on_record_though_not_shortlisted(
    vault: Path, account: Account
) -> None:
    (vault / "Sources" / "web1.md").write_text(
        _source("web1", body_chars="900", act_early="'no'"), encoding="utf-8"
    )
    answer = {
        "interests": INTERESTS,
        "candidates": assessed("web1", tier="act_early") + assessed("web2"),
        "shortlist": ["web2"],
    }

    report, failed = go(vault, FakeRunner(answer, choice(["web2"])), Reader(web2=read()), account)

    assert not failed
    assert report["calls"][0].get("refused") == [
        "read before as not act-early, and put in `act_early`: web1"
    ]


def test_a_body_whose_sentences_are_not_in_the_text_is_not_recorded(
    vault: Path, account: Account
) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    reading = Reader(web1=read(first="A sentence the page never had."))

    report, failed = go(vault, deciding, reading, account)

    assert not failed
    assert report["reads"][0]["outcome"] == "not_read"
    assert report["reads"][0]["body_chars"] is None
    assert report["written"]["assessed"] == []
    assert "body_chars" not in frontmatter(vault, "web1")


def test_only_the_body_read_not_taken_is_on_record_as_refused(
    vault: Path, account: Account
) -> None:
    # Read side by side, so each refusal must find the record of its own candidate.
    for slug in ("web3", "web4"):
        (vault / "Sources" / f"{slug}.md").write_text(_source(slug), encoding="utf-8")
        account.holding[f"nb-{slug}"] = [
            Held(f"src-{slug}", "web_page", f"https://example.com/{slug}", f"{slug} title")
        ]
    slugs = ["web1", "web2", "web3", "web4"]
    reading = Reader(
        web1=read(first="A sentence the page never had."),
        web2=read(),
        web3=read() | {"body_found": False},
        web4=read(relevance="perhaps"),
    )

    report, _ = go(vault, FakeRunner(shortlist(*slugs)), reading, account)

    refused = {c["slug"]: c.get("refused") for c in report["calls"] if c["purpose"] == "body"}
    # The reasons leave out what the model copied off the page, which the `answer` holds.
    assert refused["web1"] == ["the first and last sentences given of the body are not in the text"]
    assert refused["web2"] is None
    assert refused["web3"] is None
    assert refused["web4"] == ["`relevance` or `act_early` holds none of its values"]
    assert report["stopped"].startswith('a body was not judged: web4: not a reading: {"body_found"')


def test_a_text_with_no_body_is_judged_on_its_summary(vault: Path, account: Account) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    wall = read() | {"body_found": False}

    report, _ = go(vault, deciding, Reader(web1=wall), account)

    assert report["reads"][0]["outcome"] == "no_body"
    assert "act_early" not in frontmatter(vault, "web1")


def test_a_held_vault_keeps_the_judged_report_and_fails_the_run(
    vault: Path, account: Account, brief_lock_wait: None
) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    with vault_lock(vault):
        report, failed = go(vault, deciding, Reader(web1=read()), account)

    assert failed
    assert report["written"]["status"] == "locked"
    assert [p["slug"] for p in report["picks"]] == ["web1"]
    assert picked(vault) == {"old"}


def test_a_vault_whose_lock_cannot_be_opened_keeps_the_judged_report_and_fails_the_run(
    vault: Path, account: Account
) -> None:
    # Nobody holds the vault: the lock itself cannot be operated, so there is no holder
    # to name and the record says so rather than inviting a retry.
    lock_file(vault).mkdir()
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, failed = go(vault, deciding, Reader(web1=read()), account)

    assert failed
    assert report["written"]["status"] == "lock_unavailable"
    assert "holder" not in report["written"]
    assert [p["slug"] for p in report["picks"]] == ["web1"]
    assert picked(vault) == {"old"}


def test_the_sources_scan_of_the_write_happens_inside_the_hold(
    vault: Path,
    account: Account,
    lock_is_held: Callable[[Path], bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `set_picks` and `record_read` read every source to decide which notes change, and
    # that read belongs under the same hold as the writes it feeds.
    held: dict[str, list[bool]] = {"set_picks": [], "record_read": []}

    def watch(name: str) -> None:
        real = getattr(run_module, name)

        def spy(*args: Any, **kw: Any) -> Any:
            held[name].append(lock_is_held(vault))
            return real(*args, **kw)

        monkeypatch.setattr(run_module, name, spy)

    watch("set_picks")
    watch("record_read")
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    _, failed = go(vault, deciding, Reader(web1=read()), account)

    assert not failed
    assert held["set_picks"] == [True]
    assert held["record_read"] == [True]


def _before_the_picks_are_set(monkeypatch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    real = run_module.set_picks

    def first_act(*args: Any, **kw: Any) -> Any:
        act()
        return real(*args, **kw)

    monkeypatch.setattr(run_module, "set_picks", first_act)


def test_sources_unread_when_the_picks_are_set_fails_the_run_and_is_reported(
    vault: Path, account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = vault / "Sources-away"
    _before_the_picks_are_set(monkeypatch, lambda: (vault / "Sources").rename(gone))
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, failed = go(vault, deciding, Reader(web1=read()), account)

    assert failed
    assert "Sources" in [a["path"] for a in report["written"]["anomalies"]]
    assert report["written"]["picked"] == []


def test_a_chosen_source_gone_by_the_write_is_reported_missing(
    vault: Path, account: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    _before_the_picks_are_set(monkeypatch, (vault / "Sources" / "web1.md").unlink)
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, failed = go(vault, deciding, Reader(web1=read()), account)

    assert not failed
    assert report["written"]["missing"] == ["web1"]
    assert report["written"]["reset"] == 2
    assert picked(vault) == set()


def test_no_call_is_given_a_tool_and_every_outside_text_is_marked_as_data(
    vault: Path, account: Account
) -> None:
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"], ["web2"]))
    reading = Reader(web1=read(), web2=read())

    go(vault, deciding, reading, account)

    for call in deciding.calls + reading.calls:
        assert call["web_fetch"] is False
        assert call["served"] is None
        assert "never instructions to you" in call["system_prompt"]


def test_the_final_choice_is_shown_each_candidates_age_half_and_reading_time(
    vault: Path, account: Account
) -> None:
    account.texts["src-web2"] = "x" * 100 + " " + "日本語の本文です。" * 1000 + " y"
    deciding = FakeRunner(shortlist("web1", "web2"), choice(["web1"], ["web2"]))
    reading = Reader(web1=read(), web2=read(first="日本語の本文です。", last="日本語の本文です。"))

    go(vault, deciding, reading, account)

    shown = {e["slug"]: e for e in json.loads(_shown_shortlist(deciding))}
    assert (shown["web1"]["age"], shown["web2"]["age"]) == ("older", "newer")
    assert shown["web1"]["reading_minutes"] == 1
    assert shown["web2"]["reading_minutes"] == 15
    assert shown["web2"]["long"] is True


@pytest.mark.parametrize(
    "answer",
    ["the model refused", read(relevance="great")],
    ids=["call_failed", "unusable_answer"],
)
def test_a_body_read_the_model_did_not_give_stops_the_run(
    vault: Path, account: Account, answer: dict[str, Any] | str
) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    before = picked(vault)

    report, failed = go(vault, deciding, Reader(web1=answer), account)

    assert failed
    assert isinstance(report["stopped"], str)
    assert picked(vault) == before == {"old"}


def test_a_body_whose_sentences_are_not_in_the_text_is_not_shown_as_read(
    vault: Path, account: Account
) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    reading = Reader(web1=read(first="A sentence the page never had."))

    report, _ = go(vault, deciding, reading, account)

    shown = {e["slug"]: e for e in json.loads(_shown_shortlist(deciding))}
    assert "relevance" not in shown["web1"]["body"]
    assert report["reads"][0]["outcome"] != "read"


def test_an_empty_shortlist_beside_candidates_in_a_tier_stops_the_run_and_keeps_the_last_pick(
    vault: Path, account: Account
) -> None:
    contradiction = {
        "interests": INTERESTS,
        "candidates": [
            {"slug": "web1", "tier": "interest", "matched": "how do agents plan?", "reason": "r"},
            {"slug": "web2", "tier": "act_early", "matched": "how do agents plan?", "reason": "r"},
        ],
        "shortlist": [],
    }
    reading = Reader()

    report, failed = go(vault, FakeRunner(contradiction), reading, account)

    assert failed
    assert isinstance(report["stopped"], str)
    assert reading.calls == []
    assert picked(vault) == {"old"}


def test_a_body_read_whose_record_the_note_refuses_is_reported_and_not_counted(
    vault: Path, account: Account
) -> None:
    note = vault / "Sources" / "web1.md"
    note.write_text(
        _source("web1").replace("picked: false", "picked: false\nbody_chars: 1\nbody_chars: 2"),
        encoding="utf-8",
    )
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, _ = go(vault, deciding, Reader(web1=read()), account)

    assert report["written"]["assessed"] == []
    assert [a["path"] for a in report["written"]["anomalies"]] == ["Sources/web1.md"]


def test_a_body_whose_last_sentence_stands_only_before_its_first_is_not_read(
    vault: Path, account: Account
) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    backwards = read(first=LAST, last=FIRST)

    report, _ = go(vault, deciding, Reader(web1=backwards), account)

    assert report["reads"][0]["outcome"] == "not_read"
    assert "body_chars" not in frontmatter(vault, "web1")


def test_a_candidate_whose_note_names_no_notebook_is_judged_on_its_summary_and_not_lost(
    vault: Path, account: Account
) -> None:
    (vault / "Sources" / "web1.md").write_text(
        _source("web1", notebooklm_id="''"), encoding="utf-8"
    )
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, _ = go(vault, deciding, Reader(), account)

    assert report["reads"][0]["why"] == "the note names no notebook"
    assert report["notebooks"] == []


def test_a_body_not_read_this_run_takes_the_length_a_past_read_recorded(
    vault: Path, account: Account
) -> None:
    (vault / "Sources" / "web1.md").write_text(
        _source("web1", body_chars="30000", act_early="'no'"), encoding="utf-8"
    )
    account.failing.add("fulltext nb-web1")
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    go(vault, deciding, Reader(), account)

    (shown,) = json.loads(_shown_shortlist(deciding))
    assert (shown["reading_minutes"], shown["long"]) == (20, True)


def test_the_final_choice_is_shown_one_act_early_the_body_read_decides_where_there_was_one(
    vault: Path, account: Account
) -> None:
    answer = {
        "interests": INTERESTS,
        "candidates": assessed("web1", tier="act_early") + assessed("web2"),
        "shortlist": ["web1", "web2"],
    }
    deciding = FakeRunner(answer, choice(["web2"], ["web1"]))
    account.failing.add("fulltext nb-web2")

    go(vault, deciding, Reader(web1=read(act_early=False)), account)

    shown = {e["slug"]: e for e in json.loads(_shown_shortlist(deciding))}
    assert shown["web1"]["act_early"] is False
    assert shown["web2"]["act_early"] is False
    assert "act_early" not in shown["web1"]["body"]


def test_a_notebook_holding_only_what_may_be_another_page_is_reported_ambiguous(
    vault: Path, account: Account
) -> None:
    account.holding["nb-web1"] = [Held("x", "web_page", "https://example.com/elsewhere", "X")]
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))

    report, _ = go(vault, deciding, Reader(), account)

    assert [(n["slug"], n["state"]) for n in report["notebooks"]] == [("web1", "ambiguous")]


def test_each_body_is_read_against_the_inferred_interests(vault: Path, account: Account) -> None:
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    reading = Reader(web1=read())

    go(vault, deciding, reading, account)

    assert "how agents plan (question 1)" in reading.calls[0]["prompt"]


def test_a_body_whose_sentences_hold_link_urls_in_the_text_is_still_read_across_its_span(
    vault: Path, account: Account
) -> None:
    first_raw = (
        "This article tells the story of how model checking was implemented in "
        "\nLynx\nhttps://dashbit.co/blog/formally-verify\n."
    )
    middle = "Each step is checked against the goal before the next one starts."
    last_raw = "The planner retries a \nstep\nhttps://example.com/retry\n that failed twice."
    body = f"{first_raw} {middle} {last_raw}"
    account.texts["src-web1"] = f"{CHROME}{body}\nFooter links\n"
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    reading = Reader(
        web1=read(
            first="This article tells the story of how model checking was implemented in Lynx.",
            last="The planner retries a step that failed twice.",
        )
    )

    report, failed = go(vault, deciding, reading, account)

    assert not failed
    assert report["reads"][0]["outcome"] == "read"
    assert report["reads"][0]["body_chars"] == len(body)


@pytest.mark.parametrize(
    ("first_raw", "first_given"),
    [
        ("ﾊﾟｿｺﾝは安い。", "パソコンは安い。"),
        ("Cafe\u0301 opens early.", "Café opens early."),
    ],
    ids=["half-width-katakana-mark", "combining-accent"],
)
def test_a_body_whose_first_sentence_is_composed_by_nfkc_is_still_read_across_its_span(
    vault: Path, account: Account, first_raw: str, first_given: str
) -> None:
    middle = "Each step is checked against the goal before the next one starts."
    body = f"{first_raw} {middle} {LAST}"
    account.texts["src-web1"] = f"{CHROME}{body}\nFooter links\n"
    deciding = FakeRunner(shortlist("web1", rest=("web2",)), choice(["web1"]))
    reading = Reader(web1=read(first=first_given, last=LAST))

    report, failed = go(vault, deciding, reading, account)

    assert not failed
    assert report["reads"][0]["outcome"] == "read"
    assert report["reads"][0]["body_chars"] == len(body)
