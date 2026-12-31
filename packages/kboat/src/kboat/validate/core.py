"""Check one note's frontmatter against its schema.

Per-field checks (presence, emptiness, kind/enum/date) plus the cross-field rules
a single field can't express, enumerated by `CrossFieldCode` below. The rules
encode the load-bearing invariants from `kboat-notes` ("Cross-field rules"); they
are deliberately conservative so a valid vault reports nothing. `check_repeated_keys`
reads the note's text instead, for the one fault the parsed frontmatter hides.

A state the routine itself is about to resolve is not a rule here: a disposition
with no `filed_date` is reported as a backlog stat instead (`kboat.validate.stats`,
and `kboat-notes` "Backlog stats" for why).
"""

from dataclasses import dataclass
from enum import StrEnum

from kboat.frontmatter import Value, is_iso_date, is_yaml_int, parse_flow_list, repeated_keys
from kboat.schema import BY_TYPE, SOURCE, Field, Kind, NoteSchema, review_link


class CrossFieldCode(StrEnum):
    """Every cross-field code, in the order the owning skill's rule table lists them.

    An enum rather than constants beside a tuple, so that declaring a code and
    enrolling it in the set are one act: the doc-sync gate compares the table's
    `Code` column against `list(CrossFieldCode)`, and a new rule cannot emit
    something the table does not describe and the gate does not see.

    The per-field codes (`missing_field`, `bad_date`, …) are not here — they are
    generated from the schema rather than written per rule, and their prose lives
    in `kboat-vault-conventions`, not in the table this gates.
    """

    AMBIGUOUS = "ambiguous"
    DISTILLED_WITHOUT_DISTILL = "distilled_without_distill"
    BLOCKED_HAS_NOTEBOOK = "blocked_has_notebook"
    NOTEBOOK_URL_MISMATCH = "notebook_url_mismatch"
    PICKED_NON_WEB = "picked_non_web"
    STATUS_ARCHIVED_MISMATCH = "status_archived_mismatch"


@dataclass(frozen=True)
class Violation:
    path: str
    field: str
    code: str
    detail: str = ""

    def to_json(self) -> dict[str, str]:
        out = {"path": self.path, "field": self.field, "code": self.code}
        if self.detail:
            out["detail"] = self.detail
        return out


def _is_empty(value: Value) -> bool:
    # A blank string counts as empty, matching how a cleared field reads back
    # elsewhere (e.g. lifecycle's `notebooklm_id`/`summary` emptiness): a
    # discarded notebook leaves `notebooklm_id: ""`, which must still satisfy the
    # blocked-source invariant (empty notebook) and trip `empty_required` for a
    # required field hand-edited to "".
    return value is None or value == [] or (isinstance(value, str) and not value.strip())


def _links_a_review(value: Value) -> bool:
    if not isinstance(value, str):
        return False
    day = value[-12:-2]  # What a link to a day's review ends in, before its `]]`.
    return is_iso_date(day) and value == review_link(day)


def _kind_violation(f: Field, value: Value) -> str | None:
    if f.kind is Kind.BOOL:
        return None if isinstance(value, bool) else "not_bool"
    if f.kind is Kind.ENUM:
        return None if (isinstance(value, str) and value in f.enum) else "bad_enum"
    if f.kind is Kind.DATE:
        return None if is_iso_date(value) else "bad_date"
    if f.kind is Kind.REVIEW:
        return None if _links_a_review(value) else "bad_review_link"
    if f.kind is Kind.INT:
        # The writer's own definition of a number, so the pair cannot disagree:
        # what it writes bare is what this accepts, and what it had to quote is
        # what this reports.
        return None if (isinstance(value, str) and is_yaml_int(value)) else "not_int"
    if f.kind is Kind.STR_LIST:
        if isinstance(value, list):
            return None
        # An inline list (`topics: [a, b]`) parses as its raw string — accept it
        # when that string really is a sequence, which is the same question the
        # writer asks before re-rendering one. A string that is not is the wrong
        # type, and this is the only place it shows: the writer keeps such a
        # value rather than erasing it, precisely so it is reported here.
        if isinstance(value, str) and f.list_style == "inline":
            return None if parse_flow_list(value) is not None else "not_list"
        return "not_list"
    return None if isinstance(value, str) else "not_str"  # Kind.STR


def _check_fields(schema: NoteSchema, fm: dict[str, Value], path: str) -> list[Violation]:
    out: list[Violation] = []
    for f in schema.fields:
        if f.name not in fm:
            if f.present:
                out.append(Violation(path, f.name, "missing_field"))
            continue
        value = fm[f.name]
        if _is_empty(value):
            if not f.empty_ok:
                out.append(Violation(path, f.name, "empty_required"))
            continue
        code = _kind_violation(f, value)
        if code:
            out.append(Violation(path, f.name, code, f"got {value!r}"))
    return out


