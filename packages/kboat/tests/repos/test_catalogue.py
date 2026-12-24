"""Behavior tests for cataloguing one repository (`kboat.repos.catalogue`)."""

from pathlib import Path
from typing import Any

import pytest

from kboat.frontmatter import parse_frontmatter
from kboat.judgement import Calls
from kboat.lock import vault_lock
from kboat.model_call import RunOutput
from kboat.naming import note_slug
from kboat.repos.catalogue import DOMAINS, ROLES, Catalogued, catalogue
from kboat.repos.gather import Verdict

from ..fake_runner import FakeRunner

URL = "https://github.com/google/A2A"
SLUG = note_slug(URL)
RECORD: dict[str, Any] = {
    "url": URL,
    "slug": SLUG,
    "title": "google/A2A",
    "status": Verdict.OK,
    "fields": {
        "description": "An open protocol",
        "language": ["Shell"],
        "topics": ["a2a"],
        "status": "recent",
    },
    "readme_excerpt": "A2A lets agents talk.",
    "readme_error": None,
}
JUDGED = {
    "summary": "エージェント間通信のプロトコル。",
    "role": "framework",
    "domain": ["ai-agents"],
}


def _catalogue(
    vault: Path, *answers: dict[str, Any] | str, record: dict[str, Any] = RECORD
) -> tuple[Catalogued, FakeRunner]:
    runner = FakeRunner(*answers)
    return catalogue(record, vault=vault, today="2026-12-24", calls=Calls(runner)), runner


def _note(vault: Path) -> Path:
    return vault / "Repos" / f"{SLUG}.md"


def test_a_repository_gets_a_note_with_what_the_model_judged(tmp_path: Path) -> None:
    done, runner = _catalogue(tmp_path, JUDGED)

    assert (done.url, done.slug, done.outcome, done.reason) == (URL, SLUG, "created", None)
    assert done.warnings == []
    fm = parse_frontmatter(_note(tmp_path).read_text())
    assert (fm["role"], fm["domain"], fm["summary"]) == (
        "framework",
        "[ai-agents]",
        JUDGED["summary"],
    )
    assert (fm["description"], fm["readme"]) == ("An open protocol", "fetched")
    prompt = runner.calls[0]["prompt"]
    for shown in ("An open protocol", "Shell", "a2a", "A2A lets agents talk."):
        assert shown in prompt


def test_the_model_can_answer_only_with_the_vocabulary(tmp_path: Path) -> None:
    _, runner = _catalogue(tmp_path, JUDGED)

    asked = runner.calls[0]["schema"]["properties"]
    assert asked["role"]["enum"] == list(ROLES)
    assert asked["domain"]["items"]["enum"] == list(DOMAINS)


@pytest.mark.parametrize(
    "answer",
    [
        "the call took longer than 90 s",
        {**JUDGED, "role": "toolkit"},
        {**JUDGED, "domain": ["ai-agents", "blockchain"]},
        {**JUDGED, "domain": []},
        {**JUDGED, "domain": ["ml", "data", "media", "general"]},
        {**JUDGED, "summary": " "},
        {**JUDGED, "summary": "A protocol for agents."},
        # Chinese: it has ideographs, as Japanese does, but no kana.
        {**JUDGED, "summary": "一个用于构建智能体的开源框架。"},
        # The middle dot sits in the katakana block, but Chinese uses it too.
        {**JUDGED, "summary": "史蒂夫・乔布斯的开源框架。"},
    ],
)
def test_a_repository_not_judged_gets_no_note_and_waits(
    tmp_path: Path, answer: dict[str, Any] | str
) -> None:
    done, _ = _catalogue(tmp_path, answer)

    assert done.outcome == "retry"
    assert done.reason
    assert not _note(tmp_path).exists()


def test_a_domain_named_twice_is_written_once(tmp_path: Path) -> None:
    _catalogue(tmp_path, {**JUDGED, "domain": ["ml", "ml"]})

    assert parse_frontmatter(_note(tmp_path).read_text())["domain"] == "[ml]"


