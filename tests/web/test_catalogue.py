import asyncio
import threading
from contextlib import asynccontextmanager

import pytest
from aiohttp import web

from downstream.web import artwork, catalogue
from downstream.web.state_db import StateDB


@pytest.fixture
def db(tmp_path):
    database = StateDB(tmp_path / "state.db")
    yield database
    database.close()


async def test_warm_read_during_refresh_restart_failure_and_removal(db, tmp_path):
    started = threading.Event()
    release = threading.Event()
    calls = []
    art = artwork.Artwork(tmp_path)
    original = {"art": {}, "titles": ["One"]}
    empty = {"art": {}, "titles": []}

    def fetch():
        calls.append(True)
        if len(calls) == 1:
            return original
        started.set()
        assert release.wait(5)
        if len(calls) == 2:
            raise OSError("upstream down")
        return empty

    shelf = catalogue.Shelf(db, "tv", lambda: "one", fetch, art)
    assert await asyncio.gather(shelf.read(), shelf.read()) == [original, original]
    assert len(calls) == 1
    db.close()
    shelf = catalogue.Shelf(db, "tv", lambda: "one", fetch, art)
    assert await shelf.read() == original
    refreshing = asyncio.create_task(shelf.read(refresh=True))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert await asyncio.wait_for(shelf.read(), 1) == original
    finally:
        release.set()
    with pytest.raises(OSError):
        await refreshing
    assert await shelf.read() == original
    assert await shelf.read(refresh=True) == empty
    assert await shelf.read() == empty
    assert len(calls) == 3


async def test_cached_read_uses_only_the_matching_local_catalogue_during_sync(db, tmp_path):
    source = ["one"]
    shelf = catalogue.Shelf(db, "tv", lambda: source[0], lambda: pytest.fail("live fetch"), artwork.Artwork(tmp_path))
    original = {"art": {}, "titles": ["One"]}
    assert await shelf.read_cached() is None
    db.set_cache_entry("catalogue.v1", "tv", {"source": "one", "data": original})
    async with shelf.lock:
        assert await asyncio.wait_for(shelf.read_cached("one"), 1) == original
        assert await shelf.read_cached("two") is None
        source[0] = "two"
        assert await shelf.read_cached() is None
        assert await shelf.read_cached("one") is None


async def test_cached_read_rechecks_source_after_saved_lookup(db, tmp_path, monkeypatch):
    source = "one"
    shelf = catalogue.Shelf(db, "tv", lambda: source, lambda: pytest.fail("live fetch"), artwork.Artwork(tmp_path))
    db.set_cache_entry("catalogue.v1", "tv", {"source": source, "data": {"art": {}, "titles": ["One"]}})
    read = db.get_cache_entry

    def repoint(*args):
        nonlocal source
        saved = read(*args)
        source = "two"
        return saved

    monkeypatch.setattr(db, "get_cache_entry", repoint)
    async with shelf.lock:
        assert await shelf.read_cached("one") is None
    assert source == "two"


async def test_repoint_during_fetch_does_not_publish_old_library(db, tmp_path):
    source = ["one"]

    def load():
        old = source[0]
        source[0] = "two"
        return {"art": {}, "titles": [old]}

    shelf = catalogue.Shelf(db, "movies", lambda: source[0], load, artwork.Artwork(tmp_path))
    with pytest.raises(web.HTTPServiceUnavailable):
        await shelf.read()
    assert await shelf.read() == {"art": {}, "titles": ["two"]}
    source[0] = ""
    assert await shelf.read() is None


async def test_artwork_survives_restart_and_reclaims_removed_titles(tmp_path):
    cache = artwork.Artwork(tmp_path)
    sources = {}
    key = artwork.local_url("https://image.tmdb.org/t/p/original/a.jpg", sources).split("/")[-1]
    data = b"\xff\xd8\xfftest"
    (tmp_path / key).write_bytes(data)
    cache.scan()
    cache.publish("tv", sources)
    assert (await cache.serve(key)).body == data
    cache.publish("tv", {})
    await cache.prune()
    assert not (tmp_path / key).exists()
    with pytest.raises(web.HTTPNotFound):
        await cache.serve(key)


