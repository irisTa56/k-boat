"""Catalogue one GitHub repository: judge what it is, and write its note.

The step the queue (`kboat.ingest.drain`) and `kboat-repos add` share, from a `gather`
record on. A repository the model did not judge gets no note: the classification is made
once and nothing makes it again, so a thin one would stay.
"""

import re
from dataclasses import dataclass, field
from enum import StrEnum, auto
from pathlib import Path
from typing import Any

from kboat.frontmatter import NOTE_READ_ERRORS
from kboat.judgement import (
    STRING,
    UNTRUSTED,
    Calls,
    NotJudgedError,
    answer_schema,
    one_line,
)
from kboat.lock import VaultLockedError, vault_lock
from kboat.write import WROTE_A_NOTE, BadInputError

from .gather import Verdict
from .write import Classification, write_note

ROLES = ("library", "framework", "cli-tool", "application", "recipe", "sample")
# `general` comes last, since it is for what none of the others fits.
DOMAINS = (
    "ai-agents",
    "ai-infrastructure",
    "ml",
    "devtools",
    "web-development",
    "infrastructure",
    "data",
    "distributed-systems",
    "security",
    "robotics",
    "embedded-iot",
    "geospatial",
    "media",
    "general",
)
_MAX_DOMAINS = 3
# The kana letters, since a Chinese sentence has ideographs too, and can hold the `・` of the
# katakana block.
_JAPANESE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")

_CLASSIFY = (
    """You classify a GitHub repository for a personal catalogue.

You are given its name, description, languages and topics as GitHub shows them, and the \
start of its README, which may be missing. Judge from these alone.

- `summary`: one or two sentences in Japanese, in plain 常体 style: what the project is, and \
who it is for. No marketing language and no Markdown. Write names and established acronyms \
(LLM, SDK, MCP) as they are spelled in English.
- `role`: what a user does with it.
  - `library`: calls it from their own code.
  - `framework`: builds their own program inside the structure it gives.
  - `cli-tool`: runs it as a command.
  - `application`: runs or uses it as a finished program or service.
  - `recipe`: follows or applies it: a guide, a course, prompts or agent skills, templates.
  - `sample`: reads or runs it to see how something is done: example code, notebooks, the \
code of a paper.
- `domain`: the one to three fields it belongs to, the closest first. Name one only where \
someone browsing that field would look for this project.
  - Storage and search are `data`. Messaging, networking and blockchain are \
`distributed-systems`. Cloud and observability are `infrastructure`. APIs, gateways and \
microservices are `web-development`. Code intelligence is `devtools`. OSINT is `security`. \
Transportation is `geospatial`. Embedded devices, IoT and home automation are \
`embedded-iot`. Graphics, audio and games are `media`.
  - `general` stands alone, for a project none of the others fits.
"""
    + UNTRUSTED
)
_CLASSIFY_SCHEMA = answer_schema(
    summary=STRING,
    role={"type": "string", "enum": list(ROLES)},
    domain={
        "type": "array",
        "items": {"type": "string", "enum": list(DOMAINS)},
        "minItems": 1,
        "maxItems": _MAX_DOMAINS,
    },
)


class Outcome(StrEnum):
    """How cataloguing one link ended. A note stands for it after the first two alone."""

    CREATED = auto()
    UPDATED = auto()
    # The link is a page on GitHub, or GitHub shows this login no repository there.
    NOT_A_REPOSITORY = auto()
    # A passing failure, which the next run may not meet.
    RETRY = auto()
    # No run clears it.
    NEEDS_HUMAN = auto()


CATALOGUED = frozenset({Outcome.CREATED, Outcome.UPDATED})


@dataclass
class Catalogued:
    """One repository's report: how it ended, why no note came of it, and what to know."""

    url: str
    slug: str
    outcome: Outcome
    reason: str | None = None
    warnings: list[str] = field(default_factory=list)


def catalogue(record: dict[str, Any], *, vault: Path, today: str, calls: Calls) -> Catalogued:
    """Classify the repository of a `gather` record and write its note.

    Takes the vault lock for the write alone, so the caller must not hold it.
    """

    def ended(outcome: Outcome, reason: str | None = None) -> Catalogued:
        return Catalogued(record["url"], record.get("slug", ""), outcome, reason)

    match record["status"]:
        case Verdict.ERROR_META:
            return ended(Outcome.RETRY, f"gh did not answer: {record['error']}")
        case Verdict.DEFECT_PAYLOAD:
            return ended(Outcome.NEEDS_HUMAN, f"gh's answer could not be read: {record['error']}")
        case Verdict.SKIP_NO_SUCH_REPO:
            return ended(
                Outcome.NOT_A_REPOSITORY,
                "gh shows this login no repository there, as it does for a private one the "
                "login may not see; there may still be a page to read",
            )
        case Verdict.SKIP_NOT_A_REPO | Verdict.SOURCE_FILE:
            return ended(Outcome.NOT_A_REPOSITORY, "the URL is not a repository's own")
    try:
        judged = _classify(calls, record)
    except NotJudgedError as exc:
        return ended(Outcome.RETRY, f"the repository was not classified: {exc}")
    try:
        with vault_lock(vault):
            result = write_note(record, judged, vault, today_iso=today)
    except VaultLockedError as exc:
        return ended(Outcome.RETRY, str(exc))
    except (*NOTE_READ_ERRORS, BadInputError) as exc:
        return ended(Outcome.NEEDS_HUMAN, f"the note was not written: {exc}")
    if result["status"] not in WROTE_A_NOTE:
        return ended(Outcome.NEEDS_HUMAN, f"the note was not written: {result}")
    done = ended(Outcome(str(result["status"])))
    if record["readme_error"] is not None:
        done.warnings.append(
            f"classified without its README, which gh did not give: {record['readme_error']}"
        )
    if "gone_cleared" in result:
        done.warnings.append("the note's `gone` tick was cleared: GitHub shows the repository")
    return done


def _classify(calls: Calls, record: dict[str, Any]) -> Classification:
    """Raises `NotJudgedError` where the model gave no classification the note can hold."""
    fields = record["fields"]
    got = calls.ask(
        "classify_repo",
        system_prompt=_CLASSIFY,
        prompt=f"<name>{record['title']}</name>\n"
        f"<description>{fields['description']}</description>\n"
        f"<languages>{', '.join(fields['language'])}</languages>\n"
        f"<topics>{', '.join(fields['topics'])}</topics>\n"
        f"<readme>\n{record['readme_excerpt']}\n</readme>",
        schema=_CLASSIFY_SCHEMA,
    )
    if isinstance(got, str):
        raise NotJudgedError(got)
    role, raw, summary = got.get("role"), got.get("domain"), one_line(got.get("summary"))
    domain = tuple(dict.fromkeys(raw)) if isinstance(raw, list) else ()
    problems = []
    if role not in ROLES:
        problems.append(f"not a role: {role!r}")
    if not 1 <= len(domain) <= _MAX_DOMAINS or not set(domain) <= set(DOMAINS):
        problems.append(f"not one to {_MAX_DOMAINS} of the domains: {raw!r}")
    if not _JAPANESE.search(summary):
        problems.append(f"the summary is not in Japanese: {summary!r}")
    if problems:
        raise NotJudgedError(calls.refused(problems))
    # `general` beside a real field would file the repository where nothing of it fits.
    fitting = tuple(d for d in domain if d != "general")
    return Classification(str(role), fitting or domain, summary)
