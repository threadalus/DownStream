"""Session cleanup and service errors when a request outlives its remote session."""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.downloader.remote.unit.test_client_presence import get, logged_in
from tests.downloader.remote.unit.test_remote_loopback import StubService, on_loop, server  # noqa: F401
from tests.downloader.remote.unit.test_remote_service_helpers import blob
from tests.downloader.remote.unit.test_session_lifetime import (  # noqa: F401
    create,
    error_code,
    logins,
    sessions,
)
from downstream.downloader.core.api import session_store
from downstream.downloader.core.api.session_store import SessionEntry, SessionStore
from downstream.downloader.core.config import config
from downstream.downloader.core.remote_protocol import TITLES_ROUTE, APIErrorCode

pytestmark = [pytest.mark.unit, pytest.mark.process]


def session_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def entry(
    server: SimpleNamespace,  # noqa: F811
    logins: list[Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> SessionEntry:
    """A remote session with a login cache."""
    monkeypatch.setitem(config.serve, "session_ttl", 300)
    assert create(server.url, session_id(), cache={"token": blob('"EXAMPLE"')}).status_code == 200
    (entry,) = sessions()
    assert logged_in(entry)
    entry.presence.attached()
    return entry


@pytest.mark.parametrize(("cache_tag", "busy"), [("_sessions/EXAMPLE", False), (None, True)], ids=["idle", "no-cache"])
async def test_an_end_with_nothing_to_write_late_starts_no_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_tag: str | None, busy: bool
) -> None:
    monkeypatch.setattr(config.directories, "cache", tmp_path)
    store = SessionStore()
    entry = await store.create("EXAMPLE", None, cache_tag=cache_tag)
    if busy:
        await entry.lock.acquire()
    assert await store.delete(entry.session_id) and not store._logins


@pytest.mark.parametrize("error", [None, RuntimeError, SystemExit], ids=["answers", "fails", "exits"])
@pytest.mark.parametrize(("call", "args"), [("request_input", ["code?"]), ("request_cdm", [{}]), ("ensure_active", [])])
def test_a_request_that_the_end_cuts_is_refused(
    server: SimpleNamespace,  # noqa: F811
    entry: SessionEntry,
    call: str,
    args: list[Any],
    error: type[BaseException] | None,
) -> None:
    """Also when the service goes on without the answer of its client, or exits."""

    def ask(stub: StubService) -> None:
        on_loop(server, session_store.get_session_store().delete(entry.session_id))
        with contextlib.suppress(RuntimeError):
            getattr(stub._input_bridge, call)(*args)
        if error:
            raise error(1)

    StubService.hooks["titles"] = ask
    assert error_code(get(server, TITLES_ROUTE, entry)) == APIErrorCode.SESSION_NOT_FOUND


@pytest.mark.parametrize("ended", [True, False], ids=["ended", "open"])
@pytest.mark.parametrize("error", [RuntimeError("EXAMPLE failed"), SystemExit(1)], ids=["error", "exit"])
def test_an_error_of_the_service_stays_that_error(
    server: SimpleNamespace,  # noqa: F811
    entry: SessionEntry,
    error: BaseException,
    ended: bool,
) -> None:
    def fail(stub: StubService) -> None:
        if ended:
            on_loop(server, session_store.get_session_store().delete(entry.session_id))
        raise error

    StubService.hooks["titles"] = fail
    reply = get(server, TITLES_ROUTE, entry)
    if isinstance(error, SystemExit):
        assert error_code(reply) == APIErrorCode.SERVICE_ERROR
    else:
        assert error_code(reply) == APIErrorCode.INTERNAL_ERROR and "EXAMPLE failed" in reply.json()["message"]
