"""The vault note schema and the vault's layout, as a single declarative source.

This is the code-authoritative description of the *mechanical* frontmatter schema
for each note type — field names, order, kinds, defaults, which fields are
always-present booleans (the Obsidian Base filters depend on that), the enum
domains, and which fields follow from another. The owning skill remains the source of
truth for what each field *means* (semantics, lifecycle) and points here for the
mechanical list: `kboat-notes` for the K-Boat types (`SOURCE`/`KINDLE`/`REPO`),
`kboat-feed-notes` for the feed-filter type (`FEED`). The shared contract around this
schema — the sync gate and `kboat-validate` — is the `kboat-vault-conventions` skill.

The validator (which checks every vault note against its schema) and the note
writers (which assemble a note in this field order) both read it; the field tuple
order *is* the canonical frontmatter order.

Alongside the schema it holds where the vault keeps things — `DIR_BY_TYPE` and the
non-schema paths beside it — read by every tool that resolves a vault path. That
belongs here for the same reason the field order does: one declaration, so two
tools cannot disagree about the same folder.
"""

import os
from dataclasses import dataclass
from enum import Enum, StrEnum, auto


class Kind(Enum):
    ENUM = auto()  # one of a fixed set of strings
    BOOL = auto()  # true / false
    DATE = auto()  # YYYY-MM-DD
    REVIEW = auto()  # a link to one day's review, as `review_link` writes it
    STR = auto()  # any scalar string (URLs, ISO timestamps, loose dates)
    INT = auto()  # an integer
    STR_LIST = auto()  # a list of strings


@dataclass(frozen=True)
class Derived:
    """How a field's value follows from another field of the same note.

    Declared rather than left to each caller, because a value the caller composes
    is one the note can hold wrong with nothing in the write to say so. The writer
    sets the field from this and `kboat-validate` compares it against this, so the
    two share one recipe.
    """

    source: str  # the field this one follows
    template: str  # the value, with `{}` standing for the source field's

    def value(self, source_value: str) -> str:
        return self.template.format(source_value)


@dataclass(frozen=True)
class Field:
    """One frontmatter field.

    `empty_ok` allows the key to be present with an empty value (`filed_date:`, an
    empty `summary`, `tags: []`). A BOOL is never `empty_ok` — that is exactly the
    always-present-boolean invariant the Base filters rely on. `default` and
    `list_style` are for the writers (Slice 2); validation ignores them. `derived`
    makes the field the writer's alone (`kboat-vault-conventions` "The write
    contract").
    """

    name: str
    kind: Kind
    empty_ok: bool = False
    present: bool = True  # the key must exist (set False where the key may be absent)
    enum: tuple[str, ...] = ()
    default: object | None = None
    list_style: str = "block"  # "block" or "inline" (repo lists are inline)
    stamp: str = (
        ""  # "created" (set to today on create, preserved after) / "refreshed" (every write)
    )
    derived: Derived | None = None


@dataclass(frozen=True)
class NoteSchema:
    type: str
    fields: tuple[Field, ...]
    # The frontmatter field whose value uniquely identifies the note, used to
    # detect a slug collision on update (None when the slug itself is the
    # identity, e.g. a Kindle ASIN).
    identity: str | None = None
    # How the note carries a body: "none" (frontmatter only), "verbatim" (free
    # markdown after the fence, e.g. Kindle highlights), or "notes" (a `## Notes`
    # section, e.g. a repo's human notes).
    body: str = "none"

    @property
    def url_named(self) -> bool:
        """Whether the filename is `kboat.naming.note_slug` of `identity`.

        Derived rather than declared per schema: it licenses the writer to
        recompute a slug and refuse a note that does not match, and it is what
        `kboat-note migrate-slugs` scans, so a new type that forgot to opt in
        would lose both silently. The identity field of a URL-named type is
        called `url` — the vault's own convention, which `kboat-validate` and
        every writer already read by that name — so declaring one under another
        name is the case to revisit this with. A Kindle note's ASIN slug is an
        id, not a hash of anything, so nothing there can be recomputed.
        """
        return self.identity == "url"

    def field_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields)

    def get(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)


