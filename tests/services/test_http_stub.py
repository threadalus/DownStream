"""Unit tests for the shared BaseAdapter HTTP test seam in conftest.py."""

from __future__ import annotations

import asyncio
import socket
from unittest.mock import Mock

import pytest
import requests
import rnet

from service_helpers import StubHTTPAdapter, make_response, offline_provider


def test_missed_http_stub_fails_even_when_the_provider_catches_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve = Mock(side_effect=OSError("unexpected DNS lookup"))
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with requests.Session() as session:
        session.trust_env = False
        with pytest.raises(pytest.fail.Exception, match="getaddrinfo"):
            with offline_provider():
                try:
                    session.get("https://provider.invalid/pair", timeout=1)
                except Exception:
                    pass
    resolve.assert_not_called()


def test_native_transport_and_direct_connections_cannot_bypass_dns_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    connect = Mock(side_effect=OSError("unexpected connection"))
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(rnet.BlockingClient, "request", connect)
    with pytest.raises(pytest.fail.Exception, match="connect"):
        with offline_provider(), socket.socket() as sock, pytest.raises(AssertionError):
            sock.connect(("192.0.2.1", 443))
    with pytest.raises(pytest.fail.Exception, match="request"):
        with offline_provider(), pytest.raises(AssertionError):
            rnet.BlockingClient().request(rnet.Method.GET, "https://provider.invalid/")
    connect.assert_not_called()


def test_stub_http_adapter_serves_json_bytes_and_custom_responses_through_real_session() -> None:
    adapter = StubHTTPAdapter()
    adapter.add("GET", "https://api.example.test/items", {"items": [1, 2]})
    adapter.add("POST", "https://api.example.test/raw", b"raw-bytes")
    adapter.add(
        "GET",
        "https://api.example.test/redirect",
        make_response(b"", status_code=302, headers={"Location": "https://api.example.test/final"}),
    )
    adapter.add("GET", "https://api.example.test/final", {"ok": True})

    session = adapter.session()
    session.headers["X-Test"] = "1"

    first = session.get("https://api.example.test/items", timeout=5)
    assert first.json() == {"items": [1, 2]}
    assert adapter.calls[0].headers["X-Test"] == "1"
    assert adapter.calls[0].timeout == 5

    second = session.post("https://api.example.test/raw", data={"k": "v"})
    assert second.content == b"raw-bytes"
    assert adapter.calls[1].body == "k=v"

    # Real requests.Session follows redirects by default and stops when allow_redirects=False.
    redirected = session.get("https://api.example.test/redirect")
    assert redirected.json() == {"ok": True}
    assert redirected.url == "https://api.example.test/final"

    adapter.add(
        "GET",
        "https://api.example.test/no-follow",
        make_response(b"", status_code=302, headers={"Location": "https://api.example.test/final"}),
    )
    unfollowed = session.get("https://api.example.test/no-follow", allow_redirects=False)
    assert unfollowed.status_code == 302


def test_stub_http_adapter_streams_chunks_and_raises_exceptions() -> None:
    adapter = StubHTTPAdapter()
    adapter.add("GET", "https://api.example.test/stream", b"hello world")
    adapter.add("GET", "https://api.example.test/down", requests.ConnectionError("reset"))
    session = adapter.session()

    with session.get("https://api.example.test/stream", stream=True) as response:
        assert b"".join(response.iter_content(chunk_size=5)) == b"hello world"
    assert adapter.calls[0].stream is True

    with pytest.raises(requests.ConnectionError, match="reset"):
        session.get("https://api.example.test/down")


def test_stub_http_adapter_patch_http_adapter_intercepts_child_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = StubHTTPAdapter({("POST", "https://child.example.test/unlock"): {"ok": True}})
    adapter.patch_http_adapter(monkeypatch)

    child = requests.Session()
    child.trust_env = False
    response = child.post("https://child.example.test/unlock", allow_redirects=False, timeout=(2.0, 3.0))

    assert response.json() == {"ok": True}
    assert len(adapter.calls) == 1
    assert adapter.calls[0].timeout == (2.0, 3.0)


def test_make_response_derives_encoding_from_content_type_charset() -> None:
    response = make_response(b"caf\xe9", headers={"Content-Type": "text/plain; charset=iso-8859-1"})

    assert response.encoding == "iso-8859-1"
    assert response.text == "café"


def test_make_response_encodes_json_payload_with_declared_charset() -> None:
    response = make_response(
        {"ok": True, "label": "café"}, headers={"content-type": "application/json; charset=utf-16"}
    )

    assert response.encoding == "utf-16"
    assert response.json() == {"ok": True, "label": "café"}


