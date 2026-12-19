"""Behavior tests for the one GET that types a capture (`kboat.ingest.page`).

The site is what lies outside the system, so each test answers the request with a
response it makes up.
"""

from collections.abc import Callable

import httpx
import pytest

from kboat.ingest.page import Page, PageKind, build_client, fetch_page
from kboat.nblm import RefusedUrlError

URL = "https://example.com/post"
HTML = {"content-type": "text/html; charset=utf-8"}


def _fetch(answer: Callable[[httpx.Request], httpx.Response], url: str = URL) -> Page:
    with build_client(transport=httpx.MockTransport(answer)) as client:
        return fetch_page(client, url)


def _html(body: str, status: int = 200, **headers: str) -> Callable[[object], httpx.Response]:
    return lambda _request: httpx.Response(status, headers={**HTML, **headers}, text=body)


def test_a_page_offers_each_title_it_gives_itself() -> None:
    page = _fetch(
        _html(
            "<head><title>A &amp; B | Site</title>"
            '<meta property="og:title" content="A &amp; B">'
            '<meta name="twitter:title" content="A and B"></head>'
            "<body><h1>The <em>A</em>\n &amp; B</h1><h1>Other</h1></body>"
        )
    )

    assert page.kind is PageKind.WEB_PAGE
    assert page.titles == ("A & B", "A and B", "A & B | Site", "The A & B", "Other")
    assert page.error is None


def test_a_title_the_page_repeats_is_offered_once() -> None:
    page = _fetch(_html("<title>Same</title><h1>Same</h1><h1> </h1>"))

    assert page.titles == ("Same",)


@pytest.mark.parametrize(
    ("header", "head"),
    [("text/html; charset=euc-jp", ""), ("text/html", '<meta charset="euc-jp">')],
)
def test_a_page_is_read_in_the_charset_it_declares(header: str, head: str) -> None:
    body = f"{head}<title>日本語の題</title>".encode("euc-jp")

    page = _fetch(lambda _r: httpx.Response(200, headers={"content-type": header}, content=body))

    assert page.titles == ("日本語の題",)


def test_a_charset_nobody_knows_is_read_as_utf8() -> None:
    page = _fetch(
        _html('<meta charset="no-such"><title>題</title>', **{"content-type": "text/html"})
    )

    assert page.titles == ("題",)


def test_a_page_that_errors_is_still_a_page_but_names_no_title() -> None:
    # NotebookLM's fetcher may get what this machine is refused.
    page = _fetch(_html("<title>Just a moment...</title>", status=403))

    assert page == Page(PageKind.WEB_PAGE, (), "HTTP 403")


PDF = b"%PDF-1.7\n" + b"x" * 6_000_000


def test_pdf_bytes_make_a_pdf_whatever_the_url_and_headers_say() -> None:
    page = _fetch(lambda _r: httpx.Response(200, headers=HTML, content=PDF))

    # Whole, though a page past this size is cut.
    assert (page.kind, page.pdf, page.error) == (PageKind.PDF, PDF, None)


def test_a_file_notebooklm_would_not_take_is_not_downloaded_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kboat.ingest.page._MAX_PDF_BYTES", 1_000)

    page = _fetch(lambda _r: httpx.Response(200, content=PDF))

    assert (page.kind, page.pdf) == (PageKind.PDF, None)
    assert page.error is not None and "too large" in page.error


def test_a_download_too_small_to_be_a_file_is_tried_again() -> None:
    page = _fetch(lambda _r: httpx.Response(200, content=b"%PDF-1.7"))

    assert (page.kind, page.pdf) == (PageKind.UNDECIDED, None)


def test_a_response_that_trickles_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kboat.ingest.page._MAX_SECONDS", -1)

    page = _fetch(lambda _r: httpx.Response(200, content=PDF))

    assert page.kind is PageKind.UNDECIDED
    assert page.error is not None and "took longer" in page.error


def test_a_pdf_link_answered_with_a_page_is_a_blocked_pdf() -> None:
    page = _fetch(_html("<title>Sign in</title>"), "https://example.com/paper.PDF?download=1")

    assert page.kind is PageKind.BLOCKED_PDF


def test_a_link_redirected_to_a_pdf_url_answered_with_a_page_is_a_blocked_pdf() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/post":
            return httpx.Response(302, headers={"location": "https://cdn.example.com/a.pdf"})
        return httpx.Response(200, headers=HTML, text="<title>Sign in</title>")

    assert _fetch(answer).kind is PageKind.BLOCKED_PDF


@pytest.mark.parametrize(
    "challenge",
    [
        _html("<title>Just a moment...</title>", status=403),
        _html("", status=503, **{"cf-mitigated": "challenge"}),
        _html("<p>Verify you are human</p>", status=429),
    ],
)
def test_a_pdf_delivery_path_answered_with_a_challenge_is_a_blocked_pdf(
    challenge: Callable[[object], httpx.Response],
) -> None:
    assert _fetch(challenge, "https://dl.example.org/doi/pdf/10.1").kind is PageKind.BLOCKED_PDF


@pytest.mark.parametrize(
    "answer",
    [
        _html("<title>Just a moment...</title>"),
        _html("<title>Forbidden</title>", status=403),
    ],
)
def test_a_pdf_segment_alone_does_not_make_a_page_a_blocked_pdf(
    answer: Callable[[object], httpx.Response],
) -> None:
    assert _fetch(answer, "https://example.com/guide/pdf/overview").kind is PageKind.WEB_PAGE


def test_a_request_that_fails_outright_leaves_the_type_undecided() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    page = _fetch(refuse)

    assert page == Page(PageKind.UNDECIDED, (), "ConnectTimeout: timed out")


def test_a_body_that_never_ends_is_read_only_so_far() -> None:
    sent = 0

    def endless():
        nonlocal sent
        yield b"<title>Long</title>"
        while True:
            sent += 1
            assert sent < 1000, "the whole body was asked for"
            yield b"x" * 100_000

    page = _fetch(lambda _r: httpx.Response(200, headers=HTML, content=endless()))

    assert page.titles == ("Long",)


@pytest.mark.parametrize("url", ["http://127.0.0.1/admin", "file:///etc/passwd"])
def test_no_request_is_made_to_an_internal_address(url: str) -> None:
    with pytest.raises(RefusedUrlError):
        _fetch(lambda _r: pytest.fail("the request was sent"), url)


def test_a_redirect_into_this_network_is_not_followed() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "example.com", "the redirect was followed"
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    with pytest.raises(RefusedUrlError):
        _fetch(answer)


def test_the_site_is_asked_as_a_browser_would_ask() -> None:
    agents: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        agents.append(request.headers["user-agent"])
        return httpx.Response(200, headers=HTML, text="")

    _fetch(answer)

    assert "Chrome/" in agents[0]
