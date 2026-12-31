"""The vault's stored `notebooklm_id`s, read against the notebooks an account lists.

Pure joins over two inputs the caller has already read. No NotebookLM call and no
judgement — which absences mean a notebook is gone and which mean the listing is another
account's is the caller's to decide from `counts` (`kboat-notes`, "Procedure: confirm a
stored notebook id").
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from kboat.frontmatter import Value
from kboat.nblm import Notebook

# The id alone answers `resolve`; `in_sweep_set` turns on the rest as well.
ID_FIELDS = ("notebooklm_id",)
MEMBERSHIP_FIELDS = (*ID_FIELDS, "reading", "distill", "dismiss", "blocked", "distilled_in")


class NotAListingError(ValueError):
    """The file is not what `notebooklm list --json` prints on success."""


@dataclass(frozen=True)
class Source:
    slug: str
    frontmatter: dict[str, Value]

    @property
    def notebook_id(self) -> str:
        value = self.frontmatter.get("notebooklm_id")
        return value if isinstance(value, str) else ""


def parse_listing(payload: object) -> list[Notebook]:
    """The notebooks a listing payload holds, or `NotAListingError`.

    Strict on purpose: a failed `notebooklm list … --json > file` leaves an empty
    file or the CLI's `--json` error object, and either read as an account with no
    notebooks would report every stored id as a notebook that is gone.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("notebooks"), list):
        raise NotAListingError("no `notebooks` array")
    notebooks: list[Notebook] = []
    for entry in payload["notebooks"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
            raise NotAListingError("a `notebooks` entry with no `id`")
        title = entry.get("title")
        notebooks.append(
            Notebook(
                id=entry["id"],
                title=title if isinstance(title, str) else "",
                # Only a listing that says a notebook is someone else's leaves it out.
                owned=entry.get("is_owner") is not False,
            )
        )
    return notebooks


# How long a notebook may stand before a note names it: no less than a queue run may take,
# since an ingest makes the notebook first.
UNNAMED_FOR = timedelta(hours=1)


def in_sweep_set(fm: dict[str, Value]) -> bool:
    """`kboat-notebook-health`'s own set: a source the reader has opened that
    nothing else watches — not in the DLQ, not dismissed, not awaiting distillation."""
    if fm.get("reading") is not True:
        return False
    if fm.get("blocked") is True or fm.get("dismiss") is True:
        return False
    return not (fm.get("distill") is True and not fm.get("distilled_in"))


def counts(sources: Sequence[Source], notebooks: Sequence[Notebook]) -> dict[str, int]:
    """How many notes store a notebook id, and how many of those the account lists."""
    listed = {nb.id for nb in notebooks}
    stored = [s.notebook_id for s in sources if s.notebook_id]
    return {"stored_ids": len(stored), "resolved_ids": sum(1 for i in stored if i in listed)}


def unreferenced(
    sources: Sequence[Source], notebooks: Sequence[Notebook], *, listed_at: datetime
) -> list[dict[str, str]] | None:
    """The account's own notebooks no note names, but for one made shortly before
    `listed_at`, which an ingest still under way may be about to name.

    None where no stored id resolves: under another account every notebook listed is one
    no note names, and a vault holding no id gives the listing nothing to be checked
    against.
    """
    if not counts(sources, notebooks)["resolved_ids"]:
        return None
    referenced = {s.notebook_id for s in sources}
    return [
        {"id": nb.id, "title": nb.title}
        for nb in notebooks
        if nb.owned
        and nb.id not in referenced
        and (nb.created_at is None or listed_at - nb.created_at > UNNAMED_FOR)
    ]


def resolve(
    sources: Sequence[Source], notebooks: Sequence[Notebook], ids: Sequence[str]
) -> dict[str, object]:
    listed = {nb.id for nb in notebooks}
    return {
        "ids": [{"notebooklm_id": i, "listed": i in listed} for i in ids],
        "counts": counts(sources, notebooks),
    }
