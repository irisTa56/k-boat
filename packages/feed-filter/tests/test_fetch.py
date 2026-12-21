"""Behavior tests for the httpx fetch boundary.

Network-free: every client is built over an ``httpx.MockTransport`` so the
success / redirect / status-error / transport-error paths are exercised without
touching the network.
"""

from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from feed_filter.fetch import FetchError, build_client, fetch


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> Iterator[httpx.Client]:
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        yield client


def test_success_returns_body_and_metadata() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="hello", headers={"content-type": "text/html"})

    for client in _client(handler):
        result = fetch("https://example.com/", client=client)

    assert result.text == "hello"
    assert result.content == b"hello"
    assert result.status == 200
    assert "text/html" in result.content_type
    assert result.final_url == "https://example.com/"


def test_redirect_reports_final_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://example.com/new"})
        return httpx.Response(200, text="moved")

    for client in _client(handler):
        result = fetch("https://example.com/old", client=client)

    assert result.final_url == "https://example.com/new"
    assert result.status == 200


def test_404_raises_with_status() -> None:
    waits: list[float] = []

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="nope")

    for client in _client(handler):
        with pytest.raises(FetchError) as excinfo:
            fetch("https://example.com/missing", client=client, sleep=waits.append)

    assert excinfo.value.status == 404
    # A non-retryable status must raise on the first attempt without sleeping.
    assert waits == []


def test_429_then_success_retries() -> None:
    waits: list[float] = []
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, text="slow down")
        return httpx.Response(200, text="ok")

    for client in _client(handler):
        result = fetch("https://example.com/", client=client, sleep=waits.append)

    assert result.text == "ok"
    assert calls["n"] == 2
    # Honored the integer Retry-After header for the single back-off.
    assert waits == [2.0]


def test_429_exhausts_retries_then_raises() -> None:
    waits: list[float] = []
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, text="slow down")  # no Retry-After header

    for client in _client(handler):
        with pytest.raises(FetchError) as excinfo:
            fetch("https://example.com/", client=client, max_retries=3, sleep=waits.append)

    assert excinfo.value.status == 429
    # 1 initial + 3 retries = 4 GETs, with a back-off before each of the 3 retries.
    assert calls["n"] == 4
    # No Retry-After → exponential back-off by attempt index (1, 2, 4).
    assert waits == [1.0, 2.0, 4.0]


def test_negative_max_retries_still_makes_one_attempt() -> None:
    # max_retries < 0 means "no retries", not "no attempt": the loop is clamped to
    # one attempt, so a throttled status raises after a single GET with no back-off
    # (and never falls through to the unreachable terminal assertion).
    waits: list[float] = []
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, headers={"retry-after": "1"}, text="slow")

    for client in _client(handler):
        with pytest.raises(FetchError) as excinfo:
            fetch("https://example.com/", client=client, max_retries=-1, sleep=waits.append)

    assert excinfo.value.status == 429
    assert calls["n"] == 1  # exactly one attempt, no retries
    assert waits == []  # no back-off


def test_503_is_retried() -> None:
    waits: list[float] = []
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, headers={"retry-after": "1"}, text="unavailable")
        return httpx.Response(200, text="back")

    for client in _client(handler):
        result = fetch("https://example.com/", client=client, sleep=waits.append)

    assert result.text == "back"
    assert calls["n"] == 2
    assert waits == [1.0]


def test_retry_after_is_clamped_to_max() -> None:
    waits: list[float] = []
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            # A hostile/mis-set header must not stall the run beyond the cap.
            return httpx.Response(429, headers={"retry-after": "86400"}, text="slow")
        return httpx.Response(200, text="ok")

    for client in _client(handler):
        result = fetch("https://example.com/", client=client, sleep=waits.append)

    assert result.text == "ok"
    assert waits == [30.0]  # MAX_RETRY_WAIT


def test_max_retries_zero_disables_retry() -> None:
    waits: list[float] = []

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "1"}, text="slow")

    for client in _client(handler):
        with pytest.raises(FetchError) as excinfo:
            fetch("https://example.com/", client=client, max_retries=0, sleep=waits.append)

    assert excinfo.value.status == 429
    assert waits == []


def test_timeout_raises_without_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    for client in _client(handler):
        with pytest.raises(FetchError) as excinfo:
            fetch("https://example.com/", client=client)

    assert excinfo.value.status is None


def test_build_client_survives_a_refused_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    # A connection the network refuses once is tried again inside the same fetch,
    # rather than failing the site for this run. The socket layer is the network
    # boundary, so the refusal is injected there, against a real local server.
    import http.server
    import socket
    import threading

    class _Ok(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("content-type", "text/plain")
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    real_connect = socket.create_connection
    refusals = iter([ConnectionRefusedError("refused once")])

    def _refuse_once(*args: Any, **kwargs: Any) -> socket.socket:
        for exc in refusals:
            raise exc
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", _refuse_once)
    client = build_client()
    try:
        result = fetch(f"http://127.0.0.1:{server.server_port}/", client=client)
    finally:
        client.close()
        server.shutdown()
        server.server_close()

    assert result.text == "ok"


def test_build_client_sets_user_agent() -> None:
    client = build_client()
    try:
        assert "feed-filter" in client.headers["user-agent"]
    finally:
        client.close()


def test_build_client_verifies_via_os_trust_store(monkeypatch: pytest.MonkeyPatch) -> None:
    # TLS verification is delegated to the OS trust store (truststore) rather
    # than the default certifi bundle, so an incomplete server chain still
    # verifies. Guards against a regression that drops back to certifi (or, far
    # worse, disables verification): the ``verify`` context handed to the client
    # must be a truststore one. Spy on the constructor kwargs rather than httpx
    # internals so the assertion survives httpx version changes.
    import truststore

    from feed_filter import fetch

    # The explicit transport carries the requests themselves, so its context is
    # checked as well as the client's (which reaches environment proxies).
    captured: dict[str, Any] = {}
    transport_captured: dict[str, Any] = {}
    real_client = httpx.Client
    real_transport = httpx.HTTPTransport

    def _spy(**kwargs: Any) -> httpx.Client:
        captured.update(kwargs)
        return real_client(**kwargs)

    def _spy_transport(**kwargs: Any) -> httpx.HTTPTransport:
        transport_captured.update(kwargs)
        return real_transport(**kwargs)

    monkeypatch.setattr(fetch.httpx, "Client", _spy)
    monkeypatch.setattr(fetch.httpx, "HTTPTransport", _spy_transport)
    client = build_client()
    try:
        assert isinstance(captured["verify"], truststore.SSLContext)
        assert isinstance(transport_captured["verify"], truststore.SSLContext)
    finally:
        client.close()
