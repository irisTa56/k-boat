"""Read the notes whose lifecycle the plan decides."""

from pathlib import Path

from kboat.cli import scan_required_dir
from kboat.schema import DIR_BY_TYPE

from .core import Kindle, Source
from .notes import NOTE_READ_ERRORS, parse_frontmatter, repeated_keys


def load_sources(vault: Path) -> tuple[list[Source], list[dict[str, str]], bool]:
    """Scan `Sources/*.md`; the flag is whether `Sources/` itself could not be read."""
    sources: list[Source] = []
    found, anomalies, unread = scan_required_dir(vault, DIR_BY_TYPE["source"])
    for path in found:
        rel = path.relative_to(vault).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            fm = parse_frontmatter(text)
        except NOTE_READ_ERRORS as exc:
            anomalies.append({"path": rel, "error": str(exc)})
            continue
        if fm.get("type") != "source":
            anomalies.append({"path": rel, "error": "frontmatter 'type' is not 'source'"})
            continue
        repeated = tuple(sorted(repeated_keys(text)))
        sources.append(Source.from_frontmatter(path.stem, rel, fm, repeated))
    return sources, anomalies, unread


def load_kindles(vault: Path) -> tuple[list[Kindle], list[dict[str, str]], bool]:
    """Scan `Kindles/*.md`; the flag is whether `Kindles/` itself could not be read.

    A vault with no Kindle books still has the folder, empty: it is in the vault's
    required set, so an absent one is a vault that has not synced rather than one
    holding only sources, and reading it as no Kindle notes is how that vault
    would be distilled as though it were whole.
    """
    kindles: list[Kindle] = []
    found, anomalies, unread = scan_required_dir(vault, DIR_BY_TYPE["kindle"])
    for path in found:
        rel = path.relative_to(vault).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            fm = parse_frontmatter(text)
        except NOTE_READ_ERRORS as exc:
            anomalies.append({"path": rel, "error": str(exc)})
            continue
        if fm.get("type") != "kindle":
            anomalies.append({"path": rel, "error": "frontmatter 'type' is not 'kindle'"})
            continue
        repeated = tuple(sorted(repeated_keys(text)))
        kindles.append(Kindle.from_frontmatter(path.stem, rel, fm, repeated))
    return kindles, anomalies, unread
