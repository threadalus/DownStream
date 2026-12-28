"""Pins the SIGHUP config reload: a valid file swaps the users in, a bad or restart-only file leaves the old one."""

from __future__ import annotations

import asyncio
import base64
import importlib
import logging
import os
import shutil
import sys
import threading
import uuid
import zlib
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from aiohttp import web

from downstream.downloader.commands import serve as serve_cmd
from downstream.downloader.core import cacher, config as config_module
from downstream.downloader.core import server_runtime
from downstream.downloader.core.api import catalogue_handlers, service_launch, session_store
from downstream.downloader.core.api.download_manager import DownloadQueueManager
from downstream.downloader.core.api.errors import APIError
from downstream.downloader.core.api.events import bus
from downstream.downloader.core.api.auth_policy import (
    admit_api_key,
    api_key_authentication,
    dashboard_authentication,
    owns_job,
    request_policy,
)
from downstream.downloader.core.api.key_policy import KeyPolicy
from downstream.downloader.core.api.request_cache import RequestCache, key_namespace
from downstream.downloader.core.api.routes import setup_routes
from downstream.downloader.core.api.session_store import SessionStore
from downstream.downloader.core.api.stats import stats
from downstream.downloader.core.config import config
from downstream.downloader.core.cacher import IdentityCacheWrites
from downstream.downloader.core.engine import EmbeddedEngine

pytestmark = pytest.mark.unit

LOG = logging.getLogger("serve")
needs_permissions = pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: -1)() == 0,
    reason="requires POSIX directory permissions as non-root",
)
requests_downloader = importlib.import_module("downstream.downloader.core.downloaders.requests")


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[web.Application, Path]:
    """An app serving the key ``old`` with one open CDM session, and a writable config path."""
    wvds = tmp_path / "wvds"
    prds = tmp_path / "prds"
    wvds.mkdir()
    prds.mkdir()
    (wvds / "dev.wvd").write_bytes(b"x")
    # a valid reload replaces every config section, so put each one back for the next test
    for name, value in list(vars(config).items()):
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(config.directories, "wvds", wvds)
    monkeypatch.setattr(config.directories, "prds", prds)
    monkeypatch.setattr(config, "serve", {"api_secret": "api", "users": {"old": {"devices": ["dev"]}}})
    path = tmp_path / "downstream.yaml"
    monkeypatch.setattr(config_module, "config_path", path)

    app = web.Application()
    app["config"] = {"users": {"old": {"devices": ["dev"]}, "api": {"devices": ["dev"]}}, "devices": {}}
    app["cdms"] = {("old", "dev"): object()}
    return app, path


def _write(path: Path, *, cache: Path | None = None, **serve: object) -> None:
    directories = {"wvds": str(path.parent / "wvds"), "prds": str(path.parent / "prds")}
    if cache is not None:
        directories["cache"] = str(cache)
    path.write_text(
        yaml.safe_dump(
            {
                "directories": directories,
                "serve": {"api_secret": "api", **serve},
            }
        ),
        encoding="utf8",
    )


def _reload(app: web.Application) -> bool:
    return serve_cmd.reload_config(app, no_key=False, serve_widevine=True, serve_playready=True)


def test_valid_reload_swaps_the_accepted_keys(running: tuple[web.Application, Path]) -> None:
    app, path = running
    _write(path, users={"new": {"devices": ["dev"]}})

    assert _reload(app) is True
    assert set(app["config"]["users"]) == {"new", "api"}
    assert app["config"]["devices"] == {"dev": path.parent / "wvds" / "dev.wvd"}
    assert config.serve["users"] == {"new": {"devices": ["dev"]}}
    assert ("old", "dev") in app["cdms"]


def test_invalid_file_keeps_the_running_config(running: tuple[web.Application, Path]) -> None:
    app, path = running
    _write(path, users={"new": {"devices": ["dev"], "tier": "gold"}})

    assert _reload(app) is False
    assert set(app["config"]["users"]) == {"old", "api"}
    assert config.serve["users"] == {"old": {"devices": ["dev"]}}


def test_config_check_that_exits_is_rejected_not_fatal(
    running: tuple[web.Application, Path], caplog: pytest.LogCaptureFixture
) -> None:
    app, path = running
    path.write_text(yaml.safe_dump({"filename_replacements": {"&": None}}), encoding="utf8")

    with caplog.at_level(logging.ERROR, logger=LOG.name):
        assert _reload(app) is False
    assert [r.getMessage() for r in caplog.records] == [
        "Config reload rejected, keeping the running config: filename_replacements must map text to text, not {'&': None}"
    ]
    assert set(app["config"]["users"]) == {"old", "api"}
    assert config.serve["users"] == {"old": {"devices": ["dev"]}}


def test_restart_only_change_is_reported_not_applied(
    running: tuple[web.Application, Path], caplog: pytest.LogCaptureFixture
) -> None:
    app, path = running
    _write(path, users={"new": {"devices": ["dev"]}}, remote_only=True)

    with caplog.at_level(logging.WARNING, logger=LOG.name):
        assert _reload(app) is False
    assert "restart" in caplog.text and "remote_only" in caplog.text
    assert set(app["config"]["users"]) == {"old", "api"}


async def test_reload_that_drops_the_dashboard_key_closes_its_routes(
    running: tuple[web.Application, Path], aiohttp_client
) -> None:
    app, path = running
    config.serve["dashboard"] = {"key": "dash"}
    app.middlewares.append(dashboard_authentication)
    app["debug_api"] = False
    setup_routes(app, remote_only=True, dashboard=True)
    client = await aiohttp_client(app)
    assert (await client.get("/api/dashboard/status", headers={"X-Secret-Key": "dash"})).status == 200
    stream = await client.get("/api/dashboard/events", headers={"X-Secret-Key": "dash"})
    assert b"event: stats" in await stream.content.readuntil(b"\n\n")

    _write(path, users={"old": {"devices": ["dev"]}})
    assert _reload(app) is True
    assert (await client.get("/api/dashboard/status")).status == 404
    assert (await client.get("/api/dashboard/status", headers={"X-Secret-Key": "dash"})).status == 404
    bus.publish("job", {"after": "reload"})
    assert b"after" not in await asyncio.wait_for(stream.content.read(), 2)


