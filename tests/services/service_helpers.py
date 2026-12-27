"""Shared offline HTTP and error-classification helpers for DownStream adapter tests."""

from __future__ import annotations

import base64
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import urllib.request
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import pytest
import requests
import rnet
from requests import PreparedRequest
from requests.adapters import BaseAdapter, HTTPAdapter
from requests.structures import CaseInsensitiveDict
from requests.utils import select_proxy

# DownStream's sign-in matcher (LOGIN in downstream/sync.py): an error with one of these words asks for a new sign-in.
SCHEDULER_SIGN_IN_WORDS = re.compile(
    r"\b40[13]\b|unauthori[sz]ed|forbidden|not logged|\blog ?in(?![a-z])|\bsign ?in(?![a-z])|cookie|expired|session|"
    r"invalid token|access token|credential|authenticat",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """Captured request details recorded by ``StubHTTPAdapter.send``."""

    method: str
    url: str
    headers: dict[str, str]
    body: bytes | str | None
    timeout: object
    stream: bool


def make_jwt(claims: dict[str, object]) -> str:
    def _b64(data: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{_b64({'alg': 'HS256', 'typ': 'JWT'})}.{_b64(claims)}.sig"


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


_LOCAL_REQUEST_SCHEMES = frozenset({"http", "https", "ws", "wss"})
_LOCAL_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks4a", "socks5", "socks5h"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BODY_KWARGS = ("body", "json", "form", "multipart", "content")
_BODY_HEADERS = frozenset({"content-length", "content-type", "transfer-encoding"})
_RNET_METHODS: dict[str, Any] = {
    "get": rnet.Method.GET,
    "post": rnet.Method.POST,
    "put": rnet.Method.PUT,
    "delete": rnet.Method.DELETE,
    "head": rnet.Method.HEAD,
    "options": rnet.Method.OPTIONS,
    "patch": rnet.Method.PATCH,
    "trace": rnet.Method.TRACE,
}
_RNET_DEFAULT_MAX_REDIRECTS = 10


def _decode_host(host: object) -> str:
    if isinstance(host, (bytes, bytearray)):
        return host.decode("utf-8", errors="replace")
    return str(host)


def _safe_host(host: object) -> str:
    if host is None:
        return "<unknown host>"
    text = _decode_host(host).strip()
    if not text or any(ch in ("/", "\\", "?", "#", "@") or ch.isspace() or ord(ch) < 0x20 for ch in text):
        return "<invalid host>"
    return text


def _is_loopback_host(host: object) -> bool:
    if host is None:
        return False
    text = _decode_host(host).strip()
    if not text:
        return False
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    lowered = text.lower()
    if lowered in ("localhost", "localhost."):
        return True
    candidate = text.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    return isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None and addr.ipv4_mapped.is_loopback


def _check_local_url(raw_url: object, *, allowed_schemes: frozenset[str] = _LOCAL_REQUEST_SCHEMES) -> tuple[bool, str]:
    if not isinstance(raw_url, str) or not raw_url:
        return False, "<invalid host>"
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        return False, "<invalid host>"
    netloc = parsed.netloc
    if not netloc or "\\" in netloc or any(ch.isspace() or ord(ch) < 0x20 for ch in netloc):
        return False, "<invalid host>"
    if parsed.scheme.lower() not in allowed_schemes:
        return False, _safe_host(parsed.hostname)
    hostname = parsed.hostname
    if hostname is None:
        return False, "<invalid host>"
    if _is_loopback_host(hostname):
        return True, hostname
    return False, _safe_host(hostname)


def _rnet_method_name(method: object) -> str:
    return str(method).rsplit(".", 1)[-1].upper()


def _strip_redirect_body(call_kwargs: dict[str, Any]) -> None:
    for key in _BODY_KWARGS:
        call_kwargs.pop(key, None)
    headers = call_kwargs.get("headers")
    if isinstance(headers, Mapping):
        call_kwargs["headers"] = {k: v for k, v in headers.items() if str(k).lower() not in _BODY_HEADERS}


def _response_status_int(response: Any) -> int:
    return response.status_code.as_int() if hasattr(response.status_code, "as_int") else int(response.status_code)


def _redirect_location(response: Any) -> str | None:
    if _response_status_int(response) not in _REDIRECT_STATUSES:
        return None
    raw = response.headers.get("location")
    if not raw:
        return None
    return raw.decode("latin-1") if isinstance(raw, (bytes, bytearray)) else str(raw)


def _next_redirect_method(method: Any, status: int, call_kwargs: dict[str, Any]) -> Any:
    if status in (301, 302, 303):
        method_name = _rnet_method_name(method)
        if method_name not in ("GET", "HEAD"):
            _strip_redirect_body(call_kwargs)
            return rnet.Method.GET
    return method


class _OfflineGuardBlockedError(AssertionError):
    """Raised directly by ``offline_provider`` before any external network call."""


@contextmanager
def offline_provider(
    *,
    already_failed: Callable[[], bool] | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> Iterator[None]:
    """Block and record external network access across sockets, proxied requests, and rnet.

    Loopback addresses (127.0.0.0/8, ::1, localhost) and Unix sockets stay allowed.
    Any blocked attempt raises ``AssertionError`` before DNS or transport runs and fails
    the test on context exit even if application code caught or wrapped the error.
    """
    active = True
    lock = threading.Lock()
    attempts: list[str] = []
    client_states: dict[int, tuple[object, dict[str, Any]]] = {}
    proxy_urls: dict[int, tuple[object, str]] = {}

    def block(message: str) -> None:
        with lock:
            attempts.append(message)
        raise _OfflineGuardBlockedError(message)

    def check_url(raw_url: object, label: str, *, allowed_schemes: frozenset[str] = _LOCAL_REQUEST_SCHEMES) -> None:
        ok, host = _check_local_url(raw_url, allowed_schemes=allowed_schemes)
        if not ok:
            block(f"offline provider test blocked {label} to {host}")

    def check_rnet_proxies(
        url: object,
        method_name: str,
        client_state: Mapping[str, Any],
        kwargs: Mapping[str, Any],
    ) -> None:
        explicit: list[object] = []
        for source in (client_state.get("proxies"), kwargs.get("proxies")):
            if source:
                explicit.extend(source if isinstance(source, (list, tuple, set)) else [source])
        if kwargs.get("proxy") is not None:
            explicit.append(kwargs["proxy"])
        if explicit:
            for item in explicit:
                if isinstance(item, str):
                    proxy_url: object = item
                else:
                    recorded = proxy_urls.get(id(item))
                    proxy_url = recorded[1] if recorded is not None and recorded[0] is item else None
                ok, host = _check_local_url(proxy_url, allowed_schemes=_LOCAL_PROXY_SCHEMES)
                if not ok:
                    block(f"offline provider test blocked rnet {method_name} via proxy {host}")
            return

        no_proxy = kwargs.get("no_proxy")
        if no_proxy is None:
            no_proxy = client_state.get("no_proxy", False)
        if no_proxy:
            return

        no_proxy_values = [v for k, v in os.environ.items() if k.lower() == "no_proxy"]
        env_proxies: dict[str, list[str]] = {}
        for k, v in os.environ.items():
            lowered = k.lower()
            if lowered.endswith("_proxy") and lowered != "no_proxy" and v:
                env_proxies.setdefault(lowered, []).append(v)
        if not env_proxies:
            return
        try:
            parsed = urlsplit(str(url))
        except ValueError:
            return
        if (
            no_proxy_values
            and parsed.hostname
            and all(
                urllib.request.proxy_bypass_environment(parsed.hostname, proxies={"no": value})
                for value in no_proxy_values
            )
        ):
            return
        scheme = parsed.scheme.lower()
        proxy_keys = [f"{scheme}_proxy"]
        if scheme == "ws":
            proxy_keys.append("http_proxy")
        elif scheme == "wss":
            proxy_keys.append("https_proxy")
        proxy_keys.append("all_proxy")
        for key in proxy_keys:
            for candidate in env_proxies.get(key, ()):
                ok, host = _check_local_url(candidate, allowed_schemes=_LOCAL_PROXY_SCHEMES)
                if not ok:
                    block(f"offline provider test blocked rnet {method_name} via proxy {host}")

    def resolve_redirect_policy(client_state: Mapping[str, Any], kwargs: Mapping[str, Any]) -> tuple[bool, int]:
        allow = kwargs.get("allow_redirects")
        if allow is None:
            allow = client_state.get("allow_redirects", False)
        limit = kwargs.get("max_redirects")
        if limit is None:
            limit = client_state.get("max_redirects", _RNET_DEFAULT_MAX_REDIRECTS)
        return bool(allow), int(limit)

    orig_getaddrinfo = socket.getaddrinfo
    orig_gethostbyname = socket.gethostbyname
    orig_gethostbyname_ex = socket.gethostbyname_ex
    orig_gethostbyaddr = socket.gethostbyaddr
    orig_getnameinfo = socket.getnameinfo
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_sendto = socket.socket.sendto
    orig_send = socket.socket.send
    orig_sendall = socket.socket.sendall
    orig_sendmsg = getattr(socket.socket, "sendmsg", None)
    orig_sendfile = socket.socket.sendfile
    orig_ssl_send = ssl.SSLSocket.send
    orig_ssl_sendall = ssl.SSLSocket.sendall
    orig_ssl_write = ssl.SSLSocket.write
    orig_http_send = HTTPAdapter.send

    def guarded_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if not active:
            return orig_getaddrinfo(host, port, *args, **kwargs)
        if host is not None and host != "" and not _is_loopback_host(host):
            block(f"offline provider test blocked socket.getaddrinfo for {_safe_host(host)}")
        return orig_getaddrinfo(host, port, *args, **kwargs)

    def guarded_gethostbyname(hostname: str) -> str:
        if not active:
            return orig_gethostbyname(hostname)
        if not _is_loopback_host(hostname):
            block(f"offline provider test blocked socket.gethostbyname for {_safe_host(hostname)}")
        return orig_gethostbyname(hostname)

    def guarded_gethostbyname_ex(hostname: str) -> Any:
        if not active:
            return orig_gethostbyname_ex(hostname)
        if not _is_loopback_host(hostname):
            block(f"offline provider test blocked socket.gethostbyname_ex for {_safe_host(hostname)}")
        return orig_gethostbyname_ex(hostname)

    def guarded_gethostbyaddr(ip_address: str) -> Any:
        if not active:
            return orig_gethostbyaddr(ip_address)
        if not _is_loopback_host(ip_address):
            block(f"offline provider test blocked socket.gethostbyaddr for {_safe_host(ip_address)}")
        return ("localhost", [], [ip_address])

    def guarded_getnameinfo(sockaddr: Any, flags: int) -> tuple[str, str]:
        if not active:
            return orig_getnameinfo(sockaddr, flags)
        if flags & socket.NI_NUMERICHOST:
            return orig_getnameinfo(sockaddr, flags)
        host = sockaddr[0] if isinstance(sockaddr, tuple) and sockaddr else None
        if not _is_loopback_host(host):
            block(f"offline provider test blocked socket.getnameinfo for {_safe_host(host)}")
        _, service = orig_getnameinfo(sockaddr, flags | socket.NI_NUMERICHOST)
        return ("localhost", service)

    def check_inet_addr(sock: socket.socket, address: Any, op: str) -> None:
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        host = address[0] if isinstance(address, tuple) and address else None
        if not _is_loopback_host(host):
            block(f"offline provider test blocked {op} to {_safe_host(host)}")

    def check_connected_peer(sock: socket.socket, op: str) -> None:
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        try:
            peer = sock.getpeername()
        except OSError:
            return
        host = peer[0] if isinstance(peer, tuple) and peer else None
        if host is not None and not _is_loopback_host(host):
            block(f"offline provider test blocked {op} to {_safe_host(host)}")

    def guarded_connect(self: socket.socket, address: Any) -> Any:
        if not active:
            return orig_connect(self, address)
        check_inet_addr(self, address, "socket.connect")
        return orig_connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: Any) -> int:
        if not active:
            return orig_connect_ex(self, address)
        check_inet_addr(self, address, "socket.connect_ex")
        return orig_connect_ex(self, address)

    def guarded_sendto(self: socket.socket, data: Any, *args: Any) -> int:
        if not active:
            return orig_sendto(self, data, *args)
        if args:
            check_inet_addr(self, args[-1], "socket.sendto")
        return orig_sendto(self, data, *args)

    def guarded_send(self: socket.socket, data: Any, *args: Any) -> int:
        if not active:
            return orig_send(self, data, *args)
        check_connected_peer(self, "socket.send")
        return orig_send(self, data, *args)

    def guarded_sendall(self: socket.socket, data: Any, *args: Any) -> None:
        if not active:
            orig_sendall(self, data, *args)
            return
        check_connected_peer(self, "socket.sendall")
        orig_sendall(self, data, *args)

    def guarded_sendmsg(
        self: socket.socket,
        buffers: Any,
        ancdata: Any = (),
        flags: int = 0,
        address: Any = None,
    ) -> int:
        assert orig_sendmsg is not None
        if not active:
            return orig_sendmsg(self, buffers, ancdata, flags, address)
        if address is not None:
            check_inet_addr(self, address, "socket.sendmsg")
        else:
            check_connected_peer(self, "socket.sendmsg")
        return orig_sendmsg(self, buffers, ancdata, flags, address)

    def guarded_sendfile(self: socket.socket, file: Any, offset: int = 0, count: int | None = None) -> int:
        if not active:
            return orig_sendfile(self, file, offset, count)
        check_connected_peer(self, "socket.sendfile")
        return orig_sendfile(self, file, offset, count)

    def guarded_ssl_send(self: ssl.SSLSocket, data: Any, *args: Any) -> int:
        if not active:
            return orig_ssl_send(self, data, *args)
        check_connected_peer(self, "ssl.send")
        return orig_ssl_send(self, data, *args)

    def guarded_ssl_sendall(self: ssl.SSLSocket, data: Any, *args: Any) -> None:
        if not active:
            orig_ssl_sendall(self, data, *args)
            return
        check_connected_peer(self, "ssl.sendall")
        orig_ssl_sendall(self, data, *args)

    def guarded_ssl_write(self: ssl.SSLSocket, data: Any) -> int:
        if not active:
            return orig_ssl_write(self, data)
        check_connected_peer(self, "ssl.write")
        return orig_ssl_write(self, data)

    def guarded_http_send(
        self: HTTPAdapter,
        request: PreparedRequest,
        stream: bool = False,
        timeout: Any = None,
        verify: Any = True,
        cert: Any = None,
        proxies: Any = None,
    ) -> requests.Response:
        if not active:
            return orig_http_send(
                self, request, stream=stream, timeout=timeout, verify=verify, cert=cert, proxies=proxies
            )
        if proxies:
            proxy_url = select_proxy(request.url or "", proxies)
            if proxy_url:
                method = (request.method or "REQUEST").upper()
                ok, proxy_host = _check_local_url(proxy_url, allowed_schemes=_LOCAL_PROXY_SCHEMES)
                if not ok:
                    block(f"offline provider test blocked requests {method} via proxy {proxy_host}")
                check_url(request.url or "", f"requests {method}")
        return orig_http_send(self, request, stream=stream, timeout=timeout, verify=verify, cert=cert, proxies=proxies)

    orig_proxy_all = rnet.Proxy.all
    orig_proxy_http = rnet.Proxy.http
    orig_proxy_https = rnet.Proxy.https

    def wrap_proxy(orig: Any) -> Any:
        def wrapped(url: str, *args: Any, **kwargs: Any) -> Any:
            proxy = orig(url, *args, **kwargs)
            if active:
                with lock:
                    proxy_urls[id(proxy)] = (proxy, url)
            return proxy

        return staticmethod(wrapped)

    def get_client_state(client: object) -> dict[str, Any]:
        with lock:
            entry = client_states.get(id(client))
            if entry is not None and entry[0] is client:
                return dict(entry[1])
        return {}

    def record_client_state(client: object, kwargs: Mapping[str, Any]) -> None:
        tracked = {k: kwargs[k] for k in ("allow_redirects", "max_redirects", "proxies", "no_proxy") if k in kwargs}
        with lock:
            existing = client_states.get(id(client))
            state = dict(existing[1]) if existing is not None and existing[0] is client else {}
            state.update(tracked)
            client_states[id(client)] = (client, state)

    orig_bc_init = rnet.BlockingClient.__init__
    orig_bc_update = rnet.BlockingClient.update
    orig_bc_request = rnet.BlockingClient.request
    orig_bc_websocket = rnet.BlockingClient.websocket
    orig_bc_verbs = {name: getattr(rnet.BlockingClient, name) for name in _RNET_METHODS}

    orig_c_init = rnet.Client.__init__
    orig_c_update = rnet.Client.update
    orig_c_request = rnet.Client.request
    orig_c_websocket = rnet.Client.websocket
    orig_c_verbs = {name: getattr(rnet.Client, name) for name in _RNET_METHODS}

    orig_mod_request = rnet.request
    orig_mod_websocket = rnet.websocket
    orig_mod_verbs = {name: getattr(rnet, name) for name in _RNET_METHODS}

    def make_client_init(orig_init: Any) -> Any:
        def wrapped(self: Any, *args: Any, **kwargs: Any) -> None:
            if active:
                record_client_state(self, kwargs)
            if orig_init is object.__init__:
                orig_init(self)
            else:
                orig_init(self, *args, **kwargs)

        return wrapped

    def make_client_update(orig_update: Any) -> Any:
        def wrapped(self: Any, **kwargs: Any) -> Any:
            if active:
                record_client_state(self, kwargs)
            return orig_update(self, **kwargs)

        return wrapped

    def guarded_bc_request(self: Any, method: Any, url: str, **kwargs: Any) -> Any:
        if not active:
            return orig_bc_request(self, method, url, **kwargs)
        method_name = _rnet_method_name(method)
        state = get_client_state(self)
        check_rnet_proxies(url, method_name, state, kwargs)
        check_url(url, f"rnet {method_name}")
        allow_redirects, max_redirects = resolve_redirect_policy(state, kwargs)
        call_kwargs = dict(kwargs)
        call_kwargs["allow_redirects"] = False
        call_kwargs.pop("max_redirects", None)
        current_method = method
        current_url = url
        hops = 0
        while True:
            response = orig_bc_request(self, current_method, current_url, **call_kwargs)
            if not allow_redirects:
                return response
            location = _redirect_location(response)
            if location is None:
                return response
            next_url = urljoin(current_url, location)
            next_method_name = _rnet_method_name(current_method)
            ok, target_host = _check_local_url(next_url)
            if not ok:
                response.close()
                block(f"offline provider test blocked rnet {next_method_name} redirect to {target_host}")
            try:
                check_rnet_proxies(next_url, next_method_name, state, kwargs)
            except BaseException:
                response.close()
                raise
            if hops >= max_redirects:
                response.close()
                raise rnet.RedirectError("TooManyRedirects")
            status = _response_status_int(response)
            response.close()
            current_method = _next_redirect_method(current_method, status, call_kwargs)
            call_kwargs.pop("query", None)
            current_url = next_url
            hops += 1

    def guarded_bc_websocket(self: Any, url: str, **kwargs: Any) -> Any:
        if not active:
            return orig_bc_websocket(self, url, **kwargs)
        state = get_client_state(self)
        check_rnet_proxies(url, "WEBSOCKET", state, kwargs)
        check_url(url, "rnet WEBSOCKET")
        return orig_bc_websocket(self, url, **kwargs)

    def make_bc_verb(name: str, method_enum: Any) -> Any:
        orig_verb = orig_bc_verbs[name]

        def wrapped(self: Any, url: str, **kwargs: Any) -> Any:
            if not active:
                return orig_verb(self, url, **kwargs)
            return guarded_bc_request(self, method_enum, url, **kwargs)

        return wrapped

    async def run_async_rnet_request(
        send: Any,
        method: Any,
        url: str,
        allow_redirects: bool,
        max_redirects: int,
        call_kwargs: dict[str, Any],
        client_state: Mapping[str, Any],
        orig_kwargs: Mapping[str, Any],
    ) -> Any:
        current_method = method
        current_url = url
        hops = 0
        while True:
            response = await send(current_method, current_url, **call_kwargs)
            if not allow_redirects:
                return response
            location = _redirect_location(response)
            if location is None:
                return response
            next_url = urljoin(current_url, location)
            next_method_name = _rnet_method_name(current_method)
            ok, target_host = _check_local_url(next_url)
            if not ok:
                await response.close()
                block(f"offline provider test blocked rnet {next_method_name} redirect to {target_host}")
            try:
                check_rnet_proxies(next_url, next_method_name, client_state, orig_kwargs)
            except BaseException:
                await response.close()
                raise
            if hops >= max_redirects:
                await response.close()
                raise rnet.RedirectError("TooManyRedirects")
            status = _response_status_int(response)
            await response.close()
            current_method = _next_redirect_method(current_method, status, call_kwargs)
            call_kwargs.pop("query", None)
            current_url = next_url
            hops += 1

    def guarded_c_request(self: Any, method: Any, url: str, **kwargs: Any) -> Any:
        if not active:
            return orig_c_request(self, method, url, **kwargs)
        method_name = _rnet_method_name(method)
        state = get_client_state(self)
        check_rnet_proxies(url, method_name, state, kwargs)
        check_url(url, f"rnet {method_name}")
        allow_redirects, max_redirects = resolve_redirect_policy(state, kwargs)
        call_kwargs = dict(kwargs)
        call_kwargs["allow_redirects"] = False
        call_kwargs.pop("max_redirects", None)
        return run_async_rnet_request(
            lambda m, u, **kw: orig_c_request(self, m, u, **kw),
            method,
            url,
            allow_redirects,
            max_redirects,
            call_kwargs,
            state,
            kwargs,
        )

    def guarded_c_websocket(self: Any, url: str, **kwargs: Any) -> Any:
        if not active:
            return orig_c_websocket(self, url, **kwargs)
        state = get_client_state(self)
        check_rnet_proxies(url, "WEBSOCKET", state, kwargs)
        check_url(url, "rnet WEBSOCKET")
        return orig_c_websocket(self, url, **kwargs)

    def make_c_verb(name: str, method_enum: Any) -> Any:
        orig_verb = orig_c_verbs[name]

        def wrapped(self: Any, url: str, **kwargs: Any) -> Any:
            if not active:
                return orig_verb(self, url, **kwargs)
            return guarded_c_request(self, method_enum, url, **kwargs)

        return wrapped

    def guarded_mod_request(method: Any, url: str, **kwargs: Any) -> Any:
        if not active:
            return orig_mod_request(method, url, **kwargs)
        method_name = _rnet_method_name(method)
        check_rnet_proxies(url, method_name, {}, kwargs)
        check_url(url, f"rnet {method_name}")
        allow_redirects, max_redirects = resolve_redirect_policy({}, kwargs)
        call_kwargs = dict(kwargs)
        call_kwargs["allow_redirects"] = False
        call_kwargs.pop("max_redirects", None)
        return run_async_rnet_request(
            orig_mod_request,
            method,
            url,
            allow_redirects,
            max_redirects,
            call_kwargs,
            {},
            kwargs,
        )

    def guarded_mod_websocket(url: str, **kwargs: Any) -> Any:
        if not active:
            return orig_mod_websocket(url, **kwargs)
        check_rnet_proxies(url, "WEBSOCKET", {}, kwargs)
        check_url(url, "rnet WEBSOCKET")
        return orig_mod_websocket(url, **kwargs)

    def make_mod_verb(name: str, method_enum: Any) -> Any:
        orig_verb = orig_mod_verbs[name]

        def wrapped(url: str, **kwargs: Any) -> Any:
            if not active:
                return orig_verb(url, **kwargs)
            return guarded_mod_request(method_enum, url, **kwargs)

        return wrapped

    mp = monkeypatch if monkeypatch is not None else pytest.MonkeyPatch()
    body_exc: BaseException | None = None
    try:
        mp.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
        mp.setattr(socket, "gethostbyname", guarded_gethostbyname)
        mp.setattr(socket, "gethostbyname_ex", guarded_gethostbyname_ex)
        mp.setattr(socket, "gethostbyaddr", guarded_gethostbyaddr)
        mp.setattr(socket, "getnameinfo", guarded_getnameinfo)
        mp.setattr(socket.socket, "connect", guarded_connect)
        mp.setattr(socket.socket, "connect_ex", guarded_connect_ex)
        mp.setattr(socket.socket, "sendto", guarded_sendto)
        mp.setattr(socket.socket, "send", guarded_send)
        mp.setattr(socket.socket, "sendall", guarded_sendall)
        if orig_sendmsg is not None:
            mp.setattr(socket.socket, "sendmsg", guarded_sendmsg)
        mp.setattr(socket.socket, "sendfile", guarded_sendfile)
        mp.setattr(ssl.SSLSocket, "send", guarded_ssl_send)
        mp.setattr(ssl.SSLSocket, "sendall", guarded_ssl_sendall)
        mp.setattr(ssl.SSLSocket, "write", guarded_ssl_write)
        mp.setattr(HTTPAdapter, "send", guarded_http_send)

        mp.setattr(rnet.Proxy, "all", wrap_proxy(orig_proxy_all))
        mp.setattr(rnet.Proxy, "http", wrap_proxy(orig_proxy_http))
        mp.setattr(rnet.Proxy, "https", wrap_proxy(orig_proxy_https))

        mp.setattr(rnet.BlockingClient, "__init__", make_client_init(orig_bc_init))
        mp.setattr(rnet.BlockingClient, "update", make_client_update(orig_bc_update))
        mp.setattr(rnet.BlockingClient, "request", guarded_bc_request)
        mp.setattr(rnet.BlockingClient, "websocket", guarded_bc_websocket)
        for name, method_enum in _RNET_METHODS.items():
            mp.setattr(rnet.BlockingClient, name, make_bc_verb(name, method_enum))

        mp.setattr(rnet.Client, "__init__", make_client_init(orig_c_init))
        mp.setattr(rnet.Client, "update", make_client_update(orig_c_update))
        mp.setattr(rnet.Client, "request", guarded_c_request)
        mp.setattr(rnet.Client, "websocket", guarded_c_websocket)
        for name, method_enum in _RNET_METHODS.items():
            mp.setattr(rnet.Client, name, make_c_verb(name, method_enum))

        for mod in (rnet, rnet.rnet):
            mp.setattr(mod, "request", guarded_mod_request)
            mp.setattr(mod, "websocket", guarded_mod_websocket)
            for name, method_enum in _RNET_METHODS.items():
                mp.setattr(mod, name, make_mod_verb(name, method_enum))

        yield
    except BaseException as exc:
        body_exc = exc
        raise
    finally:
        active = False
        if monkeypatch is None:
            mp.undo()

        client_states.clear()
        proxy_urls.clear()

        suppress = isinstance(body_exc, _OfflineGuardBlockedError) or (already_failed is not None and already_failed())
        if attempts and not suppress:
            pytest.fail("; ".join(dict.fromkeys(attempts)))