@pytest.mark.parametrize(
    "url", ["https://example.com/a.jpg", "http://image.tmdb.org/a", "https://image.tmdb.org/a?key=value"]
)
def test_only_known_public_artwork_is_mirrored(url):
    sources = {}
    assert artwork.local_url(url, sources) is None
    assert not sources


async def test_background_refresh_publishes_changes_without_a_browse(db, tmp_path, monkeypatch):
    monkeypatch.setattr(catalogue, "SYNC_SECONDS", 0.02)
    monkeypatch.setattr(catalogue, "STARTUP_DELAY", 0)
    titles = ["Original"]
    synced = asyncio.Event()
    loop = asyncio.get_running_loop()

    def load():
        loop.call_soon_threadsafe(synced.set)
        return {"art": {}, "titles": list(titles)}

    shelf = catalogue.Shelf(db, "tv", lambda: "one", load, artwork.Artwork(tmp_path))
    task = asyncio.create_task(shelf.sync())
    try:
        await asyncio.wait_for(synced.wait(), 2)
        titles[:] = ["Replacement"]
        synced.clear()
        await asyncio.wait_for(synced.wait(), 2)
        async with shelf.lock:
            assert db.get_cache_entry("catalogue.v1", "tv")["data"]["titles"] == titles
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_download_limits_bytes_and_rejects_redirects_and_non_images(monkeypatch):
    import aiohttp
    from aiohttp.test_utils import TestServer

    monkeypatch.setattr(artwork, "MAX_IMAGE", 64)
    app = web.Application()
    png = b"\x89PNG\r\n\x1a\n" + bytes(12)

    async def content(request):
        match request.match_info["name"]:
            case "redirect":
                raise web.HTTPFound("/png")
            case "large":
                return web.Response(body=png * 4)
            case "html":
                return web.Response(body=b"<html>invalid</html>")
            case _:
                return web.Response(body=png)

    app.router.add_get("/{name}", content)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        assert await artwork.download(session, server.make_url("/png")) == png
        for name in ("redirect", "large", "html"):
            assert await artwork.download(session, server.make_url("/" + name)) is None


async def test_repoint_warm_shelf_discards_previous_library(db, tmp_path):
    source = "one"
    shelf = catalogue.Shelf(
        db, "tv", lambda: source, lambda: {"art": {}, "titles": [source]}, artwork.Artwork(tmp_path)
    )
    assert (await shelf.read())["titles"] == ["one"]
    source = "two"
    assert (await shelf.read())["titles"] == ["two"]


async def test_failed_import_refresh_can_be_signalled_again(db, tmp_path):
    marker = 0
    calls = 0
    failed = asyncio.Event()
    recovered = asyncio.Event()
    loop = asyncio.get_running_loop()

    def fetch():
        nonlocal calls
        calls += 1
        if calls == 2:
            loop.call_soon_threadsafe(failed.set)
            raise OSError
        if calls == 3:
            loop.call_soon_threadsafe(recovered.set)
        return {"art": {}}

    shelf = catalogue.Shelf(db, "movies", lambda: "one", fetch, artwork.Artwork(tmp_path), lambda: marker)
    await shelf.read()
    marker = 1
    assert await shelf.import_marker() == 0
    task = asyncio.create_task(shelf.sync())
    try:
        await asyncio.wait_for(failed.wait(), 2)
        async with shelf.lock:
            assert await shelf.import_marker() == 0
        await asyncio.wait_for(recovered.wait(), 2)
        async with shelf.lock:
            assert await shelf.import_marker() == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_republish_while_pruning_does_not_leave_broken_artwork(db, tmp_path, monkeypatch):
    cache = artwork.Artwork(tmp_path)
    sources = {}
    key = artwork.local_url("https://image.tmdb.org/t/p/w780/new.jpg", sources).split("/")[-1]
    path = tmp_path / key
    path.write_bytes(b"\xff\xd8\xfftest")
    cache.scan()
    started, release = threading.Event(), threading.Event()
    unlink = type(path).unlink

    def pause(self, **kwargs):
        started.set()
        assert release.wait(5)
        unlink(self, **kwargs)

    monkeypatch.setattr(type(path), "unlink", pause)
    pruning = asyncio.create_task(cache.prune())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        shelf = catalogue.Shelf(db, "movies", lambda: "one", lambda: {"art": sources}, cache)
        publishing = asyncio.create_task(shelf.read())
        await asyncio.wait({publishing}, timeout=0.1)
    finally:
        release.set()
        await pruning
    await publishing
    assert key in cache.pending or path.exists()