class ReadmeMark(StrEnum):
    """The values of a repo note's `readme` field.

    Declared as an enum rather than only as the field's tuple because the writer
    names single values of it, and `test_doc_value_sets` compares `kboat-notes`'
    enumeration of the set against this one declaration.
    """

    FETCHED = "fetched"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


def _bool(name: str) -> Field:
    return Field(name, Kind.BOOL, default=False)


SOURCE = NoteSchema(
    "source",
    fields=(
        Field("type", Kind.ENUM, enum=("source",), default="source"),
        Field("title", Kind.STR),
        Field("reading_link", Kind.STR),
        Field(
            "gemini_url",
            Kind.STR,
            empty_ok=True,
            present=False,
            derived=Derived("notebooklm_id", "https://gemini.google.com/notebook/{}"),
        ),
        _bool("reading"),
        _bool("distill"),
        _bool("keep"),
        _bool("dismiss"),
        Field("source_type", Kind.ENUM, enum=("web_page", "pdf")),
        # Every ingest path writes the queued URL, a PDF's included, and the slug
        # is that URL's hash — so a source with no `url` is a note nothing can
        # show to be about anything. Not `empty_ok`, on either type.
        Field("url", Kind.STR),
        Field("summary", Kind.STR, empty_ok=True),
        Field("topics", Kind.STR_LIST, empty_ok=True),
        Field("added_date", Kind.DATE, stamp="created"),
        Field("filed_date", Kind.DATE, empty_ok=True),
        Field("distilled_in", Kind.REVIEW, empty_ok=True),
        _bool("blocked"),
        _bool("picked"),
        # What the daily pick's body read found, absent until the first read, so
        # neither is a Base boolean: `act_early` is a two-valued enum for that.
        Field("body_chars", Kind.INT, present=False),
        Field("act_early", Kind.ENUM, enum=("yes", "no"), present=False),
        Field("notebooklm_id", Kind.STR, empty_ok=True, present=False),
        Field(
            "notebooklm_url",
            Kind.STR,
            empty_ok=True,
            present=False,
            derived=Derived("notebooklm_id", "https://notebooklm.google.com/notebook/{}"),
        ),
        Field("quiz_id", Kind.STR, empty_ok=True, present=False),
        Field("quiz_dropped", Kind.BOOL, present=False),
        Field("quiz_completed_dates", Kind.STR_LIST, empty_ok=True, present=False),
        Field("quiz_checked_date", Kind.DATE, empty_ok=True, present=False),
        Field("tags", Kind.STR_LIST, empty_ok=True, list_style="inline"),
    ),
    identity="url",
)

KINDLE = NoteSchema(
    "kindle",
    fields=(
        Field("type", Kind.ENUM, enum=("kindle",), default="kindle"),
        Field("title", Kind.STR),
        Field("reading_link", Kind.STR),
        Field("author", Kind.STR_LIST, empty_ok=True),
        Field("store_link", Kind.STR),
        Field("published", Kind.STR, empty_ok=True),
        Field("publisher", Kind.STR, empty_ok=True),
        _bool("reading"),
        _bool("finished"),
        _bool("distill"),
        Field("distilled_in", Kind.REVIEW, empty_ok=True),
        Field("added_date", Kind.DATE, stamp="created"),
        Field("tags", Kind.STR_LIST, empty_ok=True),
    ),
    body="verbatim",
)

REPO = NoteSchema(
    "repo",
    fields=(
        Field("type", Kind.ENUM, enum=("repo",), default="repo"),
        Field("title", Kind.STR),
        Field("url", Kind.STR),
        Field("homepage", Kind.STR, empty_ok=True),
        _bool("reading"),
        _bool("gone"),
        Field("description", Kind.STR, empty_ok=True),
        Field("language", Kind.STR_LIST, empty_ok=True, list_style="inline"),
        Field("topics", Kind.STR_LIST, empty_ok=True, list_style="inline"),
        Field("stars", Kind.INT, default=0),
        Field("archived", Kind.BOOL, default=False),
        Field("created_at", Kind.DATE, empty_ok=True),
        Field("last_commit", Kind.DATE, empty_ok=True),
        Field("license", Kind.STR, empty_ok=True),
        Field("role", Kind.STR),
        Field("domain", Kind.STR_LIST, empty_ok=True, list_style="inline"),
        Field("summary", Kind.STR, empty_ok=True),
        Field(
            "readme",
            Kind.ENUM,
            enum=tuple(ReadmeMark),
            # `unknown` for the reason `status` defaults to its no-data member: a
            # create that says nothing about the README must not claim it was fetched.
            default=ReadmeMark.UNKNOWN,
        ),
        Field(
            "status",
            Kind.ENUM,
            enum=("recent", "active", "slow", "dormant", "archived", "unknown"),
            # `unknown` is the enum's no-data member, so a create with no `status`
            # (a record assembled without one) yields a valid note rather than an
            # empty value the field does not allow.
            default="unknown",
        ),
        Field("added_date", Kind.DATE, stamp="created"),
        Field("refreshed_date", Kind.DATE, empty_ok=True, stamp="refreshed"),
    ),
    identity="url",
    body="notes",
)

