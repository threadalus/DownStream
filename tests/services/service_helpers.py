"""Shared offline HTTP and error-classification helpers for DownStream adapter tests."""

from __future__ import annotations

import io
import json
import re
import socket
import ssl
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from ipaddress import ip_address
from urllib.parse import urljoin, urlsplit
from weakref import WeakKeyDictionary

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


def _local_host(host: str | bytes | None, *, numeric: bool = False) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if host and host.lower() in ("localhost", "localhost."):
        return True
    try:
        address = ip_address(host)
        return numeric or address.is_loopback
    except ValueError:
        return False


def _local_url(url: str | None) -> bool:
    # Backslashes delimit the authority differently in Python and the native client.
    if not isinstance(url, str) or "\\" in url:
        return False
    try:
        return _local_host(urlsplit(url).hostname)
    except ValueError:
        return False


@contextmanager
def offline_provider() -> Iterator[Callable[[], None]]:
    """Allow local servers, but fail even if a provider catches a transport error."""
    attempted: list[str] = []

    def reject(operation: str) -> None:
        # Keep URLs, approval codes and credentials out of the failure.
        attempted.append(operation)
        raise AssertionError(f"Unexpected provider network call via {operation}")

    def check_attempts():
        if attempted:
            operation = attempted[0]
            attempted.clear()
            pytest.fail(f"Unexpected provider network call via {operation}. Stub the transport.", pytrace=False)

    def lookup(resolve, name):
        def guarded(host, *args, **kwargs):
            address = host[0] if name == "getnameinfo" else host
            numeric = name != "gethostbyaddr" and (name != "getnameinfo" or args[0] & socket.NI_NUMERICHOST)
            if address not in (None, "", b"") and not _local_host(address, numeric=numeric):
                reject(name)
            if name != "getnameinfo" and host and host.lower() in ("localhost.", b"localhost."):
                host = "localhost"
            return resolve(host, *args, **kwargs)

        return guarded

    def direct(send, name):
        def guarded(sock, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                if name in ("connect", "connect_ex", "sendto"):
                    address = args[-1]
                elif name == "sendmsg" and len(args) == 4 and args[3] is not None:
                    address = args[3]
                else:
                    address = sock.getpeername()
                if not _local_host(address[0]):
                    reject(name)
                if args and address is args[-1] and address[0].lower() in ("localhost.", b"localhost."):
                    args = (*args[:-1], ("localhost", *address[1:]))
            return send(sock, *args, **kwargs)

        return guarded

    connect = HTTPAdapter.get_connection_with_tls_context

    def check_route(adapter, request, verify, proxies=None, cert=None):
        # A local proxy would otherwise hide the real destination from the socket guard.
        proxy = requests.utils.select_proxy(request.url, proxies)
        if proxy and not (_local_url(request.url) and _local_url(proxy)):
            reject("proxy")
        return connect(adapter, request, verify, proxies=proxies, cert=cert)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(HTTPAdapter, "get_connection_with_tls_context", check_route)
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            patch.setattr(socket, name, lookup(getattr(socket, name), name))
        for name in ("connect", "connect_ex", "sendto", "send", "sendall", "sendmsg"):
            if hasattr(socket.socket, name):
                patch.setattr(socket.socket, name, direct(getattr(socket.socket, name), name))
        for name in ("send", "sendall", "write"):
            patch.setattr(ssl.SSLSocket, name, direct(getattr(ssl.SSLSocket, name), name))
        _guard_native(patch, reject)
        yield check_attempts
    check_attempts()


def _guard_native(patch: pytest.MonkeyPatch, reject: Callable[[str], None]) -> None:
    """rnet connects outside Python sockets. Keep redirects and proxy selection visible."""
    proxies = set()
    clients = WeakKeyDictionary()

    def track_proxy(make):
        def create(url, **kwargs):
            proxy = make(url, **kwargs)
            if _local_url(url):
                proxies.add(proxy)
            return proxy

        return staticmethod(create)

    def check_proxy(proxy):
        if proxy not in proxies and not _local_url(proxy):
            reject("proxy")

    def client_type(base):
        class LocalClient(base):
            def __new__(cls, **options):
                configured = options.get("proxies") or ()
                for proxy in configured:
                    check_proxy(proxy)
                if not configured:
                    options["no_proxy"] = True
                follow = options.get("allow_redirects", False)
                options["allow_redirects"] = False
                client = super().__new__(cls, **options)
                clients[client] = follow
                return client

            def update(self, **options):
                for proxy in options.get("proxies") or ():
                    check_proxy(proxy)
                return super().update(**options)

        return LocalClient

    def guard(send, name, asynchronous):
        def guarded(client, *args, **kwargs):
            url = kwargs.pop("url", args[-1] if args else None)
            if not _local_url(url):
                reject(name)
            if client not in clients:
                reject("proxy")  # A pre-existing native client's route is opaque.
            if kwargs.get("proxy") is not None:
                check_proxy(kwargs["proxy"])
            if name == "websocket":
                return send(client, url, **kwargs)

            method = args[:1] if name == "request" else ()
            allow = kwargs.get("allow_redirects")
            follow = clients[client] if allow is None else allow
            kwargs["allow_redirects"] = False
            if not follow:
                return send(client, *method, url=url, **kwargs)

            # rnet 2.4 uses the request's limit only with an explicit opt-in.
            # Its default policy counts the first request among the ten hops.
            limit = kwargs.get("max_redirects") if allow else None
            remaining = 10 if limit is None else limit
            send_hop = partial(send, client, *method)
            is_head = name == "head" or (method[0] if method else kwargs.get("method")) == rnet.Method.HEAD

            def redirect(response, current):
                nonlocal remaining, send_hop
                if response.status not in (301, 302, 303, 307, 308):
                    return None
                location = response.headers.get("location")
                if not location:
                    return None
                destination = urljoin(current, location.decode("latin1"))
                if not _local_url(destination):
                    reject("redirect")
                remaining -= 1
                if remaining <= 0:
                    raise rnet.exceptions.RedirectError("Too many loopback redirects")

                kwargs.pop("query", None)
                if response.status in (301, 302, 303):
                    if not is_head:
                        send_hop = client.get
                        kwargs.pop("method", None)
                    for key in ("body", "form", "json", "multipart"):
                        kwargs.pop(key, None)
                    if headers := kwargs.get("headers"):
                        kwargs["headers"] = {
                            key: value
                            for key, value in headers.items()
                            if key.lower()
                            not in ("content-type", "content-length", "content-encoding", "transfer-encoding")
                        }
                return destination

            async def async_send(current):
                while True:
                    response = await send_hop(url=current, **kwargs)
                    current = redirect(response, current)
                    if not current:
                        return response

            if asynchronous:
                return async_send(url)
            while True:
                response = send_hop(url=url, **kwargs)
                url = redirect(response, url)
                if not url:
                    return response

        return guarded

    def module_method(name):
        def invoke(*args, **kwargs):
            return getattr(rnet.Client(), name)(*args, **kwargs)

        return invoke

    for name in ("all", "http", "https"):
        patch.setattr(rnet.Proxy, name, track_proxy(getattr(rnet.Proxy, name)))
    methods = ("request", "websocket", "get", "post", "put", "delete", "patch", "head", "options", "trace")
    for native in (rnet.blocking.BlockingClient, rnet.rnet.Client):
        base = getattr(rnet, native.__name__)
        for name in methods:
            # Also cover classes imported by name before this guard started.
            patch.setattr(native, name, guard(getattr(native, name), name, native is rnet.rnet.Client))
            if base is not native and name in vars(base):
                patch.setattr(base, name, guard(getattr(base, name), name, native is rnet.rnet.Client))
        patch.setattr(rnet, native.__name__, client_type(base))
    for name in methods:
        patch.setattr(rnet, name, module_method(name))
        patch.setattr(rnet.rnet, name, module_method(name))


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