@pytest.mark.parametrize("other_library", [False, True])
async def test_first_movie_read_without_a_matching_snapshot_keeps_the_live_marker(db, tmp_path, other_library):
    if other_library:
        db.set_cache_entry("catalogue.v1", "movies", {"source": "old", "data": {"art": {}, "movies": ["Old"]}})
    library = {"art": {}, "movies": ["New"]}
    shelf = catalogue.Shelf(db, "movies", lambda: "one", lambda: library, artwork.Artwork(tmp_path), lambda: 9)

    before = await shelf.import_marker()
    assert await shelf.read() == library
    assert before == shelf.published == await shelf.import_marker() == 9


@pytest.mark.parametrize(
    "saved",
    [
        ["invalid"],
        {"data": {"art": {}, "movies": []}},
        {"source": "one", "data": {}},
        {"source": "one", "data": {"art": {}}},
    ],
)
async def test_malformed_movie_snapshot_is_a_cache_miss(db, tmp_path, saved):
    db.set_cache_entry("catalogue.v1", "movies", saved)
    library = {"art": {}, "movies": ["Fresh"]}
    shelf = catalogue.Shelf(db, "movies", lambda: "one", lambda: library, artwork.Artwork(tmp_path), lambda: 9)

    assert await shelf.import_marker() == 9
    assert await shelf.read(cached_only=True) is None
    assert await shelf.read() == library
    assert await shelf.import_marker() == 9


async def test_unreadable_movie_cache_does_not_block_startup_or_browsing(db, tmp_path, monkeypatch):
    readers = []

    def unreadable(store, name):
        readers.append(threading.current_thread())
        raise OSError("cache unavailable")

    monkeypatch.setattr(db, "get_cache_entry", unreadable)
    library = {"art": {}, "movies": ["Fresh"]}
    shelf = catalogue.Shelf(db, "movies", lambda: "one", lambda: library, artwork.Artwork(tmp_path), lambda: 9)
    assert not readers
    assert await asyncio.gather(shelf.import_marker(), shelf.read()) == [9, library]
    assert await shelf.import_marker() == 9
    assert len(readers) == 1 and readers[0] is not threading.current_thread()