@pytest.mark.parametrize(
    ("answered", "written"),
    [
        (["devtools", "general"], "[devtools]"),
        (["general", "devtools"], "[devtools]"),
        (["general"], "[general]"),
    ],
)
def test_general_is_written_only_where_no_other_domain_is_named(
    tmp_path: Path, answered: list[str], written: str
) -> None:
    done, _ = _catalogue(tmp_path, {**JUDGED, "domain": answered})

    assert done.outcome == "created"
    assert parse_frontmatter(_note(tmp_path).read_text())["domain"] == written


def test_a_repository_classified_without_its_readme_says_so(tmp_path: Path) -> None:
    record = {**RECORD, "readme_excerpt": "", "readme_error": "HTTP 403: rate limited"}

    done, _ = _catalogue(tmp_path, JUDGED, record=record)

    assert done.outcome == "created"
    assert any("HTTP 403" in w for w in done.warnings)
    assert parse_frontmatter(_note(tmp_path).read_text())["readme"] == "unavailable"


def test_cataloguing_again_clears_a_gone_tick_and_says_so(tmp_path: Path) -> None:
    _catalogue(tmp_path, JUDGED)
    path = _note(tmp_path)
    path.write_text(path.read_text().replace("gone: false", "gone: true"))

    done, _ = _catalogue(tmp_path, JUDGED)

    assert done.outcome == "updated"
    assert any("gone" in w for w in done.warnings)
    assert parse_frontmatter(path.read_text())["gone"] is False


@pytest.mark.parametrize(
    ("verdict", "outcome", "why"),
    [
        (Verdict.ERROR_META, "retry", "gh did not answer: HTTP 502"),
        (Verdict.DEFECT_PAYLOAD, "needs_human", "could not be read: HTTP 502"),
        (Verdict.SKIP_NOT_A_REPO, "not_a_repository", "not a repository's own"),
        (Verdict.SKIP_NO_SUCH_REPO, "not_a_repository", "shows this login no repository"),
        (Verdict.SOURCE_FILE, "not_a_repository", "not a repository's own"),
    ],
)
def test_a_link_with_no_repository_to_read_is_not_judged(
    tmp_path: Path, verdict: Verdict, outcome: str, why: str
) -> None:
    failed = verdict in (Verdict.ERROR_META, Verdict.DEFECT_PAYLOAD)
    record = {"url": URL, "status": verdict} | ({"error": "HTTP 502"} if failed else {})

    done, runner = _catalogue(tmp_path, record=record)

    assert (done.url, done.outcome) == (URL, outcome)
    assert done.reason is not None and why in done.reason
    assert runner.calls == []


def test_a_note_that_is_not_this_repository_is_left_for_a_person(tmp_path: Path) -> None:
    _catalogue(tmp_path, JUDGED)
    path = _note(tmp_path)
    path.write_text(path.read_text().replace(URL, "https://github.com/evil/clone"))
    before = path.read_text()

    done, _ = _catalogue(tmp_path, JUDGED)

    assert done.outcome == "needs_human"
    assert done.reason is not None and "collision" in done.reason
    assert path.read_text() == before


def test_a_note_that_cannot_be_read_is_left_for_a_person(tmp_path: Path) -> None:
    _note(tmp_path).parent.mkdir()
    _note(tmp_path).write_text("no frontmatter here\n")

    done, _ = _catalogue(tmp_path, JUDGED)

    assert done.outcome == "needs_human"
    assert _note(tmp_path).read_text() == "no frontmatter here\n"


def test_a_vault_that_cannot_be_locked_is_left_for_a_person(tmp_path: Path) -> None:
    done, _ = _catalogue(tmp_path / "missing", JUDGED)

    assert done.outcome == "needs_human"
    assert done.reason is not None and "cannot take the vault lock" in done.reason


def test_the_vault_is_free_to_others_while_the_model_answers(tmp_path: Path) -> None:
    class Meanwhile(FakeRunner):
        def run(self, **kw: Any) -> RunOutput:
            with vault_lock(tmp_path, wait_s=0):
                return super().run(**kw)

    done = catalogue(RECORD, vault=tmp_path, today="2026-12-24", calls=Calls(Meanwhile(JUDGED)))

    assert done.outcome == "created"


@pytest.mark.usefixtures("brief_lock_wait")
def test_a_vault_another_run_holds_is_tried_again(tmp_path: Path) -> None:
    with vault_lock(tmp_path):
        done, _ = _catalogue(tmp_path, JUDGED)

    assert done.outcome == "retry"
    assert not _note(tmp_path).exists()