FEED = NoteSchema(
    "feed",
    fields=(
        Field("type", Kind.ENUM, enum=("feed",), default="feed"),
        Field("title", Kind.STR),
        Field("url", Kind.STR),
        _bool("read"),
        _bool("shelved"),
        _bool("dismissed"),
        _bool("wall"),
        Field("feed_kind", Kind.ENUM, enum=("article", "forum")),
        Field("site_id", Kind.STR),
        Field("summary", Kind.STR, empty_ok=True),
        Field("added_date", Kind.DATE, stamp="created"),
    ),
    identity="url",
)

BY_TYPE: dict[str, NoteSchema] = {s.type: s for s in (SOURCE, KINDLE, REPO, FEED)}

# Which vault subdirectory holds each note type.
DIR_BY_TYPE: dict[str, str] = {
    "source": "Sources",
    "kindle": "Kindles",
    "repo": "Repos",
    "feed": "Feeds",
}

# The vault paths that hold no schema-backed note, named here beside
# `DIR_BY_TYPE` so the layout has one home: a second copy of one of these is a
# second answer to where the vault keeps something, and the two diverge silently.
QUEUE_DIR = "Queue"  # the ingest inbox, one capture note per URL
FAILED_DIR = f"{QUEUE_DIR}/Failed"  # the captures an ingest tried in vain, for a person
REVIEWS_DIR = "Reviews"  # one note a day: the daily run's report and the distillations'
PDFS_DIR = "PDFs"  # the downloaded file for each PDF source
# The human's own notes, where `named_notes_dirs` names no other folder. The daily pick takes
# the recently modified ones as its ambient interest signal and ranks without them, so unlike
# the paths above neither this folder nor a named one is a `kboat-doctor` precondition.
NOTES_DIR = "Notes"
# The image for each distilled source that has one. No precondition either: the first image
# saved makes the folder.
INFOGRAPHICS_DIR = "Infographics"
# A note for each question of a quiz that may be wrong. No precondition, as the folder above.
QUIZ_ERRORS_DIR = f"{DIR_BY_TYPE['source']}/QuizErrors"


def review_link(day: str) -> str:
    """The Obsidian link to the review of `day`.

    It names the folder, since a daily note of the human's own can have the same name, and
    the day, whatever name the note has until the day is over."""
    return f"[[{REVIEWS_DIR}/{day}]]"


def latest_review_name() -> str | None:
    """The name the latest review has until its day is over, without its `.md`, or None where it
    is the date."""
    return os.environ.get("KBOAT_LATEST_REVIEW_NAME") or None


# Where the human's own notes are can come from the environment, unlike the other folders
# above: their names and folders are the human's to choose.


def _named(variable: str) -> list[str]:
    """What an environment variable names, separated as `$PATH` is."""
    return [name for name in os.environ.get(variable, "").split(os.pathsep) if name]


def named_notes_dirs() -> list[str]:
    """The folders the daily pick reads in place of `NOTES_DIR`, relative to the vault; empty
    where the human named none."""
    return _named("KBOAT_NOTES_DIRS")


def notes_skip_properties() -> list[str]:
    """The frontmatter properties that, true on one of those notes, keep the daily pick off it."""
    return _named("KBOAT_NOTES_SKIP_PROPERTIES")


def questions_file() -> str:
    """The daily pick's open-questions backlog, relative to the vault."""
    return os.environ.get("KBOAT_QUESTIONS_FILE") or "Boards/Questions.md"
