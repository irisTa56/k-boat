"""End-to-end tests for `kboat-notebooks resolve`."""

import json
from pathlib import Path

import pytest

from kboat.notebooks.__main__ import main


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    (tmp_path / "Sources").mkdir()
    return tmp_path


def _source(
    vault: Path,
    slug: str,
    *,
    notebook: str | None = None,
    distilled_date: str | None = None,
    **flags: bool,
) -> None:
    f = {"reading": False, "distill": False, "dismiss": False, "blocked": False, **flags}
    lines = [
        "type: source",
        f"title: {slug} title",
        "source_type: web_page",
        f"url: https://example.com/{slug}",
        *(f"{k}: {str(v).lower()}" for k, v in f.items()),
    ]
    if distilled_date:
        lines.append(f"distilled_date: {distilled_date}")
    if notebook:
        lines.append(f"notebooklm_id: {notebook}")
    text = "---\n" + "\n".join(lines) + "\n---\n"
    (vault / "Sources" / f"{slug}.md").write_text(text, encoding="utf-8")


def _listing(tmp_path: Path, *notebooks: dict[str, object]) -> Path:
    path = tmp_path / "notebooks.json"
    payload = {"notebooks": list(notebooks), "count": len(notebooks)}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _nb(notebook: str, *, is_owner: bool = True) -> dict[str, object]:
    return {"id": notebook, "title": f"{notebook} title", "is_owner": is_owner}


def _run(
    vault: Path, capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, dict[str, object]]:
    code = main(["--vault", str(vault), *args])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "content",
    ["", "{not json", "[]", '{"error": true, "code": "AUTH"}', '{"notebooks": [{"title": "x"}]}'],
    ids=["empty", "not json", "not an object", "an error object", "a notebook with no id"],
)
def test_a_file_that_is_not_a_listing_is_refused_rather_than_read_as_no_notebooks(
    content: str, vault: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A failed `notebooklm list … > file` leaves exactly these, and read as an
    # empty account each would report every stored id as a notebook that is gone.
    _source(vault, "sound", notebook="nb-sound", reading=True)
    path = tmp_path / "notebooks.json"
    path.write_text(content, encoding="utf-8")

    code = main(["--vault", str(vault), "resolve", "--notebooks", str(path), "--id", "nb-sound"])

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "not a notebook listing" in captured.err


def test_a_listing_file_that_is_not_there_is_refused(
    vault: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["--vault", str(vault), "resolve", "--notebooks", str(tmp_path / "nope.json"), "--id", "x"]
    )

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "nope.json" in captured.err


def test_resolve_answers_each_id_against_the_listing_and_the_vaults_other_ids(
    vault: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _source(vault, "ripe", notebook="nb-ripe", reading=True, distill=True)
    _source(vault, "ripe-gone", notebook="nb-ripe-gone", distill=True)
    _source(vault, "other", notebook="nb-other")
    _source(vault, "discarded", reading=True)
    listing = _listing(tmp_path, _nb("nb-ripe"), _nb("nb-other"), _nb("nb-stray"))

    code, report = _run(
        vault,
        capsys,
        "resolve",
        "--notebooks",
        str(listing),
        "--id",
        "nb-ripe",
        "--id",
        "nb-ripe-gone",
    )

    assert code == 0
    assert report == {
        "ids": [
            {"notebooklm_id": "nb-ripe", "listed": True},
            {"notebooklm_id": "nb-ripe-gone", "listed": False},
        ],
        "counts": {"stored_ids": 3, "resolved_ids": 2},
        "anomalies": [],
    }


def test_resolve_exits_1_with_its_report_where_sources_could_not_be_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    listing = _listing(tmp_path, _nb("nb-a"))

    code, report = _run(tmp_path, capsys, "resolve", "--notebooks", str(listing), "--id", "nb-a")

    assert code == 1
    assert report["ids"] == [{"notebooklm_id": "nb-a", "listed": True}]
    counts = report["counts"]
    assert isinstance(counts, dict)
    assert counts["stored_ids"] == 0
    anomalies = report["anomalies"]
    assert isinstance(anomalies, list)
    assert [a["path"] for a in anomalies] == ["Sources"]


def _unmodelled_title(vault: Path, slug: str, *, notebook: str, reading: bool) -> None:
    text = (
        "---\ntype: source\ntitle:\n  nested: x\nsource_type: web_page\n"
        f"url: https://example.com/{slug}\nreading: {str(reading).lower()}\n"
        f"distill: false\ndismiss: false\nblocked: false\nnotebooklm_id: {notebook}\n---\n"
    )
    (vault / "Sources" / f"{slug}.md").write_text(text, encoding="utf-8")


def test_resolve_reports_no_field_it_does_not_read(
    vault: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _unmodelled_title(vault, "opened", notebook="nb-opened", reading=True)
    listing = _listing(tmp_path, _nb("nb-opened"))

    code, report = _run(vault, capsys, "resolve", "--notebooks", str(listing), "--id", "nb-opened")

    assert code == 0
    assert report["anomalies"] == []
    assert report["counts"] == {"stored_ids": 1, "resolved_ids": 1}
