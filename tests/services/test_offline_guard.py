"""Verify that the provider test offline guard blocks external network paths without breaking local fixtures."""

from __future__ import annotations

import asyncio
import http.server
import os
import socket
import ssl
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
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
        if self.path == "/redirect-https-local":
            self.send_response(302)
            self.send_header("Location", "https://127.0.0.1:1/secure")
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

        for first_key, first_val, second_key, second_val, expected_host in (
            ("http_proxy", "http://evil-lower.invalid:8080", "HTTP_PROXY", f"{base_url}", "evil-lower.invalid"),
            ("HTTP_PROXY", "http://evil-upper.invalid:8080", "http_proxy", f"{base_url}", "evil-upper.invalid"),
        ):
            monkeypatch.delenv("http_proxy", raising=False)
            monkeypatch.delenv("HTTP_PROXY", raising=False)
            monkeypatch.setenv(first_key, first_val)
            monkeypatch.setenv(second_key, second_val)
            with pytest.raises(pytest.fail.Exception) as exc_mixed_case:
                with offline_provider():
                    try:
                        rnet.BlockingClient().get(f"{base_url}/ok")
                    except Exception:
                        pass
            assert expected_host in str(exc_mixed_case.value)

        monkeypatch.delenv("http_proxy", raising=False)
        monkeypatch.setenv("HTTP_PROXY", "http://evil-noproxy.invalid:8080")
        monkeypatch.setenv("no_proxy", "127.0.0.1")
        monkeypatch.setenv("NO_PROXY", "other.local")
        with pytest.raises(pytest.fail.Exception) as exc_conflict_noproxy:
            with offline_provider():
                try:
                    rnet.BlockingClient().get(f"{base_url}/ok")
                except Exception:
                    pass
        assert "evil-noproxy.invalid" in str(exc_conflict_noproxy.value)

        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        with offline_provider():
            response = rnet.BlockingClient().get(f"{base_url}/ok")
            assert response.status_code.as_int() == 200
            response.close()
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.setenv("HTTP_PROXY", "http://env-proxy.invalid:8080")

        with offline_provider():
            response = rnet.BlockingClient(no_proxy=True).get(f"{base_url}/ok")
            assert response.status_code.as_int() == 200
            response.close()
        assert seen == [("GET", "/ok"), ("GET", "/ok")]


def test_rnet_websocket_env_proxies_map_http_and_https_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    monkeypatch.delenv("WS_PROXY", raising=False)
    monkeypatch.delenv("ws_proxy", raising=False)
    monkeypatch.delenv("WSS_PROXY", raising=False)
    monkeypatch.delenv("wss_proxy", raising=False)

    monkeypatch.setenv("HTTP_PROXY", "http://ws-env-proxy.invalid:8080")
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    for action in (
        lambda: rnet.BlockingClient().websocket("ws://127.0.0.1:1/ws"),
        lambda: asyncio.run(rnet.Client().websocket("ws://127.0.0.1:1/ws")),
        lambda: asyncio.run(rnet.websocket("ws://127.0.0.1:1/ws")),
    ):
        with pytest.raises(pytest.fail.Exception) as exc_ws:
            with offline_provider():
                try:
                    action()
                except Exception:
                    pass
        assert "ws-env-proxy.invalid" in str(exc_ws.value)

    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://wss-env-proxy.invalid:8080")
    for action in (
        lambda: rnet.BlockingClient().websocket("wss://127.0.0.1:1/ws"),
        lambda: asyncio.run(rnet.Client().websocket("wss://127.0.0.1:1/ws")),
        lambda: asyncio.run(rnet.websocket("wss://127.0.0.1:1/ws")),
    ):
        with pytest.raises(pytest.fail.Exception) as exc_wss:
            with offline_provider():
                try:
                    action()
                except Exception:
                    pass
        assert "wss-env-proxy.invalid" in str(exc_wss.value)


