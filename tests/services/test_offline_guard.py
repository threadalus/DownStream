"""Verify that the provider test offline guard blocks external network paths without breaking local fixtures."""

from __future__ import annotations

import asyncio
import http.server
import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import Mock

import aiohttp
from aiohttp import web
import pytest
import requests
import rnet
from service_helpers import StubHTTPAdapter, offline_provider

from downstream.downloader.core.session import RnetSession


class _LoopbackHandler(http.server.BaseHTTPRequestHandler):
    seen_methods: list[tuple[str, str]] = []

    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self._handle("POST")

    def _handle(self, method: str) -> None:
        self.__class__.seen_methods.append((method, self.path))
        if self.path == "/ok":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(f"ok:{method}".encode())
            return
        if self.path == "/redirect-local":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.end_headers()
            return
        if self.path == "/redirect-loop":
            self.send_response(302)
            self.send_header("Location", "/redirect-loop")
            self.end_headers()
            return
        if self.path == "/redirect-external":
            self.send_response(302)
            self.send_header("Location", "https://provider.invalid/leak?code=SECRET_REDIRECT")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@contextmanager
def _loopback_http_server() -> Iterator[tuple[str, list[tuple[str, str]]]]:
    _LoopbackHandler.seen_methods = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", _LoopbackHandler.seen_methods
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_caught_requests_attempt_fails_at_teardown_before_dns_and_omits_url() -> None:
    dns_events: list[str] = []
    active = True

    def audit(event: str, args: tuple[object, ...]) -> None:
        if active and event == "socket.getaddrinfo" and args and args[0] == "provider.invalid":
            dns_events.append(str(args[0]))

    sys_audit_installed = False
    try:
        import sys

        sys.addaudithook(audit)
        sys_audit_installed = True
        with pytest.raises(pytest.fail.Exception) as exc_info:
            with offline_provider():
                try:
                    requests.get("https://provider.invalid/pair?approval_code=SECRET_TOKEN", timeout=1)
                except Exception:
                    pass
    finally:
        active = False
        assert sys_audit_installed

    message = str(exc_info.value)
    assert dns_events == []
    assert "provider.invalid" in message
    assert "SECRET_TOKEN" not in message
    assert "/pair" not in message
    assert "https://" not in message


def test_caught_rnet_attempts_fail_at_teardown_without_leaking_url() -> None:
    secret_url = "https://provider.invalid/oauth/token?code=RNET_SECRET_123"

    def run_and_expect_teardown_failure(action: Any) -> str:
        with pytest.raises(pytest.fail.Exception) as exc_info:
            with offline_provider():
                try:
                    action()
                except Exception:
                    pass
        message = str(exc_info.value)
        assert "RNET_SECRET_123" not in message
        assert "/oauth/token" not in message
        assert "https://" not in message
        return message

    assert "provider.invalid" in run_and_expect_teardown_failure(lambda: rnet.BlockingClient().get(secret_url))
    assert "provider.invalid" in run_and_expect_teardown_failure(
        lambda: rnet.BlockingClient().websocket("wss://provider.invalid/ws?token=RNET_SECRET_123")
    )
    assert "provider.invalid" in run_and_expect_teardown_failure(lambda: asyncio.run(rnet.Client().get(secret_url)))
    assert "provider.invalid" in run_and_expect_teardown_failure(
        lambda: asyncio.run(rnet.Client().websocket("wss://provider.invalid/ws?token=RNET_SECRET_123"))
    )
    assert "provider.invalid" in run_and_expect_teardown_failure(lambda: asyncio.run(rnet.get(secret_url)))
    assert "provider.invalid" in run_and_expect_teardown_failure(
        lambda: asyncio.run(rnet.websocket("wss://provider.invalid/ws?token=RNET_SECRET_123"))
    )
    assert "provider.invalid" in run_and_expect_teardown_failure(lambda: RnetSession(max_retries=0).get(secret_url))