@pytest.mark.parametrize("target", [rnet.BlockingClient, rnet.Client, rnet], ids=["blocking", "async", "module"])
@pytest.mark.parametrize(
    "verb", ["request", "get", "post", "put", "delete", "patch", "head", "options", "trace", "websocket"]
)
async def test_native_entry_points_fail_even_if_caught(monkeypatch, target, verb):
    transport = Mock(side_effect=OSError("unexpected transport"))
    monkeypatch.setattr(target, verb, transport)
    url = "wss://provider.invalid/" if verb == "websocket" else "https://provider.invalid/"
    args = (rnet.Method.GET,) if verb == "request" else ()
    with pytest.raises(pytest.fail.Exception, match=verb):
        with offline_provider(), pytest.raises(AssertionError):
            client = target if target is rnet else target()
            response = getattr(client, verb)(*args, url=url)
            if target is not rnet.BlockingClient:
                await response
    transport.assert_not_called()


@pytest.mark.parametrize("name", ["gethostbyaddr", "getnameinfo", "getaddrinfo"])
def test_unexpected_lookups_stop_before_the_resolver(monkeypatch, name):
    resolver = Mock()
    monkeypatch.setattr(socket, name, resolver)
    args = {
        "gethostbyaddr": ("192.0.2.1",),
        "getnameinfo": (("192.0.2.1", 443), 0),
        "getaddrinfo": (b"caf\xc3\xa9.invalid", 443),
    }
    with pytest.raises(pytest.fail.Exception, match=name):
        with offline_provider(), pytest.raises(AssertionError):
            getattr(socket, name)(*args[name])
    resolver.assert_not_called()


def test_numeric_conversions_and_localhost_need_no_external_dns():
    assert socket.getnameinfo(("192.0.2.1", 443), socket.NI_NUMERICHOST | socket.NI_NUMERICSERV) == ("192.0.2.1", "443")
    assert socket.getaddrinfo("192.0.2.1", 443, flags=socket.AI_NUMERICHOST)[0][4][0] == "192.0.2.1"
    for host in ("LOCALHOST", "localhost.", b"LOCALHOST."):
        assert socket.gethostbyname(host) == "127.0.0.1"


@pytest.mark.parametrize("name", ["send", "sendall", "sendmsg", "sendto", "connect_ex"])
def test_socket_writes_check_the_peer_or_explicit_destination(monkeypatch, name):
    if not hasattr(socket.socket, name):
        pytest.skip("socket operation unavailable")
    peer = ("192.0.2.1", 443)
    transport = Mock()
    monkeypatch.setattr(socket.socket, "getpeername", lambda self: peer)
    monkeypatch.setattr(socket.socket, name, transport)
    calls = {
        "send": [(b"x",)],
        "sendall": [(b"x",)],
        "sendmsg": [([b"x"],), ([b"x"], [], 0, peer)],
        "sendto": [(b"x", peer)],
        "connect_ex": [(peer,)],
    }
    with socket.socket() as sock:
        for args in calls[name]:
            with pytest.raises(pytest.fail.Exception, match=name):
                with offline_provider(), pytest.raises(AssertionError):
                    getattr(sock, name)(*args)
    transport.assert_not_called()


@pytest.mark.parametrize("mode", ["constructor", "update", "request", "session", "websocket"])
def test_proxy_cannot_route_loopback_to_external_host(monkeypatch, mode):
    from downstream.downloader.core.session import RnetSession

    transport = Mock()
    monkeypatch.setattr(rnet.BlockingClient, "request", transport)
    monkeypatch.setattr(rnet.BlockingClient, "websocket", transport)
    proxy = "http://proxy.invalid:8000"
    url = "http://127.0.0.1:8080/"
    with pytest.raises(pytest.fail.Exception, match="proxy"):
        with offline_provider(), pytest.raises(AssertionError):
            if mode == "session":
                RnetSession(proxy=proxy).get(url)
            elif mode == "websocket":
                rnet.BlockingClient().websocket("ws://localhost/", proxy=proxy)
            else:
                proxies = [rnet.Proxy.all(proxy)]
                client = rnet.BlockingClient(proxies=proxies if mode == "constructor" else None)
                if mode == "update":
                    client.update(proxies=proxies)
                client.request(rnet.Method.GET, url, **({"proxy": proxy} if mode == "request" else {}))
    transport.assert_not_called()


@pytest.mark.parametrize("target", ["session", "client", "module"])
async def test_native_redirect_is_inspected_before_a_second_request(monkeypatch, target):
    from unittest.mock import AsyncMock

    from downstream.downloader.core.session import RnetSession

    response = Mock(status=302, headers={"location": b"https://provider.invalid/path"})
    send = (Mock if target == "session" else AsyncMock)(return_value=response)
    if target == "session":
        monkeypatch.setattr(rnet.BlockingClient, "request", send)
    else:
        monkeypatch.setattr(rnet.Client, "get", send)
        monkeypatch.setattr(rnet, "get", send)
    url = "http://127.0.0.1:8080/"
    with pytest.raises(pytest.fail.Exception, match="redirect"):
        with offline_provider(), pytest.raises(AssertionError):
            if target == "session":
                RnetSession().get(url)
            elif target == "client":
                await rnet.Client(allow_redirects=True).get(url)
            else:
                await rnet.get(url, allow_redirects=True)
    send.assert_called_once()
    assert send.call_args.kwargs["allow_redirects"] is False


