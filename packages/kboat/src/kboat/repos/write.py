"""Write a repo note from a `gather` record and what the model judged of it.

Everything mechanical (field order, YAML quoting, de-dup by `url`, body preservation,
the date stamps) is `kboat.write.upsert`'s, so this is only the translation between the
record shape `gather` speaks and the `{slug, fields}` one `upsert` speaks.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kboat.frontmatter import NOTE_READ_ERRORS, parse_frontmatter
from kboat.schema import DIR_BY_TYPE, REPO, ReadmeMark
from kboat.write import WROTE_A_NOTE, upsert

from .refresh import is_gone


@dataclass(frozen=True)
class Classification:
    """The judged fields of a repo note."""

    role: str
    domain: tuple[str, ...]
    summary: str


def _clears_gone(vault: Path, slug: str) -> bool:
    """Whether the note this write updates is ticked `gone`, so the write unticks it.

    A record reaches this writer only from a `gather` that returned `ok` — GitHub
    showed the repository — so a tick saying GitHub no longer shows it is known to
    be false by now, and left in place it would keep `refresh` skipping a
    repository the human just catalogued again. Only ever towards `false`: ticking
    it stays a human act. A note this cannot read is left to `upsert`, which reports
    what it finds there.
    """
    try:
        text = (vault / DIR_BY_TYPE["repo"] / f"{slug}.md").read_text(encoding="utf-8")
        return is_gone(parse_frontmatter(text))
    except NOTE_READ_ERRORS:
        return False


def write_note(
    record: dict[str, Any], judged: Classification, vault: Path, *, today_iso: str
) -> dict[str, object]:
    """Create or update `Repos/<slug>.md`, and return `upsert`'s result.

    The result carries `gone_cleared` where the write took the human's `gone` tick off,
    which they are owed a line about. The caller holds the vault lock.
    """
    fields: dict[str, object] = {
        **record["fields"],
        "type": "repo",
        "title": record["title"],
        "url": record["url"],
        "role": judged.role,
        "domain": list(judged.domain),
        "summary": judged.summary,
        # Only the fact is kept: the error is `gh`'s text, which the vault does not store.
        "readme": ReadmeMark.FETCHED if record["readme_error"] is None else ReadmeMark.UNAVAILABLE,
    }
    clearing = _clears_gone(vault, record["slug"])
    if clearing:
        fields["gone"] = False
    result = upsert(REPO, vault, {"slug": record["slug"], "fields": fields}, today=today_iso)
    if clearing and result["status"] in WROTE_A_NOTE:
        return {**result, "gone_cleared": True}
    return result
