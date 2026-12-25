"""How stopping a relay affects pending logins and upstream sessions."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from tests.downloader.remote.process import lasting_sessions as lasting_sessions
from tests.downloader.remote.unit.test_remote_loopback import KEY, StubService, make_client, server  # noqa: F401
from tests.downloader.remote.unit.test_session_lifetime import logins, sessions  # noqa: F401
from downstream.downloader.core.api import auth_policy, relay_pool
from downstream.downloader.core.api.errors import APIError
from downstream.downloader.core.api.relay_pool import (
    RemoteLease,
    RemoteLogin,
    close_remote_pool,
    end_remote_pool,
    setup_remote_service,
)
from downstream.downloader.core.api.routes import setup_routes
from downstream.downloader.core.remote_protocol import (
    APIErrorCode,
)

pytestmark = [pytest.mark.unit, pytest.mark.process]


def relay_app() -> web.Application:
    app = web.Application()
    setup_routes(app)
    return app


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> dict[tuple, RemoteLease]:
    monkeypatch.setattr(relay_pool, "_remote_pool", {})
    monkeypatch.setattr(relay_pool, "_remote_logins", {})
    return relay_pool._remote_pool


def log_in(app: web.Application, client: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Log *client* in as a list call of *app* does. With no client, the call must not build one."""
    monkeypatch.setattr(relay_pool, "relay_service", lambda *args: client or pytest.fail("the relay built a service"))
    request: Any = SimpleNamespace(app=app, headers={"X-Secret-Key": KEY})
    policy = auth_policy.request_policy(request)
    return setup_remote_service(
        {"service": "EXAMPLE"}, "test", None, "example-1", policy=policy, relay_stop=app["relay_stop"]
    )


class Registry(dict[str, Any]):
    """The logins in progress of a relay that stops when the thread of a login adds itself, before or after the add."""

    def __init__(self, app: web.Application, before: bool) -> None:
        super().__init__()
        self.app, self.before = app, before

    def __setitem__(self, key: str, login: Any) -> None:
        if self.before:
            asyncio.run(end_remote_pool(self.app))
        super().__setitem__(key, login)
        if not self.before:
            asyncio.run(end_remote_pool(self.app))


@pytest.mark.parametrize("before", [True, False], ids=["before-the-add", "after-the-add"])
def test_a_login_that_starts_as_the_relay_stops_is_refused(
    server: SimpleNamespace,  # noqa: F811
    logins: list[Any],  # noqa: F811
    pool: dict[tuple, RemoteLease],
    monkeypatch: pytest.MonkeyPatch,
    before: bool,
) -> None:
    app = relay_app()
    monkeypatch.setattr(relay_pool, "_remote_logins", Registry(app, before))
    with pytest.raises(APIError) as refused:
        log_in(app, make_client(server.url), monkeypatch)
    assert refused.value.error_code == APIErrorCode.SERVER_DRAINING
    assert (refused.value.retryable, "\n" in refused.value.message) == (True, False)
    assert server.seen == [] and not relay_pool._remote_logins


def test_a_request_in_flight_keeps_its_own_error(
    server: SimpleNamespace,  # noqa: F811
    logins: list[Any],  # noqa: F811
    pool: dict[tuple, RemoteLease],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = relay_app()

    def fail(stub: StubService) -> None:
        asyncio.run(end_remote_pool(app))
        raise ValueError("EXAMPLE failed")

    StubService.hooks["titles"] = fail
    with pytest.raises(APIError, match="EXAMPLE failed"):
        log_in(app, make_client(server.url), monkeypatch)
    assert sessions() == []


def test_another_app_of_the_process_still_logs_in(
    server: SimpleNamespace,  # noqa: F811
    logins: list[Any],  # noqa: F811
    pool: dict[tuple, RemoteLease],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped, app = relay_app(), relay_app()
    asyncio.run(end_remote_pool(stopped))
    with pytest.raises(APIError):
        log_in(stopped, None, monkeypatch)
    log_in(app, make_client(server.url), monkeypatch).close()
    assert len(logins) == 1


async def test_the_last_call_ends_also_the_login_of_a_request_that_did_not_finish(
    pool: dict[tuple, RemoteLease],
) -> None:
    closed: list[str] = []
    login = RemoteLogin("owner", "test", "EXAMPLE", "example-1", SimpleNamespace(close=lambda: closed.append("login")))
    login.done = True
    relay_pool._remote_logins[login.id] = login
    app = relay_app()
    await end_remote_pool(app)
    assert not app["relay_stop"].ends
    await close_remote_pool(app)
    assert closed == ["login"]