def test_requests_cannot_ask_a_loopback_proxy_for_an_external_url(monkeypatch):
    manager = Mock(side_effect=OSError("unexpected proxy connection"))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "proxy_manager_for", manager)
    with requests.Session() as session:
        session.trust_env = False
        session.proxies["http"] = "http://127.0.0.1:8080"
        with pytest.raises(pytest.fail.Exception, match="proxy"):
            with offline_provider(), pytest.raises(AssertionError):
                session.get("http://provider.invalid/")
    manager.assert_not_called()


async def test_local_native_redirect_and_proxy_reach_the_fixture(aiohttp_server):
    from aiohttp import web

    seen = []

    async def handler(request):
        seen.append(request.raw_path)
        if request.path == "/start":
            raise web.HTTPFound("/end")
        return web.Response(text="local")

    app = web.Application()
    app.router.add_get("/{path}", handler)
    server = await aiohttp_server(app)
    url = str(server.make_url("/start"))
    response = await rnet.get(url, allow_redirects=True)
    assert await response.text() == "local"
    proxy = rnet.Proxy.all(str(server.make_url("/")))
    response = await rnet.Client(proxies=[proxy]).get("http://127.0.0.1:1/proxied")
    assert await response.text() == "local"
    assert seen == ["/start", "/end", "http://127.0.0.1:1/proxied"]


def test_native_rejects_backslash(monkeypatch):
    transport = Mock()
    monkeypatch.setattr(rnet.BlockingClient, "get", transport)
    with pytest.raises(pytest.fail.Exception, match="get"):
        with offline_provider(), pytest.raises(AssertionError):
            rnet.BlockingClient().get(r"https://localhost\@127.0.0.1/")
    transport.assert_not_called()


@pytest.mark.parametrize("name", ["send", "sendall", "write"])
def test_tls_writes_check_peer(monkeypatch, name):
    import ssl

    transport = Mock()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with context.wrap_socket(socket.socket(), server_hostname="localhost", do_handshake_on_connect=False) as sock:
        monkeypatch.setattr(ssl.SSLSocket, "getpeername", lambda self: ("192.0.2.1", 443))
        monkeypatch.setattr(ssl.SSLSocket, name, transport)
        with pytest.raises(pytest.fail.Exception, match=name):
            with offline_provider(), pytest.raises(AssertionError):
                getattr(sock, name)(b"x")
        transport.assert_not_called()


@pytest.fixture
async def redirect_server(aiohttp_server):
    from aiohttp import web

    seen = []

    async def handler(request):
        seen.append((request.method, request.path_qs, await request.read(), request.headers.get("Content-Type")))
        if request.path == "/end":
            return web.Response(text="local")
        return web.Response(status=int(request.path[1:]), headers={"Location": "/end"})

    app = web.Application()
    app.router.add_route("*", "/{path}", handler)
    server = await aiohttp_server(app)
    return server, seen


@pytest.mark.parametrize("target", ["blocking", "async", "module", "session"])
@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
async def test_native_local_redirect_method_and_body(redirect_server, target, code):
    from downstream.downloader.core.session import RnetSession

    server, seen = redirect_server
    url = str(server.make_url(f"/{code}"))
    options = {"body": b"abc", "headers": {"Content-Type": "text/plain"}, "query": [("q", "7")]}
    if target == "blocking":
        client = rnet.BlockingClient(allow_redirects=True)
        response = await asyncio.to_thread(client.post, url, allow_redirects=None, **options)
    elif target == "async":
        response = await rnet.Client().request(method=rnet.Method.POST, url=url, allow_redirects=True, **options)
    elif target == "module":
        response = await rnet.post(url, allow_redirects=True, max_redirects=None, **options)
    else:
        response = await asyncio.to_thread(
            RnetSession().post, url, data=b"abc", params={"q": "7"}, headers=options["headers"]
        )
    assert (response.status_code if target == "session" else response.status) == 200
    assert seen == [
        ("POST", f"/{code}?q=7", b"abc", "text/plain"),
        ("GET", "/end", b"", None) if code in (301, 302, 303) else ("POST", "/end", b"abc", "text/plain"),
    ]


async def test_redirect_options_override_client_defaults(redirect_server):
    server, seen = redirect_server
    url = str(server.make_url("/303"))
    client = rnet.Client(allow_redirects=True, max_redirects=1)
    assert (await client.get(url, allow_redirects=False, max_redirects=None)).status == 303
    assert (await client.get(url, allow_redirects=None, max_redirects=1)).status == 200
    assert (await rnet.Client(allow_redirects=False).get(url, allow_redirects=True)).status == 200
    with pytest.raises(rnet.exceptions.RedirectError):
        await client.get(url, allow_redirects=True, max_redirects=1)
    assert [path for _, path, _, _ in seen] == ["/303", "/303", "/end", "/303", "/end", "/303"]