def test_rnet_redirect_revalidates_env_proxy_on_scheme_change(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://redir-proxy.invalid:8080")

    with _loopback_http_server() as (base_url, _seen):
        with pytest.raises(pytest.fail.Exception) as exc_sync:
            with offline_provider():
                try:
                    rnet.BlockingClient(allow_redirects=True).get(f"{base_url}/redirect-https-local")
                except Exception:
                    pass
        assert "redir-proxy.invalid" in str(exc_sync.value)

        with pytest.raises(pytest.fail.Exception) as exc_async:
            with offline_provider():
                try:
                    asyncio.run(rnet.Client(allow_redirects=True).get(f"{base_url}/redirect-https-local"))
                except Exception:
                    pass
        assert "redir-proxy.invalid" in str(exc_async.value)


def test_wrapped_exception_still_fails_at_teardown_and_uncaught_guard_raises_once() -> None:
    class AppError(RuntimeError):
        pass

    with pytest.raises(pytest.fail.Exception) as exc_wrapped:
        with pytest.raises(AppError):
            with offline_provider():
                try:
                    socket.getaddrinfo("wrapped.invalid", 443)
                except AssertionError as exc:
                    raise AppError("translated failure") from exc
    assert "wrapped.invalid" in str(exc_wrapped.value)

    with pytest.raises(AssertionError) as exc_uncaught:
        with offline_provider():
            socket.getaddrinfo("uncaught.invalid", 443)
    assert not isinstance(exc_uncaught.value, pytest.fail.Exception)
    assert "uncaught.invalid" in str(exc_uncaught.value)


def test_gethostbyname_and_gethostbyname_ex_are_guarded() -> None:
    for fn_name in ("gethostbyname", "gethostbyname_ex"):
        with pytest.raises(pytest.fail.Exception) as exc_info:
            with offline_provider():
                try:
                    getattr(socket, fn_name)("provider.invalid")
                except Exception:
                    pass
        assert "provider.invalid" in str(exc_info.value)

    with offline_provider():
        assert socket.gethostbyname("127.0.0.1") == "127.0.0.1"
        _name, _aliases, addrs = socket.gethostbyname_ex("127.0.0.1")
        assert "127.0.0.1" in addrs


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
        assert socket.gethostbyaddr("127.0.0.2") == ("localhost", [], ["127.0.0.2"])
        assert socket.getnameinfo(("127.0.0.2", 80), 0)[0] == "localhost"

    for cls, method_name in (
        (socket.socket, "send"),
        (socket.socket, "sendall"),
        (socket.socket, "sendfile"),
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

    if hasattr(socket.socket, "sendmsg"):
        fake_connected = Mock(family=socket.AF_INET)
        fake_connected.getpeername.return_value = ("93.184.216.34", 443)
        with pytest.raises(pytest.fail.Exception) as exc_sendmsg_peer:
            with offline_provider():
                try:
                    socket.socket.sendmsg(fake_connected, [b"ping"])
                except Exception:
                    pass
        assert "93.184.216.34" in str(exc_sendmsg_peer.value)

        fake_unconnected = Mock(family=socket.AF_INET)
        with pytest.raises(pytest.fail.Exception) as exc_sendmsg_addr:
            with offline_provider():
                try:
                    socket.socket.sendmsg(fake_unconnected, [b"ping"], (), 0, ("93.184.216.34", 443))
                except Exception:
                    pass
        assert "93.184.216.34" in str(exc_sendmsg_addr.value)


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


def test_offline_provider_fixture_pytest_lifecycle_no_double_error_and_catches_wrapped(tmp_path: Path) -> None:
    services_dir = Path(__file__).resolve().parent
    repo_root = services_dir.parents[1]
    services_conftest = services_dir / "conftest.py"

    (tmp_path / "conftest.py").write_text(
        "import importlib.util\n"
        "from pathlib import Path\n"
        f"_spec = importlib.util.spec_from_file_location('_svc_conftest', Path({str(services_conftest)!r}))\n"
        "_mod = importlib.util.module_from_spec(_spec)\n"
        "_spec.loader.exec_module(_mod)\n"
        "_offline_provider = _mod._offline_provider\n"
        "pytest_runtest_makereport = _mod.pytest_runtest_makereport\n",
        encoding="utf-8",
    )
    test_file = tmp_path / "test_guard_lifecycle.py"
    test_file.write_text(
        "import socket\n"
        "import pytest\n\n"
        "class AppError(RuntimeError):\n"
        "    pass\n\n"
        "def test_uncaught_block() -> None:\n"
        "    socket.getaddrinfo('uncaught.invalid', 443)\n\n"
        "def test_wrapped_expected_error() -> None:\n"
        "    with pytest.raises(AppError):\n"
        "        try:\n"
        "            socket.getaddrinfo('wrapped.invalid', 443)\n"
        "        except AssertionError as exc:\n"
        "            raise AppError('translated') from exc\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(repo_root), str(services_dir)])
    uncaught_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "addopts=",
            f"--confcutdir={tmp_path}",
            "-p",
            "no:cacheprovider",
            f"{test_file}::test_uncaught_block",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert uncaught_run.returncode == 1
    assert "uncaught.invalid" in uncaught_run.stdout
    uncaught_summary = uncaught_run.stdout.strip().splitlines()[-1]
    assert "1 failed" in uncaught_summary
    assert "error" not in uncaught_summary.lower()

    wrapped_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "addopts=",
            f"--confcutdir={tmp_path}",
            "-p",
            "no:cacheprovider",
            f"{test_file}::test_wrapped_expected_error",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert wrapped_run.returncode == 1
    assert "wrapped.invalid" in wrapped_run.stdout
    wrapped_summary = wrapped_run.stdout.strip().splitlines()[-1]
    assert "1 error" in wrapped_summary or "1 failed" in wrapped_summary


def test_offline_provider_fixture_exempts_live_and_slow_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util
    from types import SimpleNamespace

    conftest_path = Path(__file__).resolve().parent / "conftest.py"
    spec = importlib.util.spec_from_file_location("_services_conftest_under_test", conftest_path)
    assert spec is not None and spec.loader is not None
    services_conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(services_conftest)
    fixture_fn = services_conftest._offline_provider.__wrapped__

    sentinel_calls: list[str] = []

    def fake_getaddrinfo(host: object, port: object, *args: object, **kwargs: object) -> list[object]:
        del port, args, kwargs
        sentinel_calls.append(str(host))
        return []

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    def make_request(marker_name: str | None) -> object:
        return SimpleNamespace(
            node=SimpleNamespace(get_closest_marker=lambda name: object() if name == marker_name else None)
        )

    with pytest.raises(pytest.fail.Exception) as exc_default:
        gen = fixture_fn(make_request(None), monkeypatch)
        next(gen)
        try:
            socket.getaddrinfo("provider.invalid", 443)
        except AssertionError:
            pass
        next(gen, None)
    assert "provider.invalid" in str(exc_default.value)
    assert sentinel_calls == []

    for exempt_marker in ("live", "slow"):
        gen = fixture_fn(make_request(exempt_marker), monkeypatch)
        next(gen)
        assert socket.getaddrinfo("provider.invalid", 443) == []
        assert next(gen, None) is None
    assert sentinel_calls == ["provider.invalid", "provider.invalid"]


def test_offline_provider_does_not_leak_guarded_http_send_with_parent_monkeypatch_fixture(tmp_path: Path) -> None:
    services_dir = Path(__file__).resolve().parent
    repo_root = services_dir.parents[1]
    services_conftest = services_dir / "conftest.py"

    # Parent conftest mimics tests/conftest.py::no_update_check instantiating monkeypatch
    # before child tests/services/conftest.py::_offline_provider sets up.
    (tmp_path / "conftest.py").write_text(
        "import pytest\n\n"
        "@pytest.fixture(autouse=True)\n"
        "def parent_uses_monkeypatch(monkeypatch: pytest.MonkeyPatch) -> None:\n"
        "    monkeypatch.setenv('PARENT_MONKEYPATCH_FIXTURE', '1')\n",
        encoding="utf-8",
    )
    svc_dir = tmp_path / "services"
    svc_dir.mkdir()
    (svc_dir / "conftest.py").write_text(
        "import importlib.util\n"
        "from pathlib import Path\n"
        f"_spec = importlib.util.spec_from_file_location('_svc_conftest', Path({str(services_conftest)!r}))\n"
        "_mod = importlib.util.module_from_spec(_spec)\n"
        "_spec.loader.exec_module(_mod)\n"
        "_offline_provider = _mod._offline_provider\n"
        "provider_requests = _mod.provider_requests\n"
        "pytest_runtest_makereport = _mod.pytest_runtest_makereport\n",
        encoding="utf-8",
    )
    (svc_dir / "test_a_uses_provider_requests.py").write_text(
        "def test_uses_provider_requests(provider_requests: list[str]) -> None:\n    assert provider_requests == []\n",
        encoding="utf-8",
    )
    (tmp_path / "test_b_after_services.py").write_text(
        "from requests.adapters import HTTPAdapter\n\n"
        "def test_http_adapter_send_is_unpatched() -> None:\n"
        "    assert HTTPAdapter.send.__name__ == 'send'\n"
        "    assert HTTPAdapter.send.__qualname__ == 'HTTPAdapter.send'\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(repo_root), str(services_dir)])
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "addopts=",
            f"--confcutdir={tmp_path}",
            "-p",
            "no:cacheprovider",
            str(svc_dir / "test_a_uses_provider_requests.py"),
            str(tmp_path / "test_b_after_services.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "2 passed" in run.stdout