def test_backslash_authority_differential_is_blocked_without_echoing_authority() -> None:
    crafted = r"https://provider.invalid\@127.0.0.1/pair?code=DIFF_SECRET"
    with pytest.raises(pytest.fail.Exception) as exc_info:
        with offline_provider():
            try:
                rnet.BlockingClient().get(crafted)
            except Exception:
                pass
    message = str(exc_info.value)
    assert "<invalid host>" in message
    assert "DIFF_SECRET" not in message
    assert "127.0.0.1" not in message
    assert "\\" not in message


def test_requests_loopback_proxy_still_blocks_external_target_url() -> None:
    with _loopback_http_server() as (base_url, seen):
        with pytest.raises(pytest.fail.Exception) as exc_info:
            with offline_provider():
                try:
                    requests.get(
                        "https://provider.invalid/secret?token=PROXY_SECRET",
                        proxies={"https": base_url, "http": base_url},
                        timeout=1,
                    )
                except Exception:
                    pass
    message = str(exc_info.value)
    assert seen == []
    assert "provider.invalid" in message
    assert "PROXY_SECRET" not in message
    assert "/secret" not in message


def test_rnet_external_proxies_and_env_proxies_are_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    with _loopback_http_server() as (base_url, seen):
        with pytest.raises(pytest.fail.Exception) as exc_client:
            with offline_provider():
                client = rnet.BlockingClient(proxies=[rnet.Proxy.all("http://proxy.invalid:8080")])
                try:
                    client.get(f"{base_url}/ok")
                except Exception:
                    pass
        assert "proxy.invalid" in str(exc_client.value)

        with pytest.raises(pytest.fail.Exception) as exc_update:
            with offline_provider():
                client = rnet.BlockingClient()
                client.update(proxies=[rnet.Proxy.http("http://updated-proxy.invalid:8080")])
                try:
                    client.get(f"{base_url}/ok")
                except Exception:
                    pass
        assert "updated-proxy.invalid" in str(exc_update.value)

        with pytest.raises(pytest.fail.Exception) as exc_req:
            with offline_provider():
                client = rnet.BlockingClient()
                try:
                    client.get(f"{base_url}/ok", proxies=[rnet.Proxy.https("http://per-req.invalid:8080")])
                except Exception:
                    pass
        assert "per-req.invalid" in str(exc_req.value)

        monkeypatch.setenv("HTTP_PROXY", "http://env-proxy.invalid:8080")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        with pytest.raises(pytest.fail.Exception) as exc_env:
            with offline_provider():
                try:
                    rnet.BlockingClient().get(f"{base_url}/ok")
                except Exception:
                    pass
        assert "env-proxy.invalid" in str(exc_env.value)

        with offline_provider():
            response = rnet.BlockingClient(no_proxy=True).get(f"{base_url}/ok")
            assert response.status_code.as_int() == 200
            response.close()
        assert seen == [("GET", "/ok")]


def test_reverse_dns_and_connected_socket_writes_are_guarded() -> None:
    with pytest.raises(pytest.fail.Exception) as exc_byaddr:
        with offline_provider():
            try:
                socket.gethostbyaddr("93.184.216.34")
            except Exception:
                pass
    assert "93.184.216.34" in str(exc_byaddr.value)

    with pytest.raises(pytest.fail.Exception) as exc_nameinfo:
        with offline_provider():
            try:
                socket.getnameinfo(("93.184.216.34", 443), 0)
            except Exception:
                pass
    assert "93.184.216.34" in str(exc_nameinfo.value)

    with offline_provider():
        host, service = socket.getnameinfo(("93.184.216.34", 443), socket.NI_NUMERICHOST | socket.NI_NUMERICSERV)
        assert (host, service) == ("93.184.216.34", "443")
        socket.gethostbyaddr("127.0.0.1")

    for cls, method_name in (
        (socket.socket, "send"),
        (socket.socket, "sendall"),
        (ssl.SSLSocket, "send"),
        (ssl.SSLSocket, "sendall"),
        (ssl.SSLSocket, "write"),
    ):
        fake_sock = Mock(family=socket.AF_INET)
        fake_sock.getpeername.return_value = ("93.184.216.34", 443)
        with pytest.raises(pytest.fail.Exception) as exc_write:
            with offline_provider():
                try:
                    getattr(cls, method_name)(fake_sock, b"ping")
                except Exception:
                    pass
        assert "93.184.216.34" in str(exc_write.value)