async def test_a_reload_that_moves_the_cache_leaves_no_ended_session_cache_behind(
    running: tuple[web.Application, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A session made before a SIGHUP that moves directories.cache still has its cache removed when it ends."""
    app, path = running
    old, new = tmp_path / "old_cache", tmp_path / "new_cache"
    monkeypatch.setattr(config.directories, "cache", old)
    store = SessionStore()
    tag = "_sessions/k/s/EXAMPLE"
    entry = await store.create("EXAMPLE", None, session_id="s", cache_tag=tag)
    (old / tag).mkdir(parents=True)
    (old / tag / "tokens.json").write_text("{}", encoding="utf8")
    _write(path, users={"old": {"devices": ["dev"]}})
    moved = yaml.safe_load(path.read_text(encoding="utf8"))
    moved["directories"]["cache"] = str(new)
    path.write_text(yaml.safe_dump(moved), encoding="utf8")

    assert _reload(app) is True
    assert Path(config.directories.cache) == new
    entry.idle_since -= store.ttl + 100
    assert await store.cleanup_expired() == 1

    assert not (old / "_sessions").exists()
    assert not (new / "_sessions").exists()


@pytest.fixture
def move_cache(
    running: tuple[web.Application, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[Path], None]:
    app, path = running
    monkeypatch.setattr(config.directories, "cache", tmp_path / "a")
    monkeypatch.setattr(session_store, "session_store", SessionStore())

    def move(root: Path) -> None:
        _write(path, cache=root, users={"old": {"devices": ["dev"]}})
        assert _reload(app)
        assert config.directories.cache == root

    return move


def _cache_file(root: Path, tag: str, key: str, value: str) -> Path:
    """Write one session cache file. ``value`` is also its modification time, so a higher value is a newer file."""
    directory = root / tag
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{key}.json"
    path.write_text(value, encoding="utf8")
    os.utime(path, (int(value), int(value)))
    return path


def _values(cache: dict[str, str]) -> dict[str, bytes]:
    return {key: zlib.decompress(base64.b64decode(value)) for key, value in cache.items()}


@pytest.mark.parametrize("last", ["c", "a"])
async def test_delete_after_cache_moves_returns_the_latest_files_and_preserves_other_sessions(
    move_cache: Callable[[Path], None], tmp_path: Path, last: str
) -> None:
    store = session_store.get_session_store()
    tag, other = "_sessions/k/s/EXAMPLE", "_sessions/k/other/EXAMPLE"
    a, b, final = tmp_path / "a", tmp_path / "b", tmp_path / last
    await store.create("EXAMPLE", None, session_id="s", cache_tag=tag, client_auth=True)
    _cache_file(a, tag, "tokens", "1")
    _cache_file(a, tag, "profile", "2")
    retired = _cache_file(a, other, "old", "3")
    await asyncio.to_thread(move_cache, b)
    await store.create("EXAMPLE", None, session_id="other", cache_tag=other, client_auth=True)
    _cache_file(b, tag, "tokens", "4")
    _cache_file(b, tag, "middle", "5")
    await asyncio.to_thread(move_cache, final)
    _cache_file(final, tag, "tokens", "6")
    siblings = [_cache_file(root, other, "sibling", "7") for root in (b, final)]

    auth = EmbeddedEngine().auth
    cache = await auth.close_session("s")
    assert _values(cache) == {
        "profile": b"2",
        "middle": b"5",
        "tokens": b"6",
    }
    for root in (a, b, final):
        assert root.is_dir()
        assert not (root / tag).exists()
    assert all(path.read_text() == "7" for path in siblings)
    assert retired.read_text() == "3"
    other_cache = await auth.close_session("other")
    if last == "c":
        assert set(other_cache) == {"sibling"}
        assert retired.read_text() == "3"
    else:
        assert set(other_cache) == {"sibling", "old"}
        assert not retired.exists()


async def test_a_file_not_written_again_after_the_cache_moves_back_returns_its_newest_value(
    move_cache: Callable[[Path], None], tmp_path: Path
) -> None:
    tag = "_sessions/k/s/EXAMPLE"
    a, b = tmp_path / "a", tmp_path / "b"
    await session_store.get_session_store().create("EXAMPLE", None, session_id="s", cache_tag=tag, client_auth=True)
    _cache_file(a, tag, "tokens", "1")
    await asyncio.to_thread(move_cache, b)
    _cache_file(b, tag, "tokens", "2")
    _cache_file(b, tag, "tied", "3")
    await asyncio.to_thread(move_cache, a)
    os.utime(_cache_file(a, tag, "tied", "4"), (3, 3))

    assert _values(await EmbeddedEngine().auth.close_session("s")) == {"tokens": b"2", "tied": b"4"}
    for root in (a, b):
        assert not (root / "_sessions").exists()


async def test_a_session_ignores_the_roots_retired_before_it_opened(
    move_cache: Callable[[Path], None], tmp_path: Path
) -> None:
    tag = "_sessions/k/s/EXAMPLE"
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    for root in (b, c):
        await asyncio.to_thread(move_cache, root)
    await session_store.get_session_store().create("EXAMPLE", None, session_id="s", cache_tag=tag, client_auth=True)
    retired = [_cache_file(root, tag, "old", "1") for root in (a, b)]
    _cache_file(c, tag, "new", "2")

    assert set(await EmbeddedEngine().auth.close_session("s")) == {"new"}
    assert all(path.exists() for path in retired)
    assert not (c / "_sessions").exists()


@pytest.mark.parametrize("ending", ["delete", "expire", "shutdown"])
async def test_every_ending_removes_the_session_cache_after_two_moves(
    move_cache: Callable[[Path], None], tmp_path: Path, ending: str
) -> None:
    store = session_store.get_session_store()
    tag = "_sessions/k/s/EXAMPLE"
    entry = await store.create("EXAMPLE", None, cache_tag=tag)
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    _cache_file(a, tag, "tokens", "1")
    for root in (b, c):
        await asyncio.to_thread(move_cache, root)
        _cache_file(root, tag, "tokens", "2")

    if ending == "expire":
        entry.idle_since -= store.ttl + 1
        assert await store.cleanup_expired() == 1
    elif ending == "shutdown":
        await store.close()
    else:
        assert await store.delete(entry.session_id)
    for root in (a, b, c):
        assert root.is_dir()
        assert not (root / "_sessions").exists()


async def test_a_request_that_outlives_its_session_leaves_no_cache_after_two_moves(
    move_cache: Callable[[Path], None], tmp_path: Path
) -> None:
    store = session_store.get_session_store()
    tag = "_sessions/k/s/EXAMPLE"
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    entry = await store.create("EXAMPLE", None, cache_tag=tag)
    async with entry.work():
        assert await store.delete(entry.session_id)
        _cache_file(a, tag, "late", "1")
        for root in (b, c):
            await asyncio.to_thread(move_cache, root)
            _cache_file(root, tag, "late", "2")
    await asyncio.gather(*store._logins)
    for root in (a, b, c):
        assert not (root / "_sessions").exists()


def _launched(authenticate: Callable[..., None] = lambda *_: None) -> service_launch.Launched:
    return service_launch.Launched(SimpleNamespace(log=LOG, authenticate=authenticate, close=lambda: None), None, None)


@pytest.mark.usefixtures("example_service")
async def test_a_login_that_outlives_its_session_leaves_no_cache_after_two_moves(
    move_cache: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    ended = threading.Event()

    def launch(purpose: service_launch.SessionLaunch, *_: object) -> service_launch.Launched:
        def authenticate(*_: object) -> None:
            assert ended.wait(5)
            _cache_file(a, purpose.cache_dir, "late", "1")
            for root in (b, c):
                move_cache(root)
                _cache_file(root, purpose.cache_dir, "late", "2")

        return _launched(authenticate)

    monkeypatch.setattr(service_launch, "launch_served", launch)
    created = await EmbeddedEngine().auth.create_session("EXAMPLE", title_id="movie")
    store = session_store.get_session_store()
    assert await store.delete(created.session_id)
    ended.set()
    await asyncio.gather(*store._logins)
    assert config.directories.cache == c
    for root in (a, b, c):
        assert not (root / "_sessions").exists()


@pytest.mark.usefixtures("example_service")
async def test_a_session_keeps_the_moves_made_during_its_creation(
    move_cache: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"

    def launch(purpose: service_launch.SessionLaunch, *_: object) -> service_launch.Launched:
        _cache_file(a, purpose.cache_dir, "initial", "1")
        move_cache(b)
        _cache_file(b, purpose.cache_dir, "middle", "2")
        move_cache(c)
        return _launched()

    monkeypatch.setattr(service_launch, "launch_served", launch)
    auth = EmbeddedEngine().auth
    created = await auth.create_session("EXAMPLE", title_id="movie")
    await asyncio.gather(*session_store.get_session_store()._logins)
    assert set(await auth.close_session(created.session_id)) == {"initial", "middle"}
    for root in (a, b, c):
        assert not (root / "_sessions").exists()


@pytest.mark.usefixtures("example_service")
async def test_a_create_that_a_newer_one_replaced_leaves_no_cache_after_two_moves(
    move_cache: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    building, replaced = threading.Event(), threading.Event()

    def launch(purpose: service_launch.SessionLaunch, *_: object) -> service_launch.Launched:
        if not building.is_set():
            _cache_file(a, purpose.cache_dir, "initial", "1")
            building.set()
            assert replaced.wait(5)
            for root in (b, c):
                move_cache(root)
                _cache_file(root, purpose.cache_dir, "late", "2")
        return _launched()

    monkeypatch.setattr(service_launch, "launch_served", launch)
    auth = EmbeddedEngine().auth
    session_id = str(uuid.uuid4())
    first = asyncio.create_task(auth.create_session("EXAMPLE", title_id="movie", options={"session_id": session_id}))
    assert await asyncio.to_thread(building.wait, 5)
    await auth.create_session("EXAMPLE", title_id="movie", options={"session_id": session_id})
    replaced.set()
    with pytest.raises(APIError, match="ended the remote session during its creation"):
        await first
    assert config.directories.cache == c
    for root in (a, b, c):
        assert not (root / "_sessions").exists()


async def test_sessions_can_open_and_end_while_a_reload_thread_moves_the_cache(
    move_cache: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event loop runs between the moment a reload changes the root and the moment it records the move."""
    store = session_store.get_session_store()
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    tags = {name: f"_sessions/k/{name}/EXAMPLE" for name in ("ends", "spans", "opens")}

    async def create(name: str) -> None:
        await store.create("EXAMPLE", None, session_id=name, cache_tag=tags[name], client_auth=True)
        _cache_file(config.directories.cache, tags[name], "first", "1")

    moved, resume = threading.Event(), threading.Event()

    def paused_record(root: Path) -> None:
        moved.set()
        assert resume.wait(5)
        session_store.record_cache_move(root)

    await create("ends")
    await create("spans")
    with monkeypatch.context() as patch:
        patch.setattr(server_runtime, "record_cache_move", paused_record)
        reload = asyncio.create_task(asyncio.to_thread(move_cache, b))
        assert await asyncio.to_thread(moved.wait, 5)
        _cache_file(b, tags["ends"], "second", "2")
        assert await store.delete("ends")
        await create("opens")
        resume.set()
        await reload
    for root in (a, b):
        assert not (root / tags["ends"]).exists()
    _cache_file(b, tags["spans"], "second", "2")
    await asyncio.to_thread(move_cache, c)

    auth = EmbeddedEngine().auth
    assert set(await auth.close_session("spans")) == {"first", "second"}
    assert set(await auth.close_session("opens")) == {"first"}
    for root in (a, b, c):
        assert not (root / "_sessions").exists()


@pytest.mark.parametrize("moment", ["before", "after"])
@pytest.mark.parametrize("ending", ["close", "delete"])
async def test_no_root_is_missed_when_the_cache_moves_again_as_a_session_ends(
    move_cache: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str, moment: str
) -> None:
    """A session ends before the move to B is recorded. That record and the move to C then land around its list read."""
    store = session_store.get_session_store()
    tag = "_sessions/k/s/EXAMPLE"
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    moved, resume = threading.Event(), threading.Event()
    reloads = ThreadPoolExecutor(1)

    def paused_record(root: Path) -> None:
        moved.set()
        assert resume.wait(5)
        session_store.record_cache_move(root)

    def finish_the_moves() -> None:
        if not resume.is_set():
            resume.set()
            reloads.submit(move_cache, c).result(5)

    class Moves(list[Path]):
        def __getitem__(self, index):  # type: ignore[no-untyped-def]
            if moment == "before":
                finish_the_moves()
            found = super().__getitem__(index)
            finish_the_moves()
            return found

    monkeypatch.setattr(session_store, "_cache_moves", Moves(session_store._cache_moves))
    monkeypatch.setattr(server_runtime, "record_cache_move", paused_record)
    await store.create("EXAMPLE", None, session_id="s", cache_tag=tag, client_auth=True)
    _cache_file(a, tag, "first", "1")
    first_move = reloads.submit(move_cache, b)
    assert await asyncio.to_thread(moved.wait, 5)
    _cache_file(b, tag, "second", "2")

    if ending == "close":
        assert set(await EmbeddedEngine().auth.close_session("s")) == {"first", "second"}
    else:
        assert await store.delete("s")
    first_move.result(5)
    assert config.directories.cache == c
    for root in (a, b):
        assert not (root / "_sessions").exists()


@needs_permissions
@pytest.mark.parametrize("ending", ["close", "expire", "shutdown"])
async def test_an_unreadable_root_is_skipped_with_a_warning(
    move_cache: Callable[[Path], None], tmp_path: Path, caplog: pytest.LogCaptureFixture, ending: str
) -> None:
    store = session_store.get_session_store()
    tag, other = "_sessions/k/s/EXAMPLE", "_sessions/k/other/EXAMPLE"
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    spans = await store.create("EXAMPLE", None, session_id="s", cache_tag=tag, client_auth=True)
    _cache_file(a, tag, "first", "1")
    await asyncio.to_thread(move_cache, b)
    _cache_file(b, tag, "lost", "987654321")
    await asyncio.to_thread(move_cache, c)
    _cache_file(c, tag, "last", "3")
    opened_later = await store.create("EXAMPLE", None, session_id="other", cache_tag=other)
    _cache_file(c, other, "last", "3")
    login = asyncio.create_task(asyncio.to_thread(lambda: None))
    store.track_login(login)

    b.chmod(0)
    try:
        with caplog.at_level(logging.WARNING):
            if ending == "close":
                cache = await EmbeddedEngine().auth.close_session("s")
                assert _values(cache) == {"first": b"1", "last": b"3"}
                assert await store.delete("other")
            elif ending == "expire":
                for entry in (spans, opened_later):
                    entry.idle_since -= store.ttl + 1
                assert await store.cleanup_expired() == 2
            else:
                await store.close()
                assert login.done()
    finally:
        b.chmod(0o700)
    for root in (a, c):
        assert not (root / "_sessions").exists()
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == (2 if ending == "close" else 1)  # a close reads the files, then removes them
    assert all(str(b / tag) in warning and "987654321" not in warning for warning in warnings)


@pytest.fixture
def serve_requests(
    move_cache: Callable[[Path], None], example_service: None, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Callable[[str, str], None]], None]:
    """Answer list and search requests with a service that runs ``work(title, cache_tag)`` on its worker thread."""
    monkeypatch.setattr(stats, "mode", "remote_only")

    def serve(work: Callable[[str, str], None]) -> None:
        def launch(purpose, data, service, title, profile, policy, request_cache):  # type: ignore[no-untyped-def]
            instance = SimpleNamespace()
            request_cache.attach(instance, data, service, True, policy)

            def answer() -> list[object]:
                work(title, instance.cache.service_tag)
                return []

            instance.get_titles = instance.search = answer
            return service_launch.Launched(instance, None, None)

        monkeypatch.setattr(service_launch, "launch_served", launch)

    return serve


@pytest.mark.parametrize("request_kind", ["list_titles", "search"])
@pytest.mark.parametrize("moves", ["b", "bc", "ba"])
async def test_a_request_returns_and_removes_its_files_when_the_cache_moves_during_it(
    move_cache: Callable[[Path], None],
    serve_requests: Callable[[Callable[[str, str], None]], None],
    tmp_path: Path,
    request_kind: str,
    moves: str,
) -> None:
    roots = {tmp_path / name for name in "a" + moves}
    others = {
        _cache_file(root, tag, "login", "9")
        for root in roots
        for tag in ("_requests/k/other/EXAMPLE", "_sessions/k/s/EXAMPLE", "_identity/k/EXAMPLE")
    }
    tags = []

    def work(title: str, tag: str) -> None:
        tags.append(tag)
        _cache_file(tmp_path / "a", tag, "start", "1")
        for number, name in enumerate(moves, 2):
            move_cache(tmp_path / name)
            for key in ("login", f"after{number}"):
                _cache_file(tmp_path / name, tag, key, str(number))

    serve_requests(work)
    answer = await getattr(EmbeddedEngine().catalogue, request_kind)("EXAMPLE", "t")

    expected = {"start": b"1", "login": b"%d" % (len(moves) + 1)}
    assert _values(answer.cache or {}) == expected | {f"after{n}": b"%d" % n for n in range(2, len(moves) + 2)}
    assert {path for root in roots for path in root.rglob("*") if path.is_file()} == others
    assert not any((root / tags[0]).parent.exists() for root in roots)


@pytest.mark.parametrize("ending", ["fails", "is_cancelled"])
async def test_a_request_that_does_not_finish_leaves_no_files_when_the_cache_moves_during_it(
    move_cache: Callable[[Path], None],
    serve_requests: Callable[[Callable[[str, str], None]], None],
    tmp_path: Path,
    ending: str,
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    moved, resume = threading.Event(), threading.Event()

    def work(title: str, tag: str) -> None:
        _cache_file(a, tag, "login", "1")
        move_cache(b)
        _cache_file(b, tag, "login", "2")
        moved.set()
        assert resume.wait(5)
        raise RuntimeError("boom")

    serve_requests(work)
    request = asyncio.create_task(EmbeddedEngine().catalogue.list_titles("EXAMPLE", "t"))
    try:
        assert await asyncio.to_thread(moved.wait, 5)
        if ending == "fails":
            resume.set()
        else:
            request.cancel()
        with pytest.raises(APIError if ending == "fails" else asyncio.CancelledError):
            await request
        for root in (a, b):
            assert root.is_dir()
            assert not (root / "_requests").exists()
    finally:
        resume.set()


async def test_two_requests_of_one_key_keep_their_own_files_when_the_cache_moves_between_them(
    move_cache: Callable[[Path], None],
    serve_requests: Callable[[Callable[[str, str], None]], None],
    tmp_path: Path,
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    written = {"1": threading.Event(), "2": threading.Event()}
    resume = {"1": threading.Event(), "2": threading.Event()}
    files = {}

    def work(title: str, tag: str) -> None:
        files[title] = _cache_file(config.directories.cache, tag, "login", title)
        written[title].set()
        assert resume[title].wait(5)

    serve_requests(work)
    catalogue = EmbeddedEngine().catalogue
    first = asyncio.create_task(catalogue.list_titles("EXAMPLE", "1"))
    assert await asyncio.to_thread(written["1"].wait, 5)
    await asyncio.to_thread(move_cache, b)
    second = asyncio.create_task(catalogue.list_titles("EXAMPLE", "2"))
    assert await asyncio.to_thread(written["2"].wait, 5)
    assert files["1"].parents[2].name == files["2"].parents[2].name  # the API key's directory, under both roots

    resume["1"].set()
    first_cache = (await first).cache
    assert files["2"].read_text() == "2"
    resume["2"].set()
    assert _values((await second).cache or {}) == {"login": b"2"}
    assert _values(first_cache or {}) == {"login": b"1"}
    for root in (a, b):
        assert not (root / "_requests").exists()


@needs_permissions
@pytest.mark.parametrize("unreadable", ["a", "b"])
async def test_a_request_skips_a_root_it_cannot_read(
    move_cache: Callable[[Path], None],
    serve_requests: Callable[[Callable[[str, str], None]], None],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    unreadable: str,
) -> None:
    readable = "b" if unreadable == "a" else "a"

    def work(title: str, tag: str) -> None:
        _cache_file(tmp_path / "a", tag, "a", "1")
        move_cache(tmp_path / "b")
        _cache_file(tmp_path / "b", tag, "b", "987654321")
        (tmp_path / unreadable).chmod(0)

    serve_requests(work)
    try:
        with caplog.at_level(logging.WARNING):
            answer = await EmbeddedEngine().catalogue.list_titles("EXAMPLE", "t")
    finally:
        (tmp_path / unreadable).chmod(0o700)
    assert set(answer.cache or {}) == {readable}
    assert not (tmp_path / readable / "_requests").exists()
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == 2  # one when it reads the files, one when it removes them
    assert all(str(tmp_path / unreadable / "_requests") in warning for warning in warnings)
    assert not any("987654321" in warning for warning in warnings)


def _identity_file(root: Path, api_key: str) -> Path:
    return _cache_file(root, f"_identity/{key_namespace(api_key)}/EXAMPLE", "device", "987654321")


@pytest.fixture
def evict(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Callable[..., list[str]]:
    """Run the background clean-up of removed API keys to its end, without an error, and return its warnings."""

    def run(*args: object, **kwargs: object) -> list[str]:
        errors: list[threading.ExceptHookArgs] = []
        monkeypatch.setattr(threading, "excepthook", errors.append)
        running_before = set(threading.enumerate())
        with caplog.at_level(logging.WARNING):
            server_runtime._evict_identity_cache_off_loop(*args, **kwargs)  # type: ignore[arg-type]
            for thread in set(threading.enumerate()) - running_before:
                thread.join(5)
                assert not thread.is_alive()
        assert [error.exc_value for error in errors] == []
        return [record.getMessage() for record in caplog.records]

    return run


@needs_permissions
@pytest.mark.parametrize("unreadable", ["a", "a/_identity", "b", "b/_identity"])
def test_removed_keys_lose_their_files_under_every_root_the_server_can_read(
    evict: Callable[..., list[str]], tmp_path: Path, unreadable: str
) -> None:
    roots = [tmp_path / name for name in "ab"]  # a reload moved the cache from a, and b is live
    removed = [_identity_file(root, key) for root in roots for key in ("gone", "gone too")]
    kept = [_identity_file(root, "kept") for root in roots]
    kept += [
        _cache_file(root, f"{tag}/k/s/EXAMPLE", "login", "1") for root in roots for tag in ("_requests", "_sessions")
    ]
    blocked = tmp_path / unreadable

    blocked.chmod(0)
    try:
        warnings = evict(["gone", "gone too"], cache_roots=roots)
    finally:
        blocked.chmod(0o700)

    assert [path for path in removed if path.exists()] == [path for path in removed if path.is_relative_to(blocked)]
    assert all(path.exists() for path in kept)
    assert len(warnings) == 1
    assert str(blocked) in warnings[0]
    assert "Permission denied" in warnings[0]
    assert "gone" not in warnings[0] and "987654321" not in warnings[0]


@pytest.mark.parametrize("added_back", ["the key being cleaned", "the next key"])
def test_a_key_added_back_during_the_clean_up_keeps_the_files_not_yet_removed(
    evict: Callable[..., list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, added_back: str
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    names = {key_namespace(key): key for key in ("one", "two")}
    files = {(root, key): _identity_file(root, key) for root in (a, b) for key in names.values()}
    users: set[str] = set()
    cleaned: list[str] = []
    rmtree = shutil.rmtree

    def rmtree_then_add_back(path: Path) -> None:
        rmtree(path)
        cleaned.append(names[path.name])
        if not users:
            users.update(cleaned if added_back == "the key being cleaned" else set(names.values()) - set(cleaned))

    monkeypatch.setattr(shutil, "rmtree", rmtree_then_add_back)
    assert evict(names.values(), cache_roots=(a, b), is_revoked=lambda key: key not in users) == []

    (back,) = users
    (other,) = set(names.values()) - users
    expected = {(b, back)} if added_back == "the key being cleaned" else {(a, back), (b, back)}
    assert {place for place, path in files.items() if path.exists()} == expected
    assert cleaned.count(other) == 2


def test_a_root_that_vanishes_during_the_clean_up_does_not_stop_it(
    evict: Callable[..., list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    files = [_identity_file(root, "gone") for root in (a, b)]
    rmtree = shutil.rmtree

    def vanish_first(path: Path) -> None:
        if a.exists():
            rmtree(a)
        rmtree(path)

    monkeypatch.setattr(shutil, "rmtree", vanish_first)
    assert evict(["gone"], cache_roots=(tmp_path / "missing", a, b)) == []
    assert not any(path.exists() for path in files)


@pytest.fixture
def run_evicting(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Callable[[Callable[[], bool]], list[str]]:
    """Run a reload or sync, assert it applied, join its eviction thread, and return its warnings."""

    def run(action: Callable[[], bool]) -> list[str]:
        errors: list[threading.ExceptHookArgs] = []
        monkeypatch.setattr(threading, "excepthook", errors.append)
        running_before = set(threading.enumerate())
        before_count = len(caplog.records)
        with caplog.at_level(logging.WARNING):
            assert action() is True
            for thread in set(threading.enumerate()) - running_before:
                thread.join(5)
                assert not thread.is_alive()
        assert [error.exc_value for error in errors] == []
        return [record.getMessage() for record in caplog.records[before_count:]]

    return run


@pytest.mark.parametrize("method", ["reload", "sync"])
def test_removing_a_key_after_two_cache_moves_cleans_every_folder_and_keeps_other_keys(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
) -> None:
    app, path = running
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    monkeypatch.setattr(config.directories, "cache", a)
    users = {"old": {"devices": ["dev"]}, "kept": {"devices": ["dev"]}}
    app["config"]["users"]["kept"] = {"devices": ["dev"]}
    config.serve["users"]["kept"] = {"devices": ["dev"]}

    removed = [_identity_file(a, "old")]
    kept = [_identity_file(a, "kept"), _cache_file(a, "_sessions/k/s/EXAMPLE", "login", "1")]
    for root in (b, c):
        _write(path, cache=root, users=users)
        assert _reload(app) is True
        removed.append(_identity_file(root, "old"))
        kept.append(_identity_file(root, "kept"))
        kept.append(_cache_file(root, "_requests/k/r/EXAMPLE", "login", "1"))

    if method == "reload":
        _write(path, cache=c, users={"kept": {"devices": ["dev"]}})
        warnings = run_evicting(lambda: _reload(app))
    else:
        config.serve["users"] = {"kept": {"devices": ["dev"]}}
        warnings = run_evicting(lambda: app["server_runtime"].sync_live_serve_config().applied)

    assert warnings == []
    assert [path for path in removed if path.exists()] == []
    assert all(path.exists() for path in kept)
    assert all(root.is_dir() for root in (a, b, c))


async def test_authenticated_request_does_not_wait_for_worker_reload_before_apply(
    running: tuple[web.Application, Path], aiohttp_client
) -> None:
    app, path = running
    _write(path, users={"old": {"devices": ["dev"]}})
    runtime = server_runtime.ServerRuntime.for_existing_app(
        app, no_key=False, serve_widevine=True, serve_playready=True, require_api_secret=False
    )
    candidate = config_module.read_reload_config(path)
    entered_before_apply = threading.Event()
    release_before_apply = threading.Event()
    worker_errors: list[BaseException] = []

    def before_apply() -> None:
        entered_before_apply.set()
        if not release_before_apply.wait(5):
            raise AssertionError("reload did not resume")

    def reload() -> None:
        try:
            runtime.apply_config_reload(candidate, before_apply=before_apply)
        except BaseException as exc:
            worker_errors.append(exc)

    worker = threading.Thread(target=reload)
    worker.start()
    assert entered_before_apply.wait(5)

    app.middlewares.append(server_runtime.make_api_auth_middleware())
    app.router.add_get("/api/health", lambda _request: web.json_response({"ok": True}))
    client = await aiohttp_client(app)
    timer = threading.Timer(0.25, release_before_apply.set)
    timer.start()
    try:
        started = asyncio.get_running_loop().time()
        response = await client.get("/api/health", headers={"X-Secret-Key": "old"})
        elapsed = asyncio.get_running_loop().time() - started
    finally:
        release_before_apply.set()
        timer.cancel()
        worker.join(5)

    assert worker_errors == []
    assert response.status == 200
    assert elapsed < 0.15


async def test_admission_of_another_key_does_not_wait_for_revoked_disk_write(
    running: tuple[web.Application, Path], monkeypatch: pytest.MonkeyPatch, aiohttp_client, tmp_path: Path
) -> None:
    app, path = running
    _write(path, users={"old": {"devices": ["dev"]}, "api": {"devices": ["dev"]}})
    runtime = server_runtime.ServerRuntime.for_existing_app(
        app, no_key=False, serve_widevine=True, serve_playready=True, require_api_secret=False
    )
    app.middlewares.append(server_runtime.make_api_auth_middleware())
    app.router.add_get("/api/health", lambda _request: web.json_response({"ok": True}))
    client = await aiohttp_client(app)

    write_started = threading.Event()
    release_write = threading.Event()
    real_write_cache_file = cacher.write_cache_file

    def paused_write(path: Path, content: bytes) -> None:
        write_started.set()
        if not release_write.wait(5):
            raise AssertionError("identity write did not resume")
        real_write_cache_file(path, content)

    monkeypatch.setattr(cacher, "write_cache_file", paused_write)
    writes = IdentityCacheWrites.for_key("old")
    writer = threading.Thread(target=lambda: writes.write(tmp_path / "identity.json", b"old"))
    writer.start()
    assert write_started.wait(5)

    revoked = threading.Event()
    real_revoke = IdentityCacheWrites.revoke.__func__

    def revoke(cls: type[IdentityCacheWrites], key: str) -> IdentityCacheWrites | None:
        result = real_revoke(cls, key)
        if key == "old":
            revoked.set()
        return result

    monkeypatch.setattr(IdentityCacheWrites, "revoke", classmethod(revoke))
    _write(path, users={"api": {"devices": ["dev"]}})
    worker_errors: list[BaseException] = []

    def reload() -> None:
        try:
            runtime.reload_from_path(path)
        except BaseException as exc:
            worker_errors.append(exc)

    reload_worker = threading.Thread(target=reload)
    reload_worker.start()
    assert revoked.wait(5)

    timer = threading.Timer(0.25, release_write.set)
    timer.start()
    try:
        started = asyncio.get_running_loop().time()
        response = await client.get("/api/health", headers={"X-Secret-Key": "api"})
        elapsed = asyncio.get_running_loop().time() - started
    finally:
        release_write.set()
        timer.cancel()
        writer.join(5)
        reload_worker.join(5)

    assert worker_errors == []
    assert response.status == 200
    assert elapsed < 0.15


@pytest.mark.parametrize("method", ["reload", "sync"])
@pytest.mark.parametrize("move", [False, True])
async def test_a_request_cannot_restore_a_revoked_identity_after_eviction(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
    move: bool,
) -> None:
    app, path = running
    a, b = tmp_path / "a", tmp_path / "b"
    monkeypatch.setattr(config.directories, "cache", a)
    monkeypatch.setattr(stats, "mode", "remote_only")
    kept = {"kept": {"devices": ["dev"]}}
    _write(path, cache=a, users={**kept, "old": {"devices": ["dev"]}})
    assert _reload(app)
    runtime = app["server_runtime"]
    store = SessionStore()
    monkeypatch.setattr(session_store, "session_store", store)
    other = await store.create("EXAMPLE", None, owner_key="kept")
    kept_file = _identity_file(a, "kept")
    request = RequestCache()
    service = SimpleNamespace(IDENTITY_CACHE=("device",))
    policy = KeyPolicy.of("old")
    request.attach(service, {}, "EXAMPLE", True, policy)
    device = service.cache.get("device")
    device.set("synthetic")
    assert device.path.is_file()

    started, resume = asyncio.Event(), asyncio.Event()

    async def finish_request() -> None:
        started.set()
        await resume.wait()
        device.set("renewed")
        service.cache.get("device2").set("another")
        await request.cleanup()
        # A login admitted before reload can also finish launching its service afterwards.
        login = RequestCache()
        login.attach(service, {}, "EXAMPLE", True, policy)
        service.cache.get("device3").set("late")
        await login.cleanup()

    pending = asyncio.create_task(finish_request())
    try:
        await started.wait()
        if method == "reload":
            _write(path, cache=a, users=kept)
            assert run_evicting(lambda: _reload(app)) == []
        else:
            config.serve["users"] = kept
            assert run_evicting(lambda: runtime.sync_live_serve_config().applied) == []
        assert not device.path.exists()
        if move:
            _write(path, cache=b, users=kept)
            assert _reload(app)
            assert config.directories.cache == b
    finally:
        resume.set()
        await pending

    assert all(not (root / "_identity" / key_namespace("old")).exists() for root in (a, b))
    assert kept_file.is_file() and store.peek(other.session_id) is other

    _write(path, cache=b if move else a, users={**kept, "old": {"devices": ["dev"]}})
    assert _reload(app)
    fresh = RequestCache()
    fresh.attach(service, {}, "EXAMPLE", True, KeyPolicy.of("old"))
    service.cache.get("device").set("fresh")
    device.set("stale")
    assert service.cache.get("device").data == "fresh"
    await fresh.cleanup()


@pytest.mark.parametrize("method", ["reload", "sync"])
@pytest.mark.parametrize("replacement", ["new", None])
async def test_a_late_login_cannot_restore_a_removed_api_secret(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
    replacement: str | None,
) -> None:
    app, path = running
    a, b = tmp_path / "cache_v1", tmp_path / "cache_v2"
    monkeypatch.setattr(config.directories, "cache", a)
    monkeypatch.setattr(stats, "mode", "remote_only")
    runtime = server_runtime.ServerRuntime.for_existing_app(
        app, no_key=False, serve_widevine=True, serve_playready=True, require_api_secret=False
    )
    admitted = KeyPolicy.of("api", runtime.raw_serve)
    existing = _identity_file(a, "api")

    if method == "reload":
        _write(path, cache=b, api_secret=replacement, users=config.serve["users"])
        assert run_evicting(lambda: runtime.reload_from_path(path).applied) == []
        assert config.directories.cache == b
    else:
        config.serve["api_secret"] = replacement
        assert run_evicting(lambda: runtime.sync_live_serve_config().applied) == []
    assert not existing.exists()

    async def login(policy: KeyPolicy) -> None:
        cache = RequestCache()
        service = SimpleNamespace(IDENTITY_CACHE=("device",))
        cache.attach(service, {}, "EXAMPLE", True, policy)
        service.cache.get("device").set("login")
        await cache.cleanup()

    await login(admitted)
    assert all(not (root / "_identity" / key_namespace("api")).exists() for root in (a, b))
    assert set(app["config"]["users"]) == ({"old", replacement} if replacement else {"old"})
    for key in app["config"]["users"]:
        await login(KeyPolicy.of(key, runtime.raw_serve))
        assert (config.directories.cache / "_identity" / key_namespace(key) / "EXAMPLE" / "device.json").is_file()


@pytest.mark.parametrize(
    "middleware",
    [
        api_key_authentication,
        server_runtime.make_api_auth_middleware(),
        server_runtime.make_integrated_auth_middleware(),
    ],
)
async def test_search_keeps_the_admitted_policy_while_reading_the_body(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    example_service: None,
    aiohttp_client,
    middleware,
) -> None:
    app, path = running
    a, b = tmp_path / "cache_v1", tmp_path / "cache_v2"
    monkeypatch.setattr(config.directories, "cache", a)
    monkeypatch.setattr(stats, "mode", "remote_only")
    _write(path, cache=a, users=config.serve["users"], services=["EXAMPLE"])
    assert _reload(app)
    existing = _identity_file(a, "old")
    reading = asyncio.Event()
    seen = []

    async def search(request: web.Request) -> web.StreamResponse:
        reading.set()
        return await catalogue_handlers.search(request)

    async def body() -> AsyncIterator[bytes]:
        yield b'{"service":"EXAMPLE",'
        await asyncio.wait_for(reading.wait(), 5)
        _write(path, cache=b, users={})
        await asyncio.to_thread(run_evicting, lambda: _reload(app))
        assert not existing.exists()
        yield b'"query":"test"}'

    def run_search(data, service, query, policy, request_cache):
        seen.append((policy.owner_key, policy.configured, policy.admin, policy.services))
        instance = SimpleNamespace(IDENTITY_CACHE=("device",))
        request_cache.attach(instance, data, service, True, policy)
        instance.cache.get("device").set("late")
        return []

    monkeypatch.setattr(service_launch, "run_service_search", run_search)
    app.middlewares.append(middleware)
    app["engine"] = EmbeddedEngine()
    app.router.add_post("/api/search", search)
    client = await aiohttp_client(app)
    headers = {"X-Secret-Key": "old", "Content-Type": "application/json"}
    response = await client.post("/api/search", headers=headers, data=body())
    assert response.status == 200
    assert config.directories.cache == b
    assert (await client.post("/api/search", headers=headers, json={})).status == 401
    assert seen == [("old", True, False, ["EXAMPLE"])]
    assert all(not (root / "_identity" / key_namespace("old")).exists() for root in (a, b))


def test_unpinned_request_policy_rejects_a_key_removed_during_reload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = "old"
    stale_serve = {"users": {key: {"service_config": {"EXAMPLE": {}}}}}
    request = SimpleNamespace(
        headers={"X-Secret-Key": key, "X-Client-Id": "client"},
        match_info=SimpleNamespace(route=None),
        app={
            "config": {"users": {"kept": {}}, "no_key": False},
            "debug_api": True,
            "server_runtime": SimpleNamespace(raw_serve=stale_serve),
        },
        remote="127.0.0.1",
    )

    policy = request_policy(request)

    assert policy.owner_key == key
    assert not policy.configured
    assert not policy.admin
    assert not policy.allows("server_cdm", "EXAMPLE")
    assert policy.client_id == "client"
    assert policy.debug_api
    assert policy.remote_addr == "127.0.0.1"

    monkeypatch.setattr(stats, "mode", "remote_only")
    monkeypatch.setattr(config.directories, "cache", tmp_path)
    service = SimpleNamespace(IDENTITY_CACHE=("device",))
    request_cache = RequestCache()
    request_cache.attach(service, {}, "EXAMPLE", True, policy)
    service.cache.get("device").set("late")
    assert not (tmp_path / "_identity" / key_namespace(key) / "EXAMPLE" / "device.json").exists()


def test_request_policy_does_not_accept_a_stale_api_secret() -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": "api"},
        app={
            "config": {"users": {"kept": {}}, "no_key": False},
            "server_runtime": SimpleNamespace(raw_serve={"api_secret": "api", "users": {"kept": {}}}),
        },
    )

    policy = request_policy(request)

    assert policy.denied
    assert not policy.admin
    assert policy.services == []


def test_request_policy_prefers_app_users_without_runtime() -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": "good-key"},
        app={"config": {"users": {"good-key": {}}, "no_key": False}},
    )

    policy = request_policy(request)

    assert not policy.denied
    assert policy.owner_key == "good-key"
    assert policy.services is None


@pytest.mark.parametrize(
    ("key", "admin", "denied"), [("master", True, False), ("named", False, False), ("Master", False, True)]
)
def test_bare_app_request_policy_uses_global_secret_and_users(
    monkeypatch: pytest.MonkeyPatch, key: str, admin: bool, denied: bool
) -> None:
    monkeypatch.setattr(config, "serve", {"api_secret": "master", "users": {"named": {}}})

    policy = request_policy(SimpleNamespace(headers={"X-Secret-Key": key}, app={}))

    assert policy.owner_key == key
    assert policy.admin is admin
    assert policy.denied is denied


def test_request_policy_uses_raw_serve_permissions_for_the_api_secret() -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": "master"},
        app={
            "config": {"users": {"master": {"devices": ["dev"], "username": "api_user"}}},
            "server_runtime": SimpleNamespace(
                raw_serve={"api_secret": "master", "users": {"named": {"server_accounts": True}}}
            ),
        },
    )

    policy = request_policy(request)

    assert not policy.denied
    assert policy.owner_key == "master"
    assert not policy.configured
    assert policy.admin
    assert policy.allows("server_accounts")


def test_non_ascii_api_keys_are_rejected_without_a_server_error() -> None:
    request = SimpleNamespace(headers={"X-Secret-Key": "é"}, app={"config": {"users": {"ascii": {}}}})

    assert request_policy(request).denied
    assert not admit_api_key(request, "é")


@pytest.mark.parametrize(
    ("caller", "owner", "expected"),
    [("api", "api", True), ("api", "other", False), ("é", "api", False), ("api", "é", False), ("é", "é", False)],
)
def test_job_ownership_requires_matching_ascii_keys(caller: str, owner: str, expected: bool) -> None:
    assert owns_job(SimpleNamespace(owner_key=owner), KeyPolicy(caller_key=caller)) is expected


@pytest.mark.parametrize("key", ["removed", "kept"])
def test_request_policy_fails_closed_when_app_config_is_missing(key: str) -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": key},
        app={"server_runtime": SimpleNamespace(raw_serve={"users": {"kept": {}}})},
    )

    policy = request_policy(request)

    assert policy.denied
    assert not policy.admin
    assert policy.services == []


def test_no_key_request_policy_keeps_a_supplied_key() -> None:
    key = "old"
    request = SimpleNamespace(
        headers={"X-Secret-Key": key},
        app={
            "config": {"no_key": True, "users": {key: {}}},
            "server_runtime": SimpleNamespace(raw_serve={"users": {key: {}}}),
        },
        remote="127.0.0.1",
    )

    policy = request_policy(request)

    assert policy.owner_key == key
    assert policy.configured


@pytest.mark.parametrize("key", ["disabled-master", "unlisted"])
def test_no_key_request_policy_ignores_unlisted_keys(key: str) -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": key},
        app={
            "config": {"no_key": True, "users": {}},
            "server_runtime": SimpleNamespace(raw_serve={"api_secret": "disabled-master"}),
        },
    )

    policy = request_policy(request)

    assert policy.owner_key == "anonymous"
    assert policy.admin
    assert IdentityCacheWrites.revoke(key) is None


def test_no_key_request_policy_rejects_a_user_missing_from_raw_permissions() -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": "old"},
        app={
            "config": {"no_key": True, "users": {"old": {}}},
            "server_runtime": SimpleNamespace(raw_serve={"users": {"kept": {}}}),
        },
    )

    policy = request_policy(request)

    assert policy.denied
    assert not policy.admin


def test_no_key_request_policy_rejects_a_removed_key() -> None:
    request = SimpleNamespace(
        headers={"X-Secret-Key": "old"},
        app={
            "config": {"no_key": True, "users": {"kept": {}}},
            "server_runtime": SimpleNamespace(raw_serve={"users": {"old": {}}}),
        },
    )

    policy = request_policy(request)

    assert policy.denied
    assert policy.services == []


def test_removing_a_key_after_two_cache_moves_keeps_a_readded_key_across_every_folder(
    running: tuple[web.Application, Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app, path = running
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    monkeypatch.setattr(config.directories, "cache", a)
    users = {name: {"devices": ["dev"]} for name in ("old", "back", "kept")}
    for name in ("back", "kept"):
        app["config"]["users"][name] = {"devices": ["dev"]}
        config.serve["users"][name] = {"devices": ["dev"]}

    gone_files = [_identity_file(a, "old")]
    back_files = [_identity_file(a, "back")]
    kept_files = [_identity_file(a, "kept")]
    for root in (b, c):
        _write(path, cache=root, users=users)
        assert _reload(app) is True
        gone_files.append(_identity_file(root, "old"))
        back_files.append(_identity_file(root, "back"))
        kept_files.append(_identity_file(root, "kept"))

    errors: list[threading.ExceptHookArgs] = []
    monkeypatch.setattr(threading, "excepthook", errors.append)
    running_before = set(threading.enumerate())
    with server_runtime._identity_evict_lock:
        _write(path, cache=c, users={"kept": {"devices": ["dev"]}})
        assert _reload(app) is True
        _write(path, cache=c, users={"back": {"devices": ["dev"]}, "kept": {"devices": ["dev"]}})
        assert _reload(app) is True
        spawned = set(threading.enumerate()) - running_before
    for thread in spawned:
        thread.join(5)
        assert not thread.is_alive()

    assert [error.exc_value for error in errors] == []
    assert [file for file in gone_files if file.exists()] == []
    assert all(file.exists() for file in back_files)
    assert all(file.exists() for file in kept_files)


def test_removing_a_key_after_moving_back_to_an_earlier_folder_handles_each_folder_once(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app, path = running
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    monkeypatch.setattr(config.directories, "cache", a)
    users = {"old": {"devices": ["dev"]}, "kept": {"devices": ["dev"]}}
    app["config"]["users"]["kept"] = {"devices": ["dev"]}
    config.serve["users"]["kept"] = {"devices": ["dev"]}

    removed = [_identity_file(a, "old")]
    kept = [_identity_file(a, "kept")]
    for root in (b, c, a):
        _write(path, cache=root, users=users)
        assert _reload(app) is True
        if root != a:
            removed.append(_identity_file(root, "old"))
            kept.append(_identity_file(root, "kept"))

    visited: list[Path | None] = []
    real_drop = server_runtime.drop_identity_cache

    def spy_drop(api_keys, *, cache_root=None):  # type: ignore[no-untyped-def]
        visited.append(cache_root)
        real_drop(api_keys, cache_root=cache_root)

    monkeypatch.setattr(server_runtime, "drop_identity_cache", spy_drop)
    _write(path, cache=a, users={"kept": {"devices": ["dev"]}})
    assert run_evicting(lambda: _reload(app)) == []

    assert [file for file in removed if file.exists()] == []
    assert all(file.exists() for file in kept)
    assert len(visited) == len(set(visited))
    assert set(visited) == {a, b, c}


@needs_permissions
@pytest.mark.parametrize(
    ("moves", "unreadable"),
    [
        (("b", "c"), "a"),
        (("b", "c"), "a/_identity"),
        (("b", "c"), "b"),
        (("b", "c"), "c"),
        (("b", "a"), "a"),
    ],
)
def test_unreadable_earlier_cache_folder_warns_once_and_does_not_stop_other_folders(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    moves: tuple[str, ...],
    unreadable: str,
) -> None:
    app, path = running
    a = tmp_path / "a"
    monkeypatch.setattr(config.directories, "cache", a)
    users = {"old": {"devices": ["dev"]}, "kept": {"devices": ["dev"]}}
    app["config"]["users"]["kept"] = {"devices": ["dev"]}
    config.serve["users"]["kept"] = {"devices": ["dev"]}

    roots: list[Path] = [a]
    for name in moves:
        root = tmp_path / name
        _write(path, cache=root, users=users)
        assert _reload(app) is True
        if root not in roots:
            roots.append(root)
    removed = [_identity_file(root, "old") for root in roots]
    kept = [_identity_file(root, "kept") for root in roots]
    blocked = tmp_path / unreadable

    blocked.chmod(0)
    try:
        _write(path, cache=tmp_path / moves[-1], users={"kept": {"devices": ["dev"]}})
        warnings = run_evicting(lambda: _reload(app))
    finally:
        blocked.chmod(0o700)

    assert [file for file in removed if file.exists()] == [file for file in removed if file.is_relative_to(blocked)]
    assert all(file.exists() for file in kept)
    assert len(warnings) == 1
    assert str(blocked) in warnings[0]
    assert "Permission denied" in warnings[0]
    warning_without_tmp = warnings[0].replace(str(tmp_path), "")
    assert "old" not in warning_without_tmp and "987654321" not in warning_without_tmp


def test_folders_used_before_a_new_server_started_are_not_touched(
    running: tuple[web.Application, Path],
    run_evicting: Callable[[Callable[[], bool]], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    app, path = running
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    monkeypatch.setattr(config.directories, "cache", a)
    users = {"old": {"devices": ["dev"]}, "kept": {"devices": ["dev"]}}
    app["config"]["users"]["kept"] = {"devices": ["dev"]}
    config.serve["users"]["kept"] = {"devices": ["dev"]}

    before_restart = _identity_file(a, "old")
    _write(path, cache=b, users=users)
    assert _reload(app) is True

    restarted_app = web.Application()
    restarted_app["config"] = {
        "users": {"old": {"devices": ["dev"]}, "kept": {"devices": ["dev"]}, "api": {"devices": ["dev"]}},
        "devices": {},
    }
    b_file = _identity_file(b, "old")
    _write(path, cache=c, users=users)
    assert _reload(restarted_app) is True
    c_file = _identity_file(c, "old")

    _write(path, cache=c, users={"kept": {"devices": ["dev"]}})
    assert run_evicting(lambda: _reload(restarted_app)) == []
    assert before_restart.exists()
    assert not b_file.exists()
    assert not c_file.exists()


def test_reload_with_a_limit_changes_the_job_share_only(running: tuple[web.Application, Path]) -> None:
    app, path = running
    _write(path, users={"old": {"devices": ["dev"]}}, global_speed_limit="6M")

    assert _reload(app) is True
    assert DownloadQueueManager(max_concurrent_downloads=2).worker_speed_limit() == 3_000_000
    assert requests_downloader.speed_limiter is None


def test_reload_rejects_invalid_server_accounts_and_keeps_running_config(running: tuple[web.Application, Path]) -> None:
    app, path = running
    _write(path, users={"new": {"devices": ["dev"]}}, server_accounts={"NF": {"ghost": "invalid-region"}})

    assert _reload(app) is False
    assert set(app["config"]["users"]) == {"old", "api"}
    assert config.serve["users"] == {"old": {"devices": ["dev"]}}


def test_parse_refresh_interval_guards_invalid_values(caplog: pytest.LogCaptureFixture) -> None:
    from downstream.downloader.core.server_runtime import parse_refresh_interval

    with caplog.at_level(logging.WARNING, logger=LOG.name):
        assert parse_refresh_interval({"services_refresh_interval": "not-a-number"}, logger=LOG) == 0
        assert parse_refresh_interval({"services_refresh_interval": True}, logger=LOG) == 0
        assert parse_refresh_interval({"services_refresh_interval": -30}, logger=LOG) == 0
        assert parse_refresh_interval({"services_refresh_interval": "120"}, logger=LOG) == 120
    assert "services_refresh_interval" in caplog.text


def test_autoreview_r1_reload_and_runtime_edge_cases(
    running: tuple[web.Application, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression coverage for Candidate 2 autoreview R1 findings (validation, topology, cache move, CWD precedence)."""
    import time

    from downstream.downloader.core.server_runtime import (
        ServerRuntime,
        ServerRuntimeOptions,
        prepare_serve_config,
        resolve_device_paths,
    )

    app, path = running

    # 1. Non-mapping serve, scalar devices, and list global_speed_limit are cleanly rejected without mutating live config.
    orig_serve_snapshot = dict(config.serve)
    path.write_text(yaml.safe_dump({"serve": "not-a-mapping"}), encoding="utf8")
    assert _reload(app) is False
    assert config.serve == orig_serve_snapshot
    assert "devices" not in config.serve  # for_existing_app must not mutate live config.serve before validation

    _write(path, devices="dev.wvd")
    assert _reload(app) is False
    assert config.serve == orig_serve_snapshot

    _write(path, global_speed_limit=[1, 2])
    assert _reload(app) is False
    assert config.serve == orig_serve_snapshot

    # 2. --no-key preserves configured serve.users CDM device grants (only omits api_secret default entry).
    no_key_prepared = prepare_serve_config(
        {"api_secret": "master", "users": {"client-key": {"username": "c", "devices": ["dev"]}}},
        app_config=config,
        no_key=True,
        serve_widevine=True,
        serve_playready=False,
    )
    assert "client-key" in no_key_prepared.serve_config["users"]
    assert "master" not in no_key_prepared.serve_config["users"]

    # 3. Relative device path resolves against WVDs folder before CWD so a CWD file cannot shadow it.
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    cwd_decoy = cwd_dir / "dev.wvd"
    cwd_decoy.write_bytes(b"decoy")
    monkeypatch.chdir(cwd_dir)
    resolved = resolve_device_paths(None, ["dev.wvd"], tmp_path / "wvds", "*.wvd", allow_cwd_fallback=True)
    assert resolved == [tmp_path / "wvds" / "dev.wvd"]

    # 4. --remote-only CLI override permits SIGHUP reload when YAML omits remote_only.
    cli_remote_app = web.Application()
    cli_remote_runtime = ServerRuntime(
        ServerRuntimeOptions(
            no_key=False,
            require_api_secret=True,
            remote_only=True,
            serve_widevine=False,
            serve_playready=False,
            enable_dashboard=False,
        ),
        strict_startup=False,
    )
    cli_remote_app["config"] = cli_remote_runtime.serve_config
    cli_remote_runtime.attach(cli_remote_app, widevine_mounted=False, playready_mounted=False, dashboard_mounted=False)
    _write(path, users={"reloaded-key": {"devices": []}})
    assert cli_remote_runtime.reload_from_path(path).applied is True
    assert "reloaded-key" in cli_remote_app["config"]["users"]

    # 5. --cdm-only with positive services_refresh_interval and git service repo does not falsely demand restart.
    monkeypatch.setattr(config, "serve", {"api_secret": "api", "services_refresh_interval": 300})
    cdm_only_app = web.Application()
    cdm_only_runtime = ServerRuntime(
        ServerRuntimeOptions(
            no_key=False,
            require_api_secret=True,
            validate_server_accounts=False,
            cdm_only=True,
            serve_widevine=True,
            serve_playready=False,
            enable_dashboard=False,
        ),
        strict_startup=False,
    )
    cdm_only_app["config"] = cdm_only_runtime.serve_config
    cdm_only_runtime.attach(cdm_only_app, widevine_mounted=True, playready_mounted=False, dashboard_mounted=False)
    path.write_text(
        yaml.safe_dump(
            {
                "directories": {
                    "wvds": str(tmp_path / "wvds"),
                    "prds": str(tmp_path / "prds"),
                    "services": ["https://github.com/example/downstream-services.git"],
                },
                "serve": {"api_secret": "api", "services_refresh_interval": 300, "users": {"k2": {"devices": ["dev"]}}},
            }
        ),
        encoding="utf8",
    )
    assert cdm_only_runtime.reload_from_path(path).applied is True

    # 6. Rotating a key while moving directories.cache evicts the revoked key from the OLD cache root.
    old_cache = tmp_path / "old_cache"
    new_cache = tmp_path / "new_cache"
    monkeypatch.setattr(config.directories, "cache", old_cache)
    revoked_dir = old_cache / "_identity" / key_namespace("k2")
    revoked_dir.mkdir(parents=True)
    (revoked_dir / "state.txt").write_text("stale", encoding="utf8")
    path.write_text(
        yaml.safe_dump(
            {
                "directories": {
                    "cache": str(new_cache),
                    "wvds": str(tmp_path / "wvds"),
                    "prds": str(tmp_path / "prds"),
                },
                "serve": {"api_secret": "api", "services_refresh_interval": 300, "users": {}},
            }
        ),
        encoding="utf8",
    )
    assert cdm_only_runtime.reload_from_path(path).applied is True
    deadline = time.monotonic() + 5.0
    while revoked_dir.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not revoked_dir.exists(), "Revoked key identity cache in old cache dir was not evicted"

    # 7. Explicit serve_cfg override is preserved across disk reload while still validating disk YAML.
    explicit_runtime = ServerRuntime(
        ServerRuntimeOptions(
            explicit_serve_cfg={"api_secret": "pinned-secret"},
            serve_widevine=False,
            serve_playready=False,
        ),
        strict_startup=False,
    )
    path.write_text(
        yaml.safe_dump({"serve": {"api_secret": "disk-secret", "users": {"disk-u": {"username": "d"}}}}),
        encoding="utf8",
    )
    assert explicit_runtime.reload_from_path(path).applied is True
    assert set(explicit_runtime.serve_config["users"]) == {"pinned-secret"}
    path.write_text(yaml.safe_dump({"serve": {"tiers": ["invalid"]}}), encoding="utf8")
    assert explicit_runtime.reload_from_path(path).applied is False

    # 8. Falsy non-mapping serve values ([], false, 0) are rejected cleanly by Config.from_yaml.
    for bad_serve in ([], False, 0):
        path.write_text(yaml.safe_dump({"serve": bad_serve}), encoding="utf8")
        assert _reload(app) is False

    # 9. List-valued user tier and non-list device grants are rejected cleanly without TypeError.
    _write(path, users={"bad-tier-key": {"username": "u", "tier": ["gold"]}})
    assert _reload(app) is False
    _write(path, users={"bad-dev-key": {"username": "u", "devices": "dev"}})
    assert _reload(app) is False

    # 10. --remote-only CLI override detects later YAML remote_only toggles while allowing omitted YAML remote_only.
    _write(path, remote_only=True, users={"reloaded-key": {"devices": []}})
    toggle_outcome = cli_remote_runtime.reload_from_path(path)
    assert toggle_outcome.applied is False
    assert "serve.remote_only" in toggle_outcome.restart_required

    # 11. Explicit serve_cfg override rediscovers devices cleanly after an auto-discovered WVD is removed.
    wvd_ephemeral_dir = tmp_path / "ephemeral_wvds"
    wvd_ephemeral_dir.mkdir()
    ephemeral_wvd = wvd_ephemeral_dir / "temp_dev.wvd"
    ephemeral_wvd.write_bytes(b"x")
    monkeypatch.setattr(config.directories, "wvds", wvd_ephemeral_dir)
    ephemeral_runtime = ServerRuntime(
        ServerRuntimeOptions(
            explicit_serve_cfg={"api_secret": "ephemeral-secret"},
            serve_widevine=True,
            serve_playready=False,
        ),
        strict_startup=False,
    )
    ephemeral_wvd.unlink()
    path.write_text(
        yaml.safe_dump(
            {
                "directories": {"wvds": str(wvd_ephemeral_dir), "prds": str(tmp_path / "prds")},
                "serve": {"api_secret": "disk-secret"},
            }
        ),
        encoding="utf8",
    )
    assert ephemeral_runtime.reload_from_path(path).applied is True
    assert ephemeral_runtime.prepared.wvd_devices == ()

    # 12. Removing the last PlayReady device succeeds on unified server (restart_on_last_playready_removed=False)
    #     and requires restart on standalone CLI (restart_on_last_playready_removed=True).
    prd_toggle_dir = tmp_path / "prd_toggle"
    prd_toggle_dir.mkdir()
    prd_file = prd_toggle_dir / "only.prd"
    prd_file.write_bytes(b"p")
    monkeypatch.setattr(config.directories, "prds", prd_toggle_dir)
    monkeypatch.setattr(config, "serve", {"api_secret": "api"})
    unified_pr_rt = ServerRuntime(
        ServerRuntimeOptions(serve_widevine=False, serve_playready=True, restart_on_last_playready_removed=False),
        strict_startup=False,
    )
    standalone_pr_rt = ServerRuntime(
        ServerRuntimeOptions(serve_widevine=False, serve_playready=True, restart_on_last_playready_removed=True),
        strict_startup=False,
    )
    prd_file.unlink()
    path.write_text(
        yaml.safe_dump(
            {
                "directories": {"wvds": str(wvd_ephemeral_dir), "prds": str(prd_toggle_dir)},
                "serve": {"api_secret": "api"},
            }
        ),
        encoding="utf8",
    )
    assert unified_pr_rt.reload_from_path(path).applied is True
    cli_pr_outcome = standalone_pr_rt.reload_from_path(path)
    assert cli_pr_outcome.applied is False
    assert any("playready" in reason.lower() for reason in cli_pr_outcome.restart_required)

    # 13. Null user entry is rejected as non-mapping, and unified reload skips missing listed PlayReady file.
    _write(path, users={"null-key": None})
    assert _reload(app) is False
    path.write_text(
        yaml.safe_dump(
            {
                "directories": {"wvds": str(wvd_ephemeral_dir), "prds": str(prd_toggle_dir)},
                "serve": {"api_secret": "api", "playready_devices": [str(prd_file)]},
            }
        ),
        encoding="utf8",
    )
    assert unified_pr_rt.reload_from_path(path).applied is True

    # 14. Symlinked device alias preserves distinct stems, and a discovered same-name alias cannot shadow configured device.
    alias_dir = tmp_path / "alias_wvds"
    selected_dir = tmp_path / "selected_wvds"
    alias_dir.mkdir()
    selected_dir.mkdir()
    main_wvd = alias_dir / "main.wvd"
    main_wvd.write_bytes(b"wvd-main")
    alias_wvd = alias_dir / "alias.wvd"
    alias_wvd.symlink_to(main_wvd)
    selected_shared = selected_dir / "shared.wvd"
    selected_shared.write_bytes(b"wvd-selected")
    discovered_shadow = alias_dir / "shared.wvd"
    discovered_shadow.symlink_to(main_wvd)
    resolved_aliases = resolve_device_paths(None, [str(selected_shared), str(main_wvd)], alias_dir, "*.wvd")
    assert [p.stem for p in resolved_aliases] == ["shared", "main", "alias"]
    assert {p.stem: p for p in resolved_aliases}["shared"] == selected_shared

    # 15. Non-list string device grant in non-strict fallback is coerced to [] (never passed as str to pywidevine).
    sanitized = prepare_serve_config(
        {
            "api_secret": "master",
            "users": {"u1": {"username": "u1", "devices": "chrome_l3", "playready_devices": "pr"}},
        },
        app_config=config,
        validate=False,
        serve_widevine=True,
        serve_playready=True,
    )
    assert sanitized.serve_config["users"]["u1"]["devices"] == []
    assert sanitized.serve_config["users"]["u1"]["playready_devices"] == []

    # 16. Empty explicit serve_cfg override does not fall back to global config.serve in job_admission or server_account_for.
    from downstream.downloader.core.api import auth_policy, job_admission
    from downstream.downloader.core.api.errors import APIError
    from downstream.downloader.core.api.key_policy import KeyPolicy

    monkeypatch.setattr(
        config,
        "serve",
        {"cdm_overrides": True, "allow_job_credentials": True, "server_accounts": {"NF": True}},
    )
    empty_policy = KeyPolicy.of("k", serve={})
    assert auth_policy.server_account_for(empty_policy, "NF") is False
    with pytest.raises(APIError, match="Per-request credentials"):
        job_admission.enforce_download_gates({"service": "NF", "credential": "u:p"}, empty_policy)
    with pytest.raises(APIError, match="requested CDM"):
        job_admission.enforce_download_gates({"service": "NF", "cdm": "custom"}, empty_policy)

    # 17. CLI --cdm-only with YAML remote_only: true preserves remote session routes instead of dropping them.
    from click.testing import CliRunner

    captured_cdm_remote: dict[str, web.Application] = {}
    monkeypatch.setattr(web, "run_app", lambda a, **kw: captured_cdm_remote.update(app=a))
    monkeypatch.setattr(config, "serve", {"api_secret": "master", "remote_only": True})
    cli_res = CliRunner().invoke(serve_cmd.serve, ["--cdm-only"])
    assert cli_res.exit_code == 0, cli_res.output
    route_paths = {r.canonical for r in captured_cdm_remote["app"].router.resources()}
    assert "/api/session/create" in route_paths


@pytest.mark.parametrize(
    ("tiers", "tier", "problem"),
    [
        ({"gold": {"rate_limit": 5}}, 5, "serve.users.u.tier must be a string"),
        ("gold", "gold", "serve.tiers must be a mapping"),
        ({"gold": "fast"}, "gold", "serve.tiers.gold must be a mapping"),
    ],
)
def test_unvalidated_serve_refuses_a_key_with_a_malformed_tier(
    tiers: object, tier: object, problem: str, caplog: pytest.LogCaptureFixture
) -> None:
    """#89: the unified startup fallback and live sync refuse such a key rather than serve it with no limit."""
    from downstream.downloader.core.server_runtime import prepare_serve_config

    prepared = prepare_serve_config(
        {"tiers": tiers, "users": {"bad-key": {"username": "u", "tier": tier}, "ok-key": {"username": "ok"}}},
        app_config=config,
        validate=False,
        serve_widevine=False,
        serve_playready=False,
    )
    assert set(prepared.serve_config["users"]) == {"ok-key"}
    assert problem in caplog.text


async def test_sighup_reload_runs_off_event_loop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import signal
    import threading

    from downstream.downloader.core.server_runtime import ServerRuntime

    if not hasattr(signal, "SIGHUP"):
        pytest.skip("SIGHUP unavailable on this platform")

    app = web.Application()
    runtime = ServerRuntime.for_existing_app(app, no_key=False, serve_widevine=False, serve_playready=False)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    registered: dict[int, object] = {}

    def fake_add_signal_handler(sig: int, callback: object, *args: object) -> None:
        registered[sig] = callback

    monkeypatch.setattr(loop, "add_signal_handler", fake_add_signal_handler)
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: registered.pop(sig, None) is not None)

    done = asyncio.Event()
    reload_threads: list[int] = []

    def spy_reload(*, logger: object = None) -> object:
        reload_threads.append(threading.get_ident())
        loop.call_soon_threadsafe(done.set)
        return None

    monkeypatch.setattr(runtime, "reload_from_path", spy_reload)
    runtime.install_sighup_reload(app, logger=LOG)
    app.freeze()
    await app.startup()
    try:
        callback = registered[signal.SIGHUP]
        assert callable(callback)
        callback()
        await asyncio.wait_for(done.wait(), timeout=5.0)
    finally:
        await app.shutdown()
        await app.cleanup()

    assert reload_threads and loop_thread not in reload_threads


async def test_sighup_reload_coalesces_and_shutdown_waits_without_abandoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal
    import threading

    from downstream.downloader.core.server_runtime import ServerRuntime

    if not hasattr(signal, "SIGHUP"):
        pytest.skip("SIGHUP unavailable on this platform")

    app = web.Application()
    runtime = ServerRuntime.for_existing_app(app, no_key=False, serve_widevine=False, serve_playready=False)
    loop = asyncio.get_running_loop()
    registered: dict[int, object] = {}

    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, cb, *a: registered.__setitem__(sig, cb))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: registered.pop(sig, None) is not None)

    started = threading.Event()
    release = threading.Event()
    calls = 0

    def blocking_reload(*, logger: object = None) -> object:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return None

    monkeypatch.setattr(runtime, "reload_from_path", blocking_reload)
    runtime.install_sighup_reload(app, logger=LOG)
    app.freeze()
    await app.startup()
    callback = registered[signal.SIGHUP]
    assert callable(callback)
    callback()
    await asyncio.to_thread(started.wait, 5.0)
    # Trigger a second SIGHUP while the first is in flight, then shut down and cancel shutdown mid-wait:
    # cancellation must propagate only after the active reload finishes.
    callback()
    shutdown_task = asyncio.create_task(app.shutdown())
    await asyncio.sleep(0.05)
    assert signal.SIGHUP not in registered
    assert not shutdown_task.done()
    shutdown_task.cancel()
    await asyncio.sleep(0.05)
    assert not shutdown_task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(shutdown_task, timeout=5.0)
    await app.cleanup()
    assert calls == 1