async def test_movie_read_retries_a_failed_saved_lookup(db, tmp_path, monkeypatch):
    def fail(store, name):
        raise RuntimeError("lookup failed")

    saved = {"art": {}, "movies": ["Saved"]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": "one", "data": saved})
    shelf = catalogue.Shelf(
        db, "movies", lambda: "one", lambda: pytest.fail("live read"), artwork.Artwork(tmp_path), lambda: 9
    )
    with monkeypatch.context() as patch:
        patch.setattr(db, "get_cache_entry", fail)
        with pytest.raises(RuntimeError, match="lookup failed"):
            await shelf.import_marker()

    assert await shelf.read() == saved
    assert await shelf.import_marker() == 8


async def test_cancelling_a_marker_reader_keeps_the_shared_movie_lookup(db, tmp_path, monkeypatch):
    reading, release = threading.Event(), threading.Event()
    saved = {"art": {}, "movies": ["Saved"]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": "one", "data": saved})
    get_entry = db.get_cache_entry

    def slow_lookup(store, name):
        assert not reading.is_set(), "duplicate cache lookup"
        snapshot = get_entry(store, name)
        reading.set()
        assert release.wait(5)
        return snapshot

    monkeypatch.setattr(db, "get_cache_entry", slow_lookup)
    shelf = catalogue.Shelf(
        db, "movies", lambda: "one", lambda: pytest.fail("live read"), artwork.Artwork(tmp_path), lambda: 9
    )
    reader = asyncio.create_task(shelf.import_marker())
    try:
        assert await asyncio.to_thread(reading.wait, 2)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
    finally:
        release.set()
    assert await shelf.read() == saved
    assert await shelf.import_marker() == 8


async def test_cache_only_miss_does_not_hide_a_later_saved_library(db, tmp_path):
    shelf = catalogue.Shelf(
        db, "movies", lambda: "one", lambda: pytest.fail("live read"), artwork.Artwork(tmp_path), lambda: 9
    )
    assert await shelf.read(cached_only=True) is None

    saved = {"art": {}, "movies": ["Saved"]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": "one", "data": saved})
    assert await shelf.read() == saved
    assert await shelf.import_marker() == 8


@pytest.mark.parametrize("initial, active", [("one", "two"), ("two", "one"), ("", "one")])
async def test_first_movie_marker_follows_the_connection_that_is_read(db, tmp_path, initial, active):
    saved = {"art": {}, "movies": ["Saved"]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": "one", "data": saved})
    fresh = {"art": {}, "movies": ["Fresh"]}
    source = initial
    shelf = catalogue.Shelf(db, "movies", lambda: source, lambda: fresh, artwork.Artwork(tmp_path), lambda: 9)
    assert await shelf.import_marker() == (8 if initial == "one" else 9)
    source = active
    before = await shelf.import_marker()
    assert await shelf.read() == (saved if active == "one" else fresh)
    assert before == shelf.published == await shelf.import_marker() == (8 if active == "one" else 9)
    assert await shelf.read(refresh=True) == fresh
    assert await shelf.import_marker() == 9


async def test_connection_changes_while_the_stream_checks_the_movie_cache(db, tmp_path, monkeypatch):
    source = "one"

    def read_cache(store, name):
        nonlocal source
        source = "two"
        return {"source": "one", "data": {"art": {}, "movies": ["Old"]}}

    monkeypatch.setattr(db, "get_cache_entry", read_cache)
    fresh = {"art": {}, "movies": ["Fresh"]}
    shelf = catalogue.Shelf(db, "movies", lambda: source, lambda: fresh, artwork.Artwork(tmp_path), lambda: 9)
    assert await shelf.import_marker() == 9
    assert await shelf.read() == fresh
    assert await shelf.import_marker() == 9


@pytest.mark.parametrize("saved, expected", [(False, 9), (True, 8)])
async def test_movie_marker_is_stable_across_publication(db, tmp_path, saved, expected):
    library = {"art": {}, "movies": ["Movie"]}
    if saved:
        db.set_cache_entry("catalogue.v1", "movies", {"source": "one", "data": library})

    def fetch():
        assert not saved
        return library

    art = artwork.Artwork(tmp_path)
    shelf = catalogue.Shelf(db, "movies", lambda: "one", fetch, art, lambda: 9)
    markers = []

    @asynccontextmanager
    async def publication():
        markers.append(await shelf.import_marker())
        yield
        markers.append(await shelf.import_marker())

    art.publication_lock = publication()
    assert await shelf.read() == library
    assert markers == [expected, expected]


async def test_a_slow_cache_lookup_cannot_restore_a_superseded_movie_list(db, tmp_path, monkeypatch):
    refreshing, reading, release = threading.Event(), threading.Event(), threading.Event()
    source = "one"
    old = {"art": {}, "movies": ["Old"]}
    new = {"art": {}, "movies": ["New"]}
    libraries = iter([old, new])

    def fetch():
        library = next(libraries)
        if library is new:
            refreshing.set()
            assert reading.wait(5)
        return library

    shelf = catalogue.Shelf(db, "movies", lambda: source, fetch, artwork.Artwork(tmp_path), lambda: 9)
    assert await shelf.read() == old
    get_entry = db.get_cache_entry

    def slow_lookup(store, name):
        snapshot = get_entry(store, name)
        reading.set()
        assert release.wait(5)
        return snapshot

    monkeypatch.setattr(db, "get_cache_entry", slow_lookup)
    refresh = asyncio.create_task(shelf.read(refresh=True))
    assert await asyncio.to_thread(refreshing.wait, 2)
    source = ""
    assert await shelf.read() is None
    source = "one"
    live = asyncio.create_task(shelf.import_marker())
    try:
        assert await refresh == new
    finally:
        release.set()
    assert await live == 9

    source = ""
    assert await shelf.read() is None
    source = "one"
    assert await shelf.read() == new


async def test_disconnect_and_reconnect_keeps_the_saved_movie_marker_one_behind(db, tmp_path):
    source = "one"
    saved = {"art": {}, "movies": ["Saved"]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": source, "data": saved})
    shelf = catalogue.Shelf(
        db, "movies", lambda: source, lambda: pytest.fail("live read"), artwork.Artwork(tmp_path), lambda: 9
    )
    assert await shelf.read() == saved
    assert shelf.published == await shelf.import_marker() == 8
    source = ""
    assert await shelf.read() is None
    assert shelf.published == await shelf.import_marker() == 9
    source = "one"
    assert await shelf.read() == saved
    assert shelf.published == await shelf.import_marker() == 8


@pytest.mark.parametrize("operation", ["refresh", "monitor"])
@pytest.mark.parametrize("read_while_disconnected", [False, True])
async def test_reconnect_after_a_save_rejected_at_publication(
    db, tmp_path, monkeypatch, operation, read_while_disconnected
):
    source = "one"
    old = {"art": {}, "movies": [{"id": 1, "monitored": True}]}
    new = {"art": {}, "movies": [{"id": 1, "monitored": False}]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": source, "data": old})
    shelf = catalogue.Shelf(db, "movies", lambda: source, lambda: new, artwork.Artwork(tmp_path), lambda: 9)
    assert await shelf.read() == old
    set_entry = db.set_cache_entry

    def save_then_disconnect(store, name, record):
        nonlocal source
        set_entry(store, name, record)
        source = ""

    monkeypatch.setattr(db, "set_cache_entry", save_then_disconnect)
    with pytest.raises(web.HTTPServiceUnavailable):
        if operation == "refresh":
            await shelf.read(refresh=True)
        else:
            await shelf.set_monitored("one", 1, False)
    assert db.get_cache_entry("catalogue.v1", "movies")["data"] == new
    if read_while_disconnected:
        assert await shelf.read() is None
    source = "one"
    assert await shelf.read(cached_only=True) == new
    assert shelf.published == await shelf.import_marker() == 8


async def test_movie_marker_follows_a_changed_connection_before_a_warm_shelf_reloads(db, tmp_path):
    source = "one"
    saved = {"art": {}, "movies": ["Saved"]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": source, "data": saved})
    shelf = catalogue.Shelf(
        db, "movies", lambda: source, lambda: pytest.fail("live read"), artwork.Artwork(tmp_path), lambda: 9
    )
    assert await shelf.read() == saved
    assert await shelf.import_marker() == 8
    source = "two"
    assert await shelf.import_marker() == 9


@pytest.mark.parametrize("live_stream", [False, True])
async def test_import_during_cold_read_wakes_sync(db, tmp_path, live_stream):
    marker = 0
    started, release = threading.Event(), threading.Event()

    def load():
        started.set()
        assert release.wait(5)
        return {"art": {}}

    shelf = catalogue.Shelf(db, "movies", lambda: "one", load, artwork.Artwork(tmp_path), lambda: marker)
    reading = asyncio.create_task(shelf.read())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        marker = 1
        if live_stream:
            assert await shelf.import_marker() == 0  # the in-flight read predates this import
        assert shelf.wake.is_set() == live_stream
    finally:
        release.set()
        await reading
    assert shelf.wake.is_set()
    assert shelf.published == 0


async def test_initial_sync_only_announces_an_import_once_the_movie_list_is_ready(db, tmp_path):
    marker = 0
    started, release = threading.Event(), threading.Event()

    def fetch():
        started.set()
        assert release.wait(5)
        return {"art": {}, "movies": ["Imported"]}

    shelf = catalogue.Shelf(db, "movies", lambda: "one", fetch, artwork.Artwork(tmp_path), lambda: marker)
    marker = 1
    assert await shelf.import_marker() == 0
    task = asyncio.create_task(shelf.sync())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert await shelf.import_marker() == 0
        release.set()
        assert (await shelf.read())["movies"] == ["Imported"]
        assert await shelf.import_marker() == 1
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_first_read_after_a_restart_is_told_though_no_import_ended_since(db, tmp_path):
    library = {"art": {}, "movies": ["downloading"]}
    art = artwork.Artwork(tmp_path)
    await catalogue.Shelf(db, "movies", lambda: "one", lambda: library, art, lambda: 3).read()
    library = {"art": {}, "movies": ["on disk"]}  # its import ended as that process stopped

    shelf = catalogue.Shelf(db, "movies", lambda: "one", lambda: library, art, lambda: 9)
    saved = await shelf.import_marker()
    assert (await shelf.read())["movies"] == ["downloading"]  # saved: what a page that reconnects now is answered
    assert saved == await shelf.import_marker() == shelf.published == 8
    assert (await shelf.read(refresh=True))["movies"] == ["on disk"]
    assert await shelf.import_marker() == shelf.published == 9 != saved
    await shelf.read(refresh=True)
    assert await shelf.import_marker() == 9  # told once


async def test_radarr_down_at_startup_is_not_asked_again_by_every_live_reader(db, tmp_path, monkeypatch):
    monkeypatch.setattr(catalogue, "STARTUP_DELAY", 0)
    asked, failed = [], asyncio.Event()
    loop = asyncio.get_running_loop()

    def fetch():
        asked.append(True)
        loop.call_soon_threadsafe(failed.set)
        raise OSError("connection refused")

    shelf = catalogue.Shelf(db, "movies", lambda: "one", fetch, artwork.Artwork(tmp_path), lambda: 9)
    task = asyncio.create_task(shelf.sync())
    try:
        await asyncio.wait_for(failed.wait(), 2)
        async with shelf.lock:
            pass  # that read is over
        await asyncio.sleep(0)
        await shelf.import_marker()
        assert not shelf.wake.is_set() and len(asked) == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_movie_request_rejects_connection_changed_before_shelf_read(db, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from downstream.web import web as server

    monkeypatch.setattr(server.movies, "radarr_setup", lambda coord: ("old", ""))
    shelf = catalogue.Shelf(
        db,
        "movies",
        lambda: catalogue.fingerprint(("new", "")),
        lambda: {"art": {}, "movies": []},
        artwork.Artwork(tmp_path),
    )
    request = SimpleNamespace(app={catalogue.SHELVES: {"movies": shelf}}, query={})
    monkeypatch.setattr(server.movies, "listing", lambda *args, **kwargs: [])
    with pytest.raises(web.HTTPServiceUnavailable):
        await server.movie_list(request)


async def test_failed_schedule_keeps_custom_airing_but_refreshes_titles(db, tmp_path, monkeypatch):
    import requests

    from downstream.web import web as server

    coord = server._coordinator()
    monkeypatch.setattr(server, "sonarr_series", lambda: [{"tvdbId": 1, "nextAiring": "default"}])
    monkeypatch.setattr(server, "_read_config_readonly", lambda coord: {})
    monkeypatch.setattr(server, "broadcast_next", lambda *args: {1: {"nextAiring": "custom", "nextRelease": "later"}})
    shelf = catalogue.Shelf(db, "tv", lambda: "one", lambda: server._tv_catalogue(coord), artwork.Artwork(tmp_path))
    assert (await shelf.read())["series"][0]["nextAiring"] == "custom"

    def offline(*args):
        raise requests.ConnectionError

    monkeypatch.setattr(server, "broadcast_next", offline)
    monkeypatch.setattr(server, "sonarr_series", lambda: [{"tvdbId": 1, "title": "new", "nextAiring": "default"}])
    row = (await shelf.read(refresh=True))["series"][0]
    assert (row["title"], row["nextAiring"], row["nextRelease"]) == ("new", "custom", "later")
    db.close()
    restored = catalogue.Shelf(db, "tv", lambda: "one", lambda: server._tv_catalogue(coord), artwork.Artwork(tmp_path))
    row = (await restored.read(refresh=True))["series"][0]
    assert (row["title"], row["nextAiring"], row["nextRelease"]) == ("new", "custom", "later")


@pytest.mark.parametrize("restore", [False, True])
async def test_refresh_callback_failure_keeps_catalogue_available(db, tmp_path, caplog, restore):
    data = {"art": {}, "series": [{"title": "One"}]}
    if restore:
        db.set_cache_entry("catalogue.v1", "tv", {"source": "one", "data": data})

    def fetch():
        assert not restore
        return data

    def broken_callback(snapshot):
        raise ValueError("invalid instance")

    marker = 0
    shelf = catalogue.Shelf(db, "tv", lambda: "one", fetch, artwork.Artwork(tmp_path), lambda: marker)
    shelf.on_refresh = broken_callback
    marker = 1
    assert await shelf.read() == data
    assert shelf.published == (-1 if restore else 1)
    assert await shelf.read() == data
    assert "ValueError" in caplog.text


async def test_monitor_change_preserves_the_saved_movie_marker(db, tmp_path):
    saved = {"art": {}, "movies": [{"id": 1, "monitored": True}]}
    db.set_cache_entry("catalogue.v1", "movies", {"source": "one", "data": saved})
    shelf = catalogue.Shelf(
        db, "movies", lambda: "one", lambda: pytest.fail("live read"), artwork.Artwork(tmp_path), lambda: 9
    )
    assert await shelf.read() == saved
    assert shelf.published == 8
    await shelf.set_monitored("one", 1, False)
    assert (await shelf.read())["movies"][0]["monitored"] is False
    assert shelf.published == await shelf.import_marker() == 8


async def test_monitor_change_survives_cache_write_failure_and_retries(db, tmp_path, monkeypatch):
    data = {"art": {}, "movies": [{"id": 1, "monitored": True}]}
    shelf = catalogue.Shelf(db, "movies", lambda: "one", lambda: data, artwork.Artwork(tmp_path))
    await shelf.read()
    with monkeypatch.context() as patch:

        def fail(*args):
            raise OSError("disk full")

        patch.setattr(db, "set_cache_entry", fail)
        await shelf.set_monitored("one", 1, False)
    assert (await shelf.read())["movies"][0]["monitored"] is False
    assert shelf.wake.is_set()
    data["movies"][0]["monitored"] = False
    await shelf.read(refresh=True)
    assert db.get_cache_entry("catalogue.v1", "movies")["data"]["movies"][0]["monitored"] is False


async def test_cached_only_read_does_not_wait_on_locked_cold_refresh(db, tmp_path):
    started, release = threading.Event(), threading.Event()

    def fetch():
        started.set()
        release.wait(timeout=2)
        return {"art": {}, "movies": [{"tmdbId": 603}]}

    shelf = catalogue.Shelf(db, "movies", lambda: "one", fetch, artwork.Artwork(tmp_path))
    refreshing = asyncio.create_task(shelf.read(refresh=True))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert await asyncio.wait_for(shelf.read(cached_only=True), 1) is None
        assert await asyncio.wait_for(shelf.read_cached(), 1) is None
    finally:
        release.set()
    assert await refreshing == {"art": {}, "movies": [{"tmdbId": 603}]}


@pytest.mark.parametrize("monitored", [True, False])
async def test_episode_only_monitor_edit_preserves_series_monitored_flag(db, tmp_path, monitored):
    data = {
        "art": {},
        "series": [{"id": 1, "monitored": monitored}],
        "versions": {"1": "1:v1"},
        "coverage": {"1": True},
        "priority": [],
    }
    shelf = catalogue.Shelf(db, "tv", lambda: "one", lambda: data, artwork.Artwork(tmp_path))
    await shelf.read()
    await shelf.set_monitored("one", 1)
    snapshot = shelf.current["data"]
    assert snapshot["series"][0]["monitored"] is monitored
    assert snapshot["coverage"]["1"] is None
    assert snapshot["priority"] == (["1"] if monitored else [])
