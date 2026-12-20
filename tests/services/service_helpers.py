"""Shared offline HTTP and error-classification helpers for DownStream adapter tests."""

from __future__ import annotations

import io
import json
import re
import socket
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests
import rnet
from requests import PreparedRequest
from requests.adapters import BaseAdapter, HTTPAdapter
from requests.structures import CaseInsensitiveDict

# DownStream's sign-in matcher (LOGIN in downstream/sync.py): an error with one of these words asks for a new sign-in.
SCHEDULER_SIGN_IN_WORDS = re.compile(
    r"\b40[13]\b|unauthori[sz]ed|forbidden|not logged|\blog ?in(?![a-z])|\bsign ?in(?![a-z])|cookie|expired|session|"
    r"invalid token|access token|credential|authenticat",
    re.IGNORECASE,
)


@contextmanager
def offline_provider() -> Iterator[None]:
    """Allow local servers, but fail even if a provider catches a transport error."""
    attempted: list[str] = []

    def check(host: str | bytes | None, operation: str) -> None:
        if isinstance(host, bytes):
            host = host.decode("ascii")
        if host in (None, "", "localhost"):
            return
        try:
            if ip_address(host).is_loopback:
                return
        except ValueError:
            pass
        # Keep URLs, approval codes and credentials out of the failure.
        attempted.append(operation)
        raise AssertionError(f"Unexpected provider network call via {operation}")

    def lookup(resolve: Callable[..., Any], name: str) -> Callable[..., Any]:
        def guarded(host, *args, **kwargs):
            check(host, name)
            return resolve(host, *args, **kwargs)

        return guarded

    def direct(send: Callable[..., Any], name: str) -> Callable[..., Any]:
        def guarded(sock, *args):
            address = args[-1]
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                check(address[0], name)
            return send(sock, *args)

        return guarded

    # rnet makes its own connections outside Python's socket module.
    request = rnet.BlockingClient.request
    websocket = rnet.BlockingClient.websocket

    def guarded_request(client, method, url, **kwargs):
        check(urlsplit(url).hostname, "request")
        return request(client, method, url, **kwargs)

    def guarded_websocket(client, url, **kwargs):
        check(urlsplit(url).hostname, "websocket")
        return websocket(client, url, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
            patch.setattr(socket, name, lookup(getattr(socket, name), name))
        for name in ("connect", "connect_ex", "sendto"):
            patch.setattr(socket.socket, name, direct(getattr(socket.socket, name), name))
        patch.setattr(rnet.BlockingClient, "request", guarded_request)
        patch.setattr(rnet.BlockingClient, "websocket", guarded_websocket)
        yield
    if attempted:
        pytest.fail(f"Unexpected provider network call via {attempted[0]}. Stub the transport.", pytrace=False)


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """Captured request details recorded by ``StubHTTPAdapter.send``."""

    method: str
    url: str
    headers: dict[str, str]
    body: bytes | str | None
    timeout: object
    stream: bool


def make_response(
    payload: object = b"",
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
    url: str = "",
    request: PreparedRequest | None = None,
) -> requests.Response:
    """Build a real ``requests.Response`` backed by an in-memory ``BytesIO`` stream."""
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    response.request = request
    response_headers: CaseInsensitiveDict[str] = CaseInsensitiveDict(headers or {})
    if not isinstance(payload, bytes):
        response_headers.setdefault("Content-Type", "application/json")
    response.headers = response_headers
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    if isinstance(payload, bytes):
        raw_bytes = payload
    else:
        raw_bytes = json.dumps(payload).encode(response.encoding or "utf-8")
    response.raw = io.BytesIO(raw_bytes)
    return response


class StubHTTPAdapter(BaseAdapter):
    """In-memory ``requests`` transport adapter for offline tests using real ``requests.Session``."""

    def __init__(self, responses: Mapping[tuple[str, str], object] | None = None) -> None:
        super().__init__()
        self._queues: dict[tuple[str, str], deque[object]] = {}
        self.calls: list[RecordedRequest] = []
        if responses:
            for (method, url), outcome in responses.items():
                self.add(method, url, outcome)

    def add(self, method: str, url: str, *outcomes: object) -> None:
        self._queues.setdefault((method.upper(), url), deque()).extend(outcomes)

    def send(
        self,
        request: PreparedRequest,
        stream: bool = False,
        timeout: object = None,
        verify: object = True,
        cert: object = None,
        proxies: Mapping[str, str] | None = None,
    ) -> requests.Response:
        del verify, cert, proxies
        method = (request.method or "").upper()
        url = request.url or ""
        self.calls.append(
            RecordedRequest(
                method=method,
                url=url,
                headers=dict(request.headers),
                body=request.body,
                timeout=timeout,
                stream=stream,
            )
        )
        queue = self._queues.get((method, url))
        if not queue:
            raise AssertionError(f"Unexpected {method} {url}")
        outcome = queue.popleft()
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, requests.Response):
            outcome.request = request
            if not outcome.url:
                outcome.url = url
            return outcome
        return make_response(outcome, url=url, request=request)

    def close(self) -> None:
        pass

    def session(self) -> requests.Session:
        """Return a real ``requests.Session`` mounted exclusively on this adapter."""
        session = requests.Session()
        session.trust_env = False
        session.mount("https://", self)
        session.mount("http://", self)
        return session

    def patch_http_adapter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Route freshly constructed ``HTTPAdapter`` sends (for example child sessions) through this adapter."""
        monkeypatch.setattr(
            HTTPAdapter,
            "send",
            lambda _adapter, request, **kwargs: self.send(request, **kwargs),
        )


def episode_access(service, title):
    """Read the evidence the automatic selector can actually see."""
    from downstream.downloader.core.wire import serialize_title
    from downstream.web import sources

    return sources.checked_episode_access([], [{"title": serialize_title(title, service)}])