def _distilled_without_distill(fm: dict[str, Value], path: str) -> list[Violation]:
    """The one check for both distillable kinds, so they cannot drift apart.

    `distilled_in` is the terminal marker of a distillation `distill` asked for,
    so the link without the flag records a request the note says was never made.
    What follows differs by kind — a source with no disposition left reads as
    active again and has its `filed_date` cleared, returning something already in
    the knowledge graph to the inbox, while a Kindle book has no `filed_date` to
    lose — but the contradiction is the same, and so is the repair.
    """
    if _is_empty(fm.get("distilled_in")) or fm.get("distill") is True:
        return []
    return [
        Violation(path, "distilled_in", CrossFieldCode.DISTILLED_WITHOUT_DISTILL, "distill not set")
    ]


def _notebook_url_mismatches(fm: dict[str, Value], path: str) -> list[Violation]:
    """Each derived URL that is not what the writer would put there.

    The writer cannot produce one, so what this catches is a hand edit. The detail
    carries the value to put back, since no note holds the recipe.
    """
    out: list[Violation] = []
    for f in SOURCE.fields:
        if f.derived is None:
            continue
        source_value, held = fm.get(f.derived.source), fm.get(f.name)
        if _is_empty(source_value):
            if not _is_empty(held):
                detail = f"got {held!r} with no {f.derived.source}"
                out.append(Violation(path, f.name, CrossFieldCode.NOTEBOOK_URL_MISMATCH, detail))
        # An id that is not a string derives nothing: the per-field pass reports it.
        elif isinstance(source_value, str) and held != f.derived.value(source_value):
            detail = f"expected {f.derived.value(source_value)!r}, got {held!r}"
            out.append(Violation(path, f.name, CrossFieldCode.NOTEBOOK_URL_MISMATCH, detail))
    return out


def _source_rules(fm: dict[str, Value], path: str) -> list[Violation]:
    out: list[Violation] = []
    dismiss = fm.get("dismiss") is True
    if dismiss and (fm.get("keep") is True or fm.get("distill") is True):
        out.append(
            Violation(
                path,
                "_dispositions",
                CrossFieldCode.AMBIGUOUS,
                "dismiss combined with keep/distill",
            )
        )
    out += _distilled_without_distill(fm, path)
    if fm.get("blocked") is True and not _is_empty(fm.get("notebooklm_id")):
        out.append(Violation(path, "notebooklm_id", CrossFieldCode.BLOCKED_HAS_NOTEBOOK))
    out += _notebook_url_mismatches(fm, path)
    if fm.get("picked") is True and fm.get("source_type") != "web_page":
        out.append(Violation(path, "picked", CrossFieldCode.PICKED_NON_WEB))
    # No rule here for an empty `url`. It is one invariant and the schema declares
    # it: `url` is not `empty_ok`, so the per-field pass reports a missing line as
    # `missing_field` and a blank value as `empty_required`, one code each. A rule
    # beside that would report the same note twice under two names.
    return out


def _repo_rules(fm: dict[str, Value], path: str) -> list[Violation]:
    # `status` is derived from the `archived` flag (it wins over the date
    # buckets), so the two must agree: status == "archived" iff archived is set.
    archived = fm.get("archived") is True
    if archived and fm.get("status") != "archived":
        return [
            Violation(
                path,
                "status",
                CrossFieldCode.STATUS_ARCHIVED_MISMATCH,
                "archived repo, status != archived",
            )
        ]
    if fm.get("status") == "archived" and not archived:
        return [
            Violation(
                path,
                "archived",
                CrossFieldCode.STATUS_ARCHIVED_MISMATCH,
                "status == archived, flag not set",
            )
        ]
    return []


_RULES = {"source": _source_rules, "kindle": _distilled_without_distill, "repo": _repo_rules}


def check_note(note_type: str, fm: dict[str, Value], path: str) -> list[Violation]:
    """All violations for one parsed note, validated as `note_type`."""
    schema = BY_TYPE[note_type]
    out = _check_fields(schema, fm, path)
    rule = _RULES.get(note_type)
    if rule is not None:
        out += rule(fm, path)
    return out


def check_repeated_keys(text: str, path: str) -> list[Violation]:
    """A `repeated_key` for each key more than one top-level line of the note names.

    Asked of the note's text rather than of its parsed frontmatter, which has
    already kept one line per key and so cannot show that there were two.
    """
    return [
        Violation(path, key, "repeated_key", f"named on {count} top-level lines")
        for key, count in repeated_keys(text).items()
    ]