def test_background_thread_network_attempt_fails_test_at_teardown() -> None:
    with pytest.raises(pytest.fail.Exception) as exc_info:
        with offline_provider():

            def worker() -> None:
                try:
                    socket.getaddrinfo("background.invalid", 443)
                except Exception:
                    pass

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(timeout=2)
    assert "background.invalid" in str(exc_info.value)


def test_loopback_http_websocket_and_rnet_redirects_work_while_external_redirect_fails() -> None:
    with _loopback_http_server() as (base_url, seen):
        req_resp = requests.get(f"{base_url}/ok", timeout=2)
        assert req_resp.status_code == 200
        assert req_resp.text == "ok:GET"

        client = rnet.BlockingClient(allow_redirects=True, max_redirects=2)
        post_resp = client.post(f"{base_url}/redirect-local", body=b"payload")
        assert post_resp.status_code.as_int() == 200
        assert post_resp.text() == "ok:GET"
        post_resp.close()

        head_resp = client.head(f"{base_url}/redirect-local")
        assert head_resp.status_code.as_int() == 200
        head_resp.close()

        with pytest.raises(rnet.RedirectError):
            client.get(f"{base_url}/redirect-loop")

        with pytest.raises(pytest.fail.Exception) as exc_redir:
            with offline_provider():
                try:
                    rnet.BlockingClient(allow_redirects=True).get(f"{base_url}/redirect-external")
                except Exception:
                    pass
        redir_msg = str(exc_redir.value)
        assert "provider.invalid" in redir_msg
        assert "SECRET_REDIRECT" not in redir_msg
        assert "/leak" not in redir_msg

        async def run_async_redirects() -> str:
            async_client = rnet.Client(allow_redirects=True, max_redirects=2)
            resp = await async_client.get(f"{base_url}/redirect-local")
            text = await resp.text()
            await resp.close()
            mod_resp = await rnet.get(f"{base_url}/redirect-local", allow_redirects=True)
            await mod_resp.close()
            return text

        assert asyncio.run(run_async_redirects()) == "ok:GET"

        with pytest.raises(pytest.fail.Exception) as exc_async_redir:
            with offline_provider():
                try:
                    asyncio.run(rnet.Client(allow_redirects=True).get(f"{base_url}/redirect-external"))
                except Exception:
                    pass
        assert "provider.invalid" in str(exc_async_redir.value)
        assert "SECRET_REDIRECT" not in str(exc_async_redir.value)

        assert ("POST", "/redirect-local") in seen
        assert ("GET", "/ok") in seen
        assert ("HEAD", "/redirect-local") in seen
        assert ("HEAD", "/ok") in seen

    async def run_ws() -> str:
        async def ws_handler(request: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            msg = await ws.receive_str()
            await ws.send_str(f"echo:{msg}")
            await ws.close()
            return ws

        app = web.Application()
        app.router.add_get("/ws", ws_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        try:
            sockets = site._server.sockets  # type: ignore[union-attr]
            port = sockets[0].getsockname()[1]
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
                    await ws.send_str("ping")
                    return await ws.receive_str()
        finally:
            await runner.cleanup()

    assert asyncio.run(run_ws()) == "echo:ping"


def test_provider_requests_and_stub_http_adapter_work_with_offline_guard(provider_requests: list[str]) -> None:
    adapter = StubHTTPAdapter({("GET", "https://provider.invalid/stub"): {"ok": True}})
    response = adapter.session().get("https://provider.invalid/stub")
    assert response.json() == {"ok": True}
    assert provider_requests == []

    with pytest.raises(AssertionError, match="provider request: GET"):
        requests.get("https://provider.invalid/direct", timeout=1)
    assert provider_requests == ["GET"]


@pytest.mark.live
def test_live_marker_is_exempt_from_autouse_offline_guard() -> None:
    assert socket.getaddrinfo.__module__ == "socket"


@pytest.mark.slow
def test_slow_marker_is_exempt_from_autouse_offline_guard() -> None:
    assert socket.getaddrinfo.__module__ == "socket"
