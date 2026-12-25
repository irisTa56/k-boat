"""The one GET that says what a captured URL serves, and brings back what it needs of it.

The request is a browser's, body and all: bot-protected hosts answer HEAD, a `Range`
header or a plain client with a challenge, which would be read as the page.

The bytes decide whether the answer is a PDF, whatever the URL and the headers say. Where
they are not one, the URL says whether a file was asked for (`_is_pdf_endpoint`), and
anything else is a web page. That last is provisional: a host that serves a PDF from an
unmarked URL, and answers this GET with a wall, shows neither sign, and only NotebookLM's
own type for the source it read settles it.
"""

import re
import ssl
import time
from dataclasses import dataclass, field
from enum import StrEnum, auto
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx
import truststore

from kboat.ingest.pdf import MAGIC, MIN_BYTES
from kboat.nblm import refuse_internal

# A title sits in a page's head; this much also covers a first heading below long
# navigation, and bounds what a response that never ends can cost.
_MAX_BYTES = 5_000_000
# NotebookLM takes no larger file.
_MAX_PDF_BYTES = 200_000_000
# How long the client waits for a connection, or for each read.
_READ_SECONDS = 30
# How long a whole response may take, since one that trickles never meets the limit above.
_MAX_SECONDS = 120
# How far into a page its own declaration of a charset is looked for.
_CHARSET_BYTES = 4096

_BROWSER = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

_CHALLENGE_STATUS = frozenset({403, 429, 503})
_CHALLENGE = re.compile(
    r"just a moment|verify (?:that )?you are (?:a )?human|enable javascript and cookies to continue",
    re.IGNORECASE,
)
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([\w-]+)""", re.IGNORECASE)


class PageKind(StrEnum):
    """What a captured URL serves."""

    WEB_PAGE = auto()
    PDF = auto()
    # A bot challenge where the file was asked for.
    BLOCKED_PDF = auto()
    # No answer came back, so there is nothing to type it by.
    UNDECIDED = auto()


@dataclass(frozen=True)
class Page:
    """What the GET found: the kind, the titles the page gives itself, and what went wrong."""

    kind: PageKind
    titles: tuple[str, ...]
    error: str | None
    # The file a PDF's URL served; None for one too large to take.
    pdf: bytes | None = field(default=None, repr=False)


def _refuse_internal_hop(request: httpx.Request) -> None:
    refuse_internal(str(request.url))


def build_client(*, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    """The client `fetch_page` asks through.

    Every request it makes, a redirect's included, is checked by `refuse_internal`
    first: this GET leaves this machine, so a page could otherwise point it at an
    address only this network reaches. A name that resolves to one still passes, since
    that check resolves none.

    TLS is verified by the OS trust store, which completes the chain of a site that
    sends only its leaf certificate, as a browser does.
    """
    return httpx.Client(
        timeout=_READ_SECONDS,
        follow_redirects=True,
        headers={"User-Agent": _BROWSER, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
        event_hooks={"request": [_refuse_internal_hop]},
        verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        transport=transport,
    )


def fetch_page(client: httpx.Client, url: str) -> Page:
    """GET `url` and type what came back.

    Raises `RefusedUrlError` for a URL, or a redirect, that names no public page.
    """
    until = time.monotonic() + _MAX_SECONDS
    body = bytearray()
    try:
        with client.stream("GET", url) as response:
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) >= (_MAX_PDF_BYTES if body.startswith(MAGIC) else _MAX_BYTES):
                    break
                if time.monotonic() > until:
                    error = f"the response took longer than {_MAX_SECONDS} s"
                    return Page(PageKind.UNDECIDED, (), error)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return Page(PageKind.UNDECIDED, (), f"{type(exc).__name__}: {exc}")
    if body.startswith(MAGIC):
        if len(body) >= _MAX_PDF_BYTES:
            return Page(PageKind.PDF, (), "the PDF is too large for NotebookLM")
        if len(body) < MIN_BYTES:
            return Page(PageKind.UNDECIDED, (), f"a PDF of {len(body)} bytes is no whole file")
        return Page(PageKind.PDF, (), None, bytes(body))
    html = _decode(response, body)
    if any(_is_pdf_endpoint(u, response, html) for u in (url, str(response.url))):
        return Page(PageKind.BLOCKED_PDF, (), f"HTTP {response.status_code} with no PDF")
    if response.is_error:
        return Page(PageKind.WEB_PAGE, (), f"HTTP {response.status_code}")
    parser = _Titles()
    parser.feed(html)
    return Page(PageKind.WEB_PAGE, parser.titles(), None)


def _is_pdf_endpoint(url: str, response: httpx.Response, html: str) -> bool:
    """Whether `url` asks for a file, given that what came back is not one.

    A path ending in `.pdf` is enough. A `/pdf/` segment, as in `/doi/pdf/<doi>`, is so
    only where the answer is a bot challenge, since documentation sites use it as well.
    """
    segments = urlsplit(url).path.split("/")
    if segments[-1].lower().endswith(".pdf"):
        return True
    challenged = response.status_code in _CHALLENGE_STATUS and (
        response.headers.get("cf-mitigated") == "challenge" or _CHALLENGE.search(html) is not None
    )
    return challenged and "pdf" in segments


def _decode(response: httpx.Response, body: bytearray) -> str:
    declared = _META_CHARSET.search(body[:_CHARSET_BYTES])
    charset = response.charset_encoding or (declared.group(1).decode() if declared else "utf-8")
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


class _Titles(HTMLParser):
    """Collects the titles a page gives itself: its card titles, `<title>` and `<h1>`s."""

    def __init__(self) -> None:
        super().__init__()
        self._meta: dict[str, str] = {}
        self._texts: dict[str, list[str]] = {"title": [], "h1": []}
        self._open: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "meta":
            given = dict(attrs)
            name = given.get("property") or given.get("name") or ""
            self._meta.setdefault(name.lower(), given.get("content") or "")
        elif tag in self._texts:
            self._open = tag
            self._texts[tag].append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == self._open:
            self._open = None

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._texts[self._open][-1] += data

    def titles(self) -> tuple[str, ...]:
        found = [
            self._meta.get("og:title", ""),
            self._meta.get("twitter:title", ""),
            # A later `<title>` is an inline SVG's, naming a drawing.
            *self._texts["title"][:1],
            *self._texts["h1"],
        ]
        return tuple(dict.fromkeys(t for raw in found if (t := " ".join(raw.split()))))
