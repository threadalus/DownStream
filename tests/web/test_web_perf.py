"""Regression tests for web backend concurrency, event-loop I/O, and Sonarr/cache performance (#356)."""

import asyncio
import concurrent.futures
import copy
import importlib
import json
import threading
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest


def _reload_web(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))
    import downstream.web.sync
    import downstream.web.web

    importlib.reload(downstream.web.sync)
    return importlib.reload(downstream.web.web)


def test_executor_scales_worker_count_with_cpus(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web.os, "cpu_count", lambda: 16)

    async def run():
        async with asynccontextmanager(web.configure_executor)(None):
            assert asyncio.get_running_loop()._default_executor._max_workers == 64

    asyncio.run(run())


def test_networks_concurrent_preserves_cache_deduplicates_and_does_not_starve_busy(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"settings": {"country": "AU"}, "auth": {}, "series": {}})
    web.tmdb_key = lambda: "fake-key"
    from downstream.downloader.core.engine import FakeEngine

    web.sonarr_sync.set_engine(FakeEngine())
    web.sonarr_sync.authentication_setups = lambda: []

    calls = []

    def slow_tmdb(tid):
        calls.append(tid)
        time.sleep(0.25)
        return {
            "name": f"Net{tid}",
            "logo": None,
            "network_country": "US",
        }

    monkeypatch.setattr(web, "tmdb_network", slow_tmdb)

    async def run():
        # Exercise the production executor's minimum size on a 2-core NAS.
        monkeypatch.setattr(web.os, "cpu_count", lambda: 2)
        executor = web.configure_executor(None)
        await anext(executor)
        try:
            app = aiohttp.web.Application()
            app.cleanup_ctx.append(web.flush_networks_on_cleanup)
            app.router.add_get("/api/networks", web.networks)
            app.router.add_get("/api/busy", web.busy)
            app.router.add_get("/api/log", web.sync_log)
            runner = aiohttp.web.AppRunner(app)
            await runner.setup()
            site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            try:
                async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=30)) as sess:

                    async def timed(path, delay=0.0):
                        if delay:
                            await asyncio.sleep(delay)
                        t0 = time.perf_counter()
                        async with sess.get(base + path) as resp:
                            body = await resp.json()
                            return (
                                resp.status,
                                round((time.perf_counter() - t0) * 1000, 1),
                                body,
                            )

                    # Overlapping IDs 10..14 test singleflight deduplication; disjoint IDs test lost-update race.
                    r1, r2, r_busy, r_log = await asyncio.gather(
                        timed(
                            "/api/networks?tmdb=" + ",".join(str(i) for i in range(1, 15)),
                            0.0,
                        ),
                        timed(
                            "/api/networks?tmdb=" + ",".join(str(i) for i in range(10, 21)),
                            0.03,
                        ),
                        timed("/api/busy", 0.08),
                        timed("/api/log", 0.10),
                    )
                    assert r1[0] == 200 and r2[0] == 200
                    assert r_busy[0] == 200 and r_log[0] == 200
                    assert r_busy[1] < 200, f"/api/busy starved on threadpool: {r_busy[1]}ms"
                    assert r_log[1] < 150, f"/api/log stalled on event loop: {r_log[1]}ms"
            finally:
                await runner.cleanup()
        finally:
            await executor.aclose()

    asyncio.run(run())

    saved = web._read_tmdb_networks()
    expected_ids = {str(i) for i in range(1, 21)}
    assert set(saved) == expected_ids, f"lost cache entries: missing={expected_ids - set(saved)}"
    # Singleflight: each of the 20 IDs should have been queried only once despite overlap on 10..14.
    assert len(calls) == 20, f"expected 20 deduplicated TMDB calls, got {len(calls)}"


def test_networks_persists_lookup_when_request_is_cancelled(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")
    release = threading.Event()

    async def run():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def fetch(tmdb_id):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5), "TMDB lookup was never released"
            return {"name": "Network", "network_country": "US"}

        monkeypatch.setattr(web, "tmdb_network", fetch)
        async with asynccontextmanager(web.flush_networks_on_cleanup)(None):
            request = asyncio.create_task(web.networks(SimpleNamespace(query={"tmdb": "1"})))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
            finally:
                release.set()
            await web._get_network_lookups(loop, create=False).inflight[1]

    asyncio.run(run())
    saved = web._read_tmdb_network("1")
    assert saved is not None, "cancelled request lost the completed TMDB lookup"
    assert saved["name"] == "Network"


def test_networks_cleanup_cancels_queued_lookups_and_saves_completed(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    release = threading.Event()
    lock = threading.Lock()
    calls = []
    slots = web.TMDB_CONCURRENCY

    async def run():
        loop = asyncio.get_running_loop()
        saturated = asyncio.Event()

        def fetch(tmdb_id):
            with lock:
                calls.append(tmdb_id)
                if len(calls) == slots + 1:
                    loop.call_soon_threadsafe(saturated.set)
            if tmdb_id > 1:
                assert release.wait(5), "TMDB lookups were never released"
            return {"name": f"Net{tmdb_id}", "network_country": "US"}

        monkeypatch.setattr(web, "tmdb_network", fetch)
        async with asynccontextmanager(web.configure_executor)(None):
            cleanup = asynccontextmanager(web.flush_networks_on_cleanup)(None)
            await cleanup.__aenter__()
            lookups = web._get_network_lookups(loop, create=True)
            try:
                await lookups.lookup(1)
                lookups.inflight.update({i: asyncio.create_task(lookups.lookup(i)) for i in range(2, 201)})
                await asyncio.wait_for(saturated.wait(), timeout=5)
            finally:
                try:
                    await asyncio.wait_for(cleanup.__aexit__(None, None, None), timeout=1)
                finally:
                    release.set()

    asyncio.run(run())
    assert sorted(calls) == list(range(1, slots + 2))
    saved = web._read_tmdb_networks()
    assert set(saved) == {"1"}
    assert saved["1"]["name"] == "Net1"


def test_networks_older_batch_does_not_overwrite_newer_lookup(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")
    release = threading.Event()
    calls = 0

    async def run():
        loop = asyncio.get_running_loop()
        slow_started = asyncio.Event()

        def fetch(tmdb_id):
            nonlocal calls
            if tmdb_id == 2:
                loop.call_soon_threadsafe(slow_started.set)
                assert release.wait(5), "slow TMDB lookup was never released"
                name = "Slow"
            else:
                calls += 1
                name = "Old" if calls == 1 else "New"
            return {"name": name, "network_country": "US"}

        monkeypatch.setattr(web, "tmdb_network", fetch)
        async with asynccontextmanager(web.flush_networks_on_cleanup)(None):
            older = asyncio.create_task(web.networks(SimpleNamespace(query={"tmdb": "1,2"})))
            try:
                await asyncio.wait_for(slow_started.wait(), timeout=5)
                lookups = web._get_network_lookups(loop, create=False)
                owner = lookups.inflight.get(1)
                if owner is not None:
                    await owner
                await lookups.flush_task
                # Expire ID 1 while the original batch is still waiting for ID 2.
                web._write_tmdb_networks({"1": {"checked": ""}})
                newer = await web.networks(SimpleNamespace(query={"tmdb": "1"}))
                assert json.loads(newer.text)["1"]["name"] == "New"
            finally:
                release.set()
                await older

    asyncio.run(run())
    saved = web._read_tmdb_networks()
    assert saved["1"]["name"] == "New"
    assert saved["2"]["name"] == "Slow"


def test_networks_newer_lookup_survives_in_progress_cache_write(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    names = iter(("Old", "New"))
    monkeypatch.setattr(
        web,
        "tmdb_network",
        lambda tid: {
            "name": next(names),
            "network_country": "US",
        },
    )
    release = threading.Event()
    write_networks = web._write_tmdb_networks

    async def run():
        loop = asyncio.get_running_loop()
        writing_old = asyncio.Event()

        def gated_write(batch, target=None):
            if batch.get("1", {}).get("name") == "Old":
                loop.call_soon_threadsafe(writing_old.set)
                assert release.wait(5), "old cache write was never released"
            return write_networks(batch, target)

        monkeypatch.setattr(web, "_write_tmdb_networks", gated_write)
        async with asynccontextmanager(web.flush_networks_on_cleanup)(None):
            lookups = web._get_network_lookups(loop, create=True)
            await lookups.lookup(1)
            try:
                await asyncio.wait_for(writing_old.wait(), timeout=5)
                await lookups.lookup(1)
                assert (await lookups.read_cache(["1"]))["1"]["name"] == "New"
            finally:
                release.set()
            await lookups.flush_task

    asyncio.run(run())
    assert web._read_tmdb_network("1")["name"] == "New"


@pytest.mark.parametrize("failure", ["lookup", "cache-write"])
def test_networks_error_does_not_drop_successful_lookups(tmp_path, monkeypatch, failure):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")

    def fetch(tmdb_id):
        if failure == "lookup" and tmdb_id == 1:
            raise ValueError("unexpected TMDB response")
        return {"name": "Network", "network_country": "US"}

    monkeypatch.setattr(web, "tmdb_network", fetch)
    if failure == "cache-write":

        def denied(*args, **kwargs):
            raise PermissionError("network cache not writable")

        monkeypatch.setattr(web, "_write_tmdb_networks", denied)

    async def run():
        async with asynccontextmanager(web.flush_networks_on_cleanup)(None):
            return await web.networks(SimpleNamespace(query={"tmdb": "1,2"}))

    response = asyncio.run(run())
    assert response.status == 200
    assert set(json.loads(response.text)) == ({"2"} if failure == "lookup" else {"1", "2"})


def test_networks_cold_batch_starts_eight_lookups_at_once(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")
    started, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    active = 0

    def fetch(tmdb_id):
        nonlocal active
        with lock:
            active += 1
            if active == 8:
                started.set()
        assert release.wait(5), "TMDB lookups were never released"
        return {"name": "Network", "network_country": "US"}

    monkeypatch.setattr(web, "tmdb_network", fetch)

    async def run():
        executor = web.configure_executor(None)
        await anext(executor)
        try:
            pending = asyncio.create_task(web.networks(SimpleNamespace(query={"tmdb": "1,2,3,4,5,6,7,8"})))
            try:
                assert await asyncio.to_thread(started.wait, 2), "fewer than eight TMDB lookups started"
            finally:
                release.set()
                response = await pending
            assert len(json.loads(response.text)) == 8
        finally:
            await executor.aclose()

    asyncio.run(run())


def test_networks_coalesces_cold_cache_writes(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")
    monkeypatch.setattr(
        web,
        "tmdb_network",
        lambda tid: {"name": f"Net{tid}", "network_country": "US"},
    )
    ids = {str(i) for i in range(1, 21)}
    writes = 0
    write_networks = web._write_tmdb_networks

    def count_write(batch, target=None):
        nonlocal writes
        writes += 1
        return write_networks(batch, target)

    monkeypatch.setattr(web, "_write_tmdb_networks", count_write)

    async def run():
        response = await web.networks(SimpleNamespace(query={"tmdb": ",".join(sorted(ids))}))
        assert set(json.loads(response.text)) == ids

        async def wait_for_cache():
            while set(web._read_tmdb_networks()) != ids:
                await asyncio.sleep(0.01)

        await asyncio.wait_for(wait_for_cache(), timeout=5)

    asyncio.run(run())
    assert writes <= 2, f"20 cold lookups rewrote the cache {writes} times"


def test_networks_retries_failed_write_without_another_request(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "NETWORKS_RETRY_DELAY", 0.01)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")
    monkeypatch.setattr(
        web,
        "tmdb_network",
        lambda tid: {"name": "Network", "network_country": "US"},
    )
    write_networks = web._write_tmdb_networks
    attempts = 0

    async def run():
        loop = asyncio.get_running_loop()
        written = asyncio.Event()

        def fail_once(batch, target=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise PermissionError("network cache temporarily not writable")
            saved = write_networks(batch, target)
            loop.call_soon_threadsafe(written.set)
            return saved

        monkeypatch.setattr(web, "_write_tmdb_networks", fail_once)
        async with asynccontextmanager(web.flush_networks_on_cleanup)(None):
            response = await web.networks(SimpleNamespace(query={"tmdb": "1"}))
            assert json.loads(response.text)["1"]["name"] == "Network"
            await asyncio.wait_for(written.wait(), timeout=1)
            assert web._read_tmdb_network("1")["name"] == "Network"

    asyncio.run(run())
    assert attempts == 2


def test_networks_retries_cache_flush_after_storage_failure(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    monkeypatch.setattr(web, "NETWORKS_RETRY_DELAY", 0.01)
    monkeypatch.setattr(web, "tmdb_key", lambda: "fake-key")
    monkeypatch.setattr(
        web,
        "tmdb_network",
        lambda tid: {"name": f"Net{tid}", "network_country": "US"},
    )
    existing = {"1": {"name": "Existing"}}
    assert web._write_tmdb_networks(existing) is True
    assert web._read_tmdb_networks() == existing
    db = web.sonarr_sync.current_coordinator().state_db()
    orig_set = db.set_cache_entries
    failed_write = threading.Event()
    writable = False

    def flaky_set(store, items, **kwargs):
        if store == web.TMDB_NETWORKS_STORE and not writable:
            failed_write.set()
            raise web.state_db.StateDBError("temporary NAS storage failure")
        return orig_set(store, items, **kwargs)

    monkeypatch.setattr(db, "set_cache_entries", flaky_set)

    async def run():
        nonlocal writable
        async with asynccontextmanager(web.flush_networks_on_cleanup)(None):
            response = await web.networks(SimpleNamespace(query={"tmdb": "2"}))
            assert json.loads(response.text)["2"]["name"] == "Net2"
            assert await asyncio.to_thread(failed_write.wait, 5), "cache flush never tried to persist"
            assert web._read_tmdb_networks() == existing, "failed write wiped existing cache entries"
            writable = True

            response = await web.networks(SimpleNamespace(query={"tmdb": "3"}))
            assert json.loads(response.text)["3"]["name"] == "Net3"

            async def wait_for_cache():
                while set(web._read_tmdb_networks()) != {"1", "2", "3"}:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(wait_for_cache(), timeout=5)

    asyncio.run(run())
    assert web._read_tmdb_network("2")["name"] == "Net2"


def test_runs_live_skips_scanning_completed_history_files(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.sonarr_sync.RUNS_DIR.mkdir(parents=True)
    for i in range(10):
        (web.sonarr_sync.RUNS_DIR / f"20261120-{i:04d}.json").write_text(
            json.dumps(
                {
                    "id": f"20261120-{i:04d}",
                    "outcome": "downloaded",
                    "ended": "2026-11-20T00:01:00Z",
                }
            )
        )
    (web.sonarr_sync.RUNS_DIR / "20261120-9999.json").write_text(
        json.dumps(
            {
                "id": "20261120-9999",
                "series": "Live Show",
                "outcome": None,
                "ended": None,
            }
        )
    )
    monkeypatch.setattr(
        web,
        "cards_on_disk",
        lambda: pytest.fail("?live=1 must not scan completed history"),
    )

    # Idle: returns empty without touching disk.
    web.sonarr_sync.EpisodeRun.active = {}
    web.sonarr_sync.waiting = {}
    res_idle = asyncio.run(web.runs(SimpleNamespace(query={"live": "1"})))
    assert json.loads(res_idle.text) == []

    # Active + queued: returns both with outcome == "running".
    web.sonarr_sync.EpisodeRun.active = {"20261120-9999": object()}
    web.sonarr_sync.waiting = {42: {"id": "queued-42", "series": "Queued Show", "outcome": "running"}}
    res_live = asyncio.run(web.runs(SimpleNamespace(query={"live": "1"})))
    cards = json.loads(res_live.text)
    assert [c["id"] for c in cards] == ["queued-42", "20261120-9999"]
    assert [c["outcome"] for c in cards] == ["running", "running"]


def test_cookie_state_caches_unwritable_files_and_invalidates_on_write(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    cookies_dir = tmp_path / "Cookies"
    cookies_dir.mkdir(parents=True)
    monkeypatch.setattr(web, "cookies_folder", lambda: cookies_dir)
    monkeypatch.setattr(web, "cache_folder", lambda: tmp_path / "Cache")
    from downstream.downloader.core.engine import FakeEngine

    web.sonarr_sync.set_engine(FakeEngine(services=[]))
    monkeypatch.setattr(web.sonarr_sync, "all_services", lambda: [])

    walks = 0

    def fake_unwritable(folder, most=20):
        nonlocal walks
        walks += 1
        return []

    monkeypatch.setattr(web, "unwritable_files", fake_unwritable)

    assert web.cookie_state()["unwritable"] == []
    assert web.cookie_state()["unwritable"] == []
    assert walks == 1, f"expected cached unwritable_files walk, got {walks}"

    # Config save invalidates the unwritable_files cache.
    web.write_config(web.read_config())
    assert web.cookie_state()["unwritable"] == []
    assert walks == 2


def test_unwritable_scan_started_before_clear_cannot_repopulate_cache(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()

    def scan(folder, most):
        if not started.is_set():
            started.set()
            assert release.wait(5), "old scan was never released"
            return ["old-cookie.txt"]
        return []

    monkeypatch.setattr(web, "unwritable_files", scan)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        old_scan = pool.submit(web.cached_unwritable_files, tmp_path)
        try:
            assert started.wait(5), "old scan never started"
            web.clear_unwritable_cache()
            assert web.cached_unwritable_files(tmp_path) == []
        finally:
            release.set()
        assert old_scan.result(timeout=5) == ["old-cookie.txt"]

    assert web.cached_unwritable_files(tmp_path) == []


def test_sonarr_series_caches_briefly_and_invalidates(tmp_path, monkeypatch):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    clock = [1000.0]
    calls = 0
    fake = FakeSonarr(clock=lambda: clock[0])

    def fetch_series(_target):
        nonlocal calls
        calls += 1
        return [
            {
                "id": 1,
                "tvdbId": 100,
                "title": f"Show v{calls}",
                "monitored": True,
                "statistics": {},
            }
        ]

    fake.on_call("series_list", fetch_series)
    web.sonarr_sync.set_sonarr(fake)

    first = web.sonarr_series()
    second = web.sonarr_series()
    assert calls == 1
    assert first[0]["title"] == "Show v1" and second[0]["title"] == "Show v1"

    clock[0] += web.SONARR_SERIES_TTL + 1
    third = web.sonarr_series()
    assert calls == 2
    assert third[0]["title"] == "Show v2"

    web.write_config(web.read_config())
    fourth = web.sonarr_series()
    assert calls == 3
    assert fourth[0]["title"] == "Show v3"


def test_hand_edited_config_invalidates_sonarr_library_and_inflight_fetch(tmp_path, monkeypatch):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"settings": {"sonarr_url": "http://sonarr.test", "sonarr_api_key": "old-key"}})
    web.read_config()  # Load the initial stamp before editing the file by hand.
    started, release = threading.Event(), threading.Event()
    old_calls = 0
    fake = FakeSonarr()

    def fetch_series(target):
        nonlocal old_calls
        if target.api_key == "old-key":
            old_calls += 1
            if old_calls == 2:
                started.set()
                assert release.wait(5), "old fetch was never released"
            return [{"id": 1, "tvdbId": 100, "title": "Old Library", "seasonType": "dvd"}]
        assert target.api_key == "replacement-key"
        return [{"id": 2, "tvdbId": 100, "title": "Fresh Library"}]

    fake.on_call("series_list", fetch_series)
    web.sonarr_sync.set_sonarr(fake)
    assert web.sonarr_series()[0]["title"] == "Old Library"
    assert web.known_order(100, web.read_config()["settings"]) == "dvd"
    monkeypatch.setattr(web, "SONARR_SERIES_TTL", 0)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        old_fetch = pool.submit(web.sonarr_series)
        try:
            assert started.wait(5), "old fetch never started"
            web.sonarr_sync.CONFIG_FILE.write_text(
                "settings: {sonarr_url: 'http://sonarr.test', sonarr_api_key: replacement-key}"
            )
            assert web.read_config()["settings"]["sonarr_api_key"] == "replacement-key"
            assert web.known_order(100, web.read_config()["settings"]) == "official"
        finally:
            release.set()
        assert old_fetch.result(timeout=5)[0]["title"] == "Old Library"

    assert web.known_order(100, web.read_config()["settings"]) == "official"
    assert web.sonarr_series()[0]["title"] == "Fresh Library"


@pytest.mark.parametrize("save_settings", [False, True], ids=["clear", "settings-save"])
def test_sonarr_series_inflight_fetch_cannot_repopulate_caches(tmp_path, monkeypatch, save_settings):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    old_url, new_url = "http://old-sonarr.test", "http://new-sonarr.test"
    old_settings = {"sonarr_url": old_url, "sonarr_api_key": "old-key"}
    web.write_config({"settings": old_settings})
    started, release = threading.Event(), threading.Event()
    fake = FakeSonarr()

    def fetch_series(target):
        if not started.is_set():
            assert (target.url, target.api_key) == (old_url, "old-key")
            started.set()
            assert release.wait(5), "old fetch was never released"
            title = "Old Library"
        else:
            expected_url, expected_key = (new_url, "new-key") if save_settings else (old_url, "old-key")
            assert (target.url, target.api_key) == (expected_url, expected_key)
            title = "Fresh Library"
        return [{"id": 1, "tvdbId": 100, "title": title}]

    fake.on_call("series_list", fetch_series)
    web.sonarr_sync.set_sonarr(fake)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:

        def start_old_fetch():
            fetch = pool.submit(web.sonarr_series)
            assert started.wait(5), "old fetch never started"
            return fetch

        try:
            if save_settings:
                original_write = web.write_atomic

                def write_during_fetch(*args):
                    nonlocal old_fetch
                    old_fetch = start_old_fetch()
                    original_write(*args)

                old_fetch = None
                monkeypatch.setattr(web, "write_atomic", write_during_fetch)
                web.write_config({"settings": {"sonarr_url": new_url, "sonarr_api_key": "new-key"}})
                assert old_fetch is not None
            else:
                old_fetch = start_old_fetch()
                web.clear_sonarr_series_cache()
            assert web.sonarr_series()[0]["title"] == "Fresh Library"
        finally:
            release.set()
        assert old_fetch.result(timeout=5)[0]["title"] == "Old Library"

    assert web.sonarr_sync.sonarr_series({100})[100]["title"] == "Fresh Library"
    assert web.sonarr_series()[0]["title"] == "Fresh Library"


def test_sync_sonarr_series_inflight_fetch_cannot_restore_old_library(tmp_path, monkeypatch):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    sync = web.sonarr_sync
    old_url, new_url = "http://old-sonarr.test", "http://new-sonarr.test"
    web.write_config({"settings": {"sonarr_url": old_url, "sonarr_api_key": "old-key"}})
    started, release = threading.Event(), threading.Event()
    fake = FakeSonarr()

    def fetch_series(target):
        if (target.url, target.api_key) == (old_url, "old-key"):
            started.set()
            assert release.wait(5), "old fetch was never released"
            series_id = 1
        else:
            assert (target.url, target.api_key) == (new_url, "new-key")
            series_id = 2
        return [{"id": series_id, "tvdbId": 100}]

    fake.on_call("series_list", fetch_series)
    sync.set_sonarr(fake)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        old_fetch = pool.submit(sync.sonarr_series, {100})
        try:
            assert started.wait(5), "old fetch never started"
            web.write_config({"settings": {"sonarr_url": new_url, "sonarr_api_key": "new-key"}})
        finally:
            release.set()
        # the caller gets the new Sonarr's library, never the old one's ids to use against the new server
        assert old_fetch.result(timeout=5)[100]["id"] == 2

    assert sync.sonarr_series({100})[100]["id"] == 2


@asynccontextmanager
async def _catchup_library(web, tmp_path, monkeypatch, series, episodes):
    web.write_config({"series": {1: {"managed": True}}})
    fake = web.sonarr.FakeSonarr(series=[series], episodes=episodes)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    target = web.sonarr.SonarrTarget("https://first", "fake")
    monkeypatch.setattr(coord, "sonarr_target", lambda: target)
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        await app[web.catalogue.SHELVES]["tv"].read()
        yield app, fake, app[web.episode_cache.CACHE]


def _catchup_episode(number, **changes):
    return {
        "id": 100 + number,
        "seriesId": 10,
        "seasonNumber": 1,
        "episodeNumber": number,
        "airDateUtc": "2025-10-01T09:00:00Z",
        "monitored": True,
        "hasFile": False,
        **changes,
    }


async def test_catchup_checks_only_selected_ids_before_preview(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"series": {1: {"managed": True}}})
    series = {"id": 10, "tvdbId": 1, "title": "Winter", "monitored": True}
    fake = web.sonarr.FakeSonarr(
        series=[series], episodes=[_catchup_episode(1, hasFile=True), _catchup_episode(2), _catchup_episode(3)]
    )
    web.sonarr_sync.set_sonarr(fake)
    check = SimpleNamespace(app={}, json=AsyncMock(return_value={"episodeIds": [101, 102]}))
    assert json.loads((await web.check_missing(check)).text) == {"episodeIds": [102]}
    assert [details["episode_ids"] for op, _, details in fake.calls if op == "episodes"] == [[101, 102]]


@pytest.mark.parametrize("changed", ["imported", "unmonitored", "removed", "series disabled"])
async def test_catchup_checks_only_selected_ids_at_admission(tmp_path, monkeypatch, changed):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"series": {1: {"managed": True}}})
    series = {"id": 10, "tvdbId": 1, "title": "Winter", "monitored": changed != "series disabled"}
    episode = _catchup_episode(2, hasFile=changed == "imported", monitored=changed != "unmonitored")
    fake = web.sonarr.FakeSonarr(series=[series], episodes=[] if changed == "removed" else [episode])
    web.sonarr_sync.set_sonarr(fake)
    launch = Mock()
    monkeypatch.setattr(web, "run_sync", launch)
    monkeypatch.setattr(web, "cdm_refusal", lambda ids: "")
    monkeypatch.setattr(web, "still_on_serve", lambda ids: "")
    request = SimpleNamespace(app={}, json=AsyncMock(return_value={"episodeIds": [102], "catchup": True}))
    with pytest.raises(web.web.HTTPConflict) as refused:
        await web.download(request)
    assert refused.value.text == "The selection changed in Sonarr. Review the missing episodes again."
    assert [details["episode_ids"] for op, _, details in fake.calls if op == "episodes"] == [[102]]
    launch.assert_not_called()


@pytest.mark.parametrize("episode_only", [True, False])
async def test_catchup_rechecks_monitoring_changes_before_catalogue_sync(tmp_path, monkeypatch, episode_only):
    web = _reload_web(tmp_path, monkeypatch)
    series = {"id": 10, "tvdbId": 1, "title": "Winter", "monitored": True}
    if episode_only:
        series.update(statistics={"episodeCount": 1, "episodeFileCount": 1}, nextAiring="2032-01-01T00:00:00Z")
    episodes = [_catchup_episode(1, monitored=False), _catchup_episode(2, monitored=not episode_only)]
    async with _catchup_library(web, tmp_path, monkeypatch, series, episodes) as (app, fake, cache):
        await cache.refresh()
        target = web.COORDINATOR.sonarr_target()
        request = SimpleNamespace(app=app, query={}, match_info={"tvdb": "1"})

        async def monitor(enabled):
            request.json = AsyncMock(return_value={"id": 10, "expected": not enabled, "monitored": enabled})
            await web.monitor_title(request)

        if episode_only:
            request.match_info["episode_id"] = "101"
        else:
            editor = fake.monitor_series

            def partial_editor(target, sid, enabled):
                editor(target, sid, enabled)
                return {"id": sid, "monitored": enabled}

            monkeypatch.setattr(fake, "monitor_series", partial_editor)
            await monitor(False)
            fake.monitor_episode(target, 101, True)
            fake.monitor_episode(target, 102, False)
        await monitor(True)
        assert app[web.catalogue.SHELVES]["tv"].current["data"]["series"][0]["monitored"] is True
        fake.calls.clear()
        if not episode_only:
            stale = json.loads((await web.missing(request)).text)
            assert stale["incomplete"]
            assert [row["episodeId"] for row in stale["items"]] == [102]
            assert fake.calls == []
            await app[web.catalogue.SHELVES]["tv"].read(refresh=True)
            fake.calls.clear()
            assert json.loads((await web.missing(request)).text)["incomplete"]
            await cache.refresh()
        result = json.loads((await web.missing(request)).text)
        assert [row["episodeId"] for row in result["items"]] == [101]
        assert not result["incomplete"]
        assert cache.priority == {cache.key(target, 10)}
        assert [op for op, *_ in fake.calls] == ([] if episode_only else ["episodes"])


async def test_catchup_preserves_airtime_ties_and_series_page_sorts_by_number(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    series = {"id": 10, "tvdbId": 1, "title": "Winter"}
    aired = web.utc_iso(web.datetime.now(web.timezone.utc) - web.timedelta(days=1))
    episodes = [_catchup_episode(n, airDateUtc=aired) for n in (2, 1)]
    async with _catchup_library(web, tmp_path, monkeypatch, series, episodes) as (app, fake, cache):
        await cache.refresh()
        fake.calls.clear()
        detail = SimpleNamespace(app=app, query={}, match_info={"series_id": "10"})
        assert [row["id"] for row in json.loads((await web.episodes(detail)).text)] == [101, 102]
        for days in ("", "7", "30", "90"):
            result = json.loads((await web.missing(SimpleNamespace(app=app, query={"days": days}))).text)
            assert [row["episodeId"] for row in result["items"]] == [102, 101]
        assert fake.calls == []


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("bad", ["index", "timestamp", "rows", "number", "date", "flag", "height"])
async def test_catchup_repairs_malformed_cache_entries(tmp_path, monkeypatch, warm, bad):
    web = _reload_web(tmp_path, monkeypatch)
    series = {"id": 10, "tvdbId": 1, "title": "Winter"}
    async with _catchup_library(web, tmp_path, monkeypatch, series, [_catchup_episode(1)]) as (app, fake, cache):
        await cache.refresh()
        if not warm:
            cache.quality.clear()
        key = cache.key(web.COORDINATOR.sonarr_target(), 10)
        revision = cache.library[key][2]
        store, value = {
            "index": (web.episode_cache.INDEX, [revision]),
            "timestamp": (web.episode_cache.INDEX, [revision, "today"]),
            "rows": (web.episode_cache.ROWS, [{}]),
            "number": (web.episode_cache.ROWS, [_catchup_episode(1, seasonNumber="one")]),
            "date": (web.episode_cache.ROWS, [_catchup_episode(1, airDateUtc="yesterday")]),
            "flag": (web.episode_cache.ROWS, [_catchup_episode(1, hasFile="false")]),
            "height": (web.episode_cache.ROWS, [_catchup_episode(1, hasFile=True, file={"height": [720]})]),
        }[bad]
        cache.db.set_cache_entry(store, key, value)
        fake.calls.clear()
        request = SimpleNamespace(app=app, query={})
        assert json.loads((await web.missing(request)).text) == {"items": [], "incomplete": True}
        assert fake.calls == []
        await cache.refresh()
        result = json.loads((await web.missing(request)).text)
        assert not result["incomplete"]
        assert [row["episodeId"] for row in result["items"]] == [101]
        assert [op for op, *_ in fake.calls] == ["episodes"]


async def test_upgraded_tv_catalogue_fills_managed_gaps_first(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"series": {12: {"managed": True}}})
    coord = web.COORDINATOR
    target = web.sonarr.SonarrTarget("https://first", "fake")
    fake = web.sonarr.FakeSonarr()
    web.sonarr_sync.set_sonarr(fake)
    monkeypatch.setattr(coord, "sonarr_target", lambda: target)
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        shelf = app[web.catalogue.SHELVES]["tv"]
        data = {
            "series": [{"id": i, "tvdbId": i} for i in range(1, 13)],
            "versions": {str(i): f"{i}:revision" for i in range(1, 13)},
            "art": {},
        }
        coord.state_db().set_cache_entry("catalogue.v1", "tv", {"source": shelf.source(), "data": data})
        await shelf.read(cached_only=True)
        await app[web.episode_cache.CACHE].refresh()
        assert [int(details["series_id"]) for op, _, details in fake.calls if op == "episodes"] == [12, *range(1, 10)]


def test_episode_coverage_with_no_missing_episodes_and_a_next_airing(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    series = {"statistics": {"episodeCount": 1, "episodeFileCount": 1}, "nextAiring": "2026-10-15T09:00:00Z"}
    assert web._episode_coverage(series) == "upcoming"


async def test_tv_catalogue_prioritizes_missing_series_on_refresh(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    coord = web.COORDINATOR
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        shelf = app[web.catalogue.SHELVES]["tv"]
        cache = app[web.episode_cache.CACHE]
        shelf.on_refresh({"versions": {"10": "1:a", "20": "2:b"}, "priority": ["20"]})
        assert cache.priority == {cache.key(coord.sonarr_target(), 20)}


@pytest.mark.parametrize("statistics", [{}, {"episodeCount": 1, "episodeFileCount": 1, "totalEpisodeCount": 1}])
async def test_missing_rechecks_reenabled_series_before_next_catalogue_sync(tmp_path, monkeypatch, statistics):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"series": {1: {"managed": True}}})
    series = {"id": 10, "tvdbId": 1, "title": "Winter", "monitored": False, "statistics": statistics}
    episode = {"id": 101, "seriesId": 10, "seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2025-10-01T09:00:00Z"}
    fake = web.sonarr.FakeSonarr(series=[series], episodes=[episode])
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    target = web.sonarr.SonarrTarget("https://first", "fake")
    monkeypatch.setattr(coord, "sonarr_target", lambda: target)
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        snapshot = await app[web.catalogue.SHELVES]["tv"].read()
        cache = app[web.episode_cache.CACHE]
        key = cache.key(target, 10)
        cache.save(key, [], snapshot["versions"]["10"])
        request = SimpleNamespace(
            match_info={"tvdb": "1"},
            json=AsyncMock(return_value={"id": 10, "expected": False, "monitored": True}),
            app=app,
        )
        await web.monitor_title(request)
        fake.calls.clear()
        missing = SimpleNamespace(query={}, app=app)
        assert json.loads((await web.missing(missing)).text) == {"items": [], "incomplete": True}
        assert fake.calls == []
        assert cache.priority == {key}
        await cache.refresh()
        result = json.loads((await web.missing(missing)).text)
        assert not result["incomplete"]
        assert [item["episodeId"] for item in result["items"]] == [101]
        assert [op for op, *_ in fake.calls] == ["episodes"]


async def test_missing_reports_incomplete_when_eligible_episode_lists_cannot_be_read(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"settings": {"sonarr_url": "https://first"}, "series": {1: {"managed": True}}})
    db = web.COORDINATOR.state_db()
    read = Mock(side_effect=web.state_db.StateDBError("unavailable"))
    monkeypatch.setattr(db, "read", read)
    snapshot = {"series": [{"id": 10, "tvdbId": 1, "title": "Winter"}], "versions": {"10": "1:a"}}
    shelf = SimpleNamespace(read=AsyncMock(return_value=snapshot))
    app = {web.catalogue.SHELVES: {"tv": shelf}, web.episode_cache.CACHE: web.episode_cache.Episodes(db, Mock())}
    request = SimpleNamespace(query={}, app=app)
    assert json.loads((await web.missing(request)).text) == {"items": [], "incomplete": True}
    snapshot["series"].clear()
    assert json.loads((await web.missing(request)).text) == {"items": [], "incomplete": False}
    read.assert_called_once()


async def test_missing_reads_saved_catalogue_after_restart_without_sonarr_calls(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"settings": {"sonarr_url": "https://first"}, "series": {1: {"managed": True}}})
    series = {"id": 10, "tvdbId": 1, "title": "Winter", "monitored": True}
    episode = {"id": 101, "seriesId": 10, "seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2026-10-01T09:00:00Z"}
    fake = web.sonarr.FakeSonarr(series=[series], episodes=[episode])
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    db = coord.state_db()
    target = coord.sonarr_target()
    snapshot = web._tv_catalogue(coord)
    db.set_cache_entry("catalogue.v1", "tv", {"source": "first", "data": snapshot})
    cache = web.episode_cache.Episodes(db, fake.episodes)
    cache.save(cache.key(target, 10), [episode], snapshot["versions"]["10"])
    db.close()
    fake.calls.clear()

    shelf = web.catalogue.Shelf(db, "tv", lambda: "first", Mock(), web.artwork.Artwork(tmp_path))
    app = {web.catalogue.SHELVES: {"tv": shelf}, web.episode_cache.CACHE: web.episode_cache.Episodes(db, fake.episodes)}
    for _ in range(3):
        result = json.loads((await web.missing(SimpleNamespace(query={}, app=app))).text)
        assert fake.calls == []
        assert not result["incomplete"]
        assert [item["episodeId"] for item in result["items"]] == [101]


def test_missing_of_managed_skips_complete_timed_series_even_with_a_cold_cache(tmp_path, monkeypatch):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    now = web.datetime(2026, 10, 7, tzinfo=web.timezone.utc)
    shows = {i: {"managed": True, "release_time": "20:00"} for i in range(1, 41)}
    config = {**web.read_config(), "series": shows}
    web.write_config(config)
    library = [
        {
            "id": i,
            "tvdbId": i,
            "title": str(i),
            "statistics": {"totalEpisodeCount": 4, "episodeCount": 1, "episodeFileCount": 1},
            "seasons": [
                {
                    "seasonNumber": 0,
                    "monitored": False,
                    "statistics": {"totalEpisodeCount": 1, "episodeCount": 0, "episodeFileCount": 0},
                },
                {
                    "seasonNumber": 1,
                    "monitored": True,
                    "statistics": {"totalEpisodeCount": 2, "episodeCount": 1, "episodeFileCount": 1},
                },
                {
                    "seasonNumber": 2,
                    "monitored": False,
                    "statistics": {"totalEpisodeCount": 1, "episodeCount": 0, "episodeFileCount": 0},
                },
            ],
        }
        for i in shows
    ]
    episodes = [
        {
            "id": i * 10 + n,
            "seriesId": i,
            "seasonNumber": season,
            "episodeNumber": number,
            "airDateUtc": "2026-10-01T09:00:00Z" if number == 1 else None,
            "monitored": season == 1,
            "hasFile": season == 1 and number == 1,
        }
        for i in shows
        for n, (season, number) in enumerate([(0, 1), (1, 1), (1, 2), (2, 1)])
    ]
    fake = FakeSonarr(series=library, episodes=episodes)
    web.sonarr_sync.set_sonarr(fake)
    clock = 1000.0
    monkeypatch.setattr(web.sonarr, "time", SimpleNamespace(monotonic=lambda: clock))
    counts = {}
    for phase in ("cold", "warm", "cleared", "expired"):
        if phase == "cleared":
            web.COORDINATOR.broadcast_episodes_cache.clear()
        if phase == "expired":
            clock += web.sonarr_sync.BROADCAST_KEEP + 1
        fake.calls.clear()
        snapshot = web._tv_catalogue(web.COORDINATOR)
        assert len(snapshot["series"]) == len(shows)
        catalogue_calls = sum(op == "episodes" for op, *_ in fake.calls)
        fake.calls.clear()
        cache = web.episode_cache.Episodes(web.COORDINATOR.state_db(), Mock())
        result = web.missing_of_managed(snapshot, cache, web.COORDINATOR.sonarr_target(), None, now)
        assert result == {"items": [], "incomplete": False}
        counts[phase] = (catalogue_calls, sum(op == "episodes" for op, *_ in fake.calls))
    assert counts == {"cold": (0, 0), "warm": (0, 0), "cleared": (0, 0), "expired": (0, 0)}


async def test_missing_of_managed_observes_an_external_import_on_catalogue_refresh(tmp_path, monkeypatch):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({**web.read_config(), "series": {1: {"managed": True, "release_time": "20:00"}}})
    stats = {"episodeCount": 4, "episodeFileCount": 2}
    series = {"id": 1, "tvdbId": 1, "title": "Harbor Lights", "statistics": stats}
    episodes = [
        {
            "id": 1000 + n,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": n,
            "airDateUtc": "2020-01-01T09:00:00Z",
            "hasFile": n <= 2,
        }
        for n in range(1, 5)
    ]
    fake = FakeSonarr()
    fake.on_call("series_list", lambda target: [series])
    fake.on_call("episodes", lambda target, **kwargs: episodes)
    web.sonarr_sync.set_sonarr(fake)

    target = web.COORDINATOR.sonarr_target()
    cache = web.episode_cache.Episodes(web.COORDINATOR.state_db(), lambda t, sid: web._episode_rows(fake, t, sid))

    def publish():
        snapshot = web._tv_catalogue(web.COORDINATOR)
        cache.publish({cache.key(target, 1): (target, 1, snapshot["versions"]["1"])})
        return snapshot

    def missing():
        result = web.missing_of_managed(snapshot, cache, target, None)
        return [e["episodeId"] for e in result["items"]], result["incomplete"]

    snapshot = publish()
    await cache.refresh()
    assert snapshot["series"][0]["missing"] == 2
    assert missing() == ([1003, 1004], False)
    stats["episodeFileCount"] += 1
    episodes[2]["hasFile"] = True
    fake.invalidate_series_cache()
    snapshot = publish()
    assert missing() == ([1003, 1004], True)
    await cache.refresh()
    assert snapshot["series"][0]["missing"] == 1
    assert missing() == ([1004], False)


def test_missing_of_managed_skips_zero_missing_only_when_stats_are_fresh_and_complete(tmp_path, monkeypatch):
    from downstream.web.sonarr import FakeSonarr

    web = _reload_web(tmp_path, monkeypatch)
    now = web.datetime(2026, 10, 7, tzinfo=web.timezone.utc)
    (tmp_path / "config.yaml").write_text(
        "series:\n"
        "  1: {service: NF, title: a}\n"
        "  2: {service: NF, title: b}\n"
        "  3: {service: NF, title: c}\n"
        "  4: {service: NF, title: d}\n"
        "  5: {service: NF, title: e}\n"
    )
    clock = [1000.0]
    library_calls = 0
    use_fresh = False

    stale_library = [
        {
            "id": 10 + i,
            "tvdbId": i,
            "title": f"Stale{i}",
            "monitored": True,
            "statistics": {"episodeCount": 8, "episodeFileCount": 8},
        }
        for i in range(1, 6)
    ]

    def fresh_library():
        return [
            # Complete zero-missing stats -> safe to skip episode query.
            {
                "id": 11,
                "tvdbId": 1,
                "title": "Complete",
                "monitored": True,
                "statistics": {"episodeCount": 8, "episodeFileCount": 8},
                "seasons": [
                    {
                        "seasonNumber": 1,
                        "monitored": True,
                        "statistics": {"episodeCount": 8, "episodeFileCount": 8},
                    }
                ],
            },
            # Has 1 missing episode -> must query episodes.
            {
                "id": 12,
                "tvdbId": 2,
                "title": "MissingOne",
                "monitored": True,
                "statistics": {"episodeCount": 8, "episodeFileCount": 7},
            },
            # Absent statistics -> must NOT skip.
            {"id": 13, "tvdbId": 3, "title": "NoStats", "monitored": True},
            # Mixed monitored/unmonitored: season stats contradict series stats -> must NOT skip.
            {
                "id": 14,
                "tvdbId": 4,
                "title": "SeasonGap",
                "monitored": True,
                "statistics": {"episodeCount": 4, "episodeFileCount": 4},
                "seasons": [
                    {
                        "seasonNumber": 2,
                        "monitored": False,
                        "statistics": {"episodeCount": 2, "episodeFileCount": 1},
                    }
                ],
            },
            # Unmonitored series -> already skipped by monitored check.
            {
                "id": 15,
                "tvdbId": 5,
                "title": "Unmonitored",
                "monitored": False,
                "statistics": {"episodeCount": 4, "episodeFileCount": 0},
            },
        ]

    fake = FakeSonarr(clock=lambda: clock[0])

    def fetch_series(_target):
        nonlocal library_calls
        if not use_fresh:
            return stale_library
        library_calls += 1
        return fresh_library()

    def fetch_episodes(_target, *, series_id=None, **_kw):
        assert series_id is not None
        sid = int(series_id)
        return [
            {
                "id": sid * 100 + 1,
                "seasonNumber": 1,
                "episodeNumber": 1,
                "airDateUtc": "2026-10-05T10:00:00Z",
                "monitored": True,
                "hasFile": False,
                "title": "Ep 1",
            }
        ]

    fake.on_call("series_list", fetch_series)
    fake.on_call("episodes", fetch_episodes)
    web.sonarr_sync.set_sonarr(fake)

    # Seed a STALE (120s old) cache containing all 5 managed TVDB IDs claiming show 2 has zero missing episodes.
    web.sonarr_sync.sonarr_series({1, 2, 3, 4, 5})
    clock[0] += 120.0
    use_fresh = True

    snapshot = web._tv_catalogue(web.COORDINATOR)
    assert library_calls == 1
    assert set(snapshot["priority"]) == {"12", "13", "14"}
    target = web.COORDINATOR.sonarr_target()
    cache = web.episode_cache.Episodes(web.COORDINATOR.state_db(), Mock())
    for sid in (12, 13, 14):
        cache.save(cache.key(target, sid), fetch_episodes(target, series_id=sid), snapshot["versions"][str(sid)])
    fake.calls.clear()
    result = web.missing_of_managed(snapshot, cache, target, 30, now)
    assert not result["incomplete"]
    assert [i["tvdbId"] for i in result["items"]] == [2, 3, 4]
    assert fake.calls == []


def test_json_cache_stat_error_uses_default(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    path = web.NETWORKS_CACHE
    path.write_text('{"1": "Network"}')
    assert web.read_json_cached(path, {}) == {"1": "Network"}
    original_stat = type(path).stat

    def stat(target, *args, **kwargs):
        if target == path:
            raise PermissionError("cache stat denied")
        return original_stat(target, *args, **kwargs)

    monkeypatch.setattr(type(path), "stat", stat)
    default = {}
    assert web.read_json_cached(path, default) is default


def test_a_malformed_revocation_file_keeps_revoked_sessions_out(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    auth = {"secret": "test-session-secret"}
    cookie = web.session_value(auth)
    req = SimpleNamespace(cookies={web.SESSION_COOKIE: cookie})
    web.forget_session(cookie)
    assert not web.logged_in(req, auth)
    web.LOGGED_OUT_FILE.write_text("{")  # torn or hand-edited: the list of revoked sessions can't be read
    assert web.logged_in(req, auth) is False  # fails closed: the revoked cookie is not accepted again, and no 500
    with pytest.raises(OSError, match="Invalid JSON"):
        web.forget_session(cookie)  # and a logout does not replace the list it could not read
    for content in (
        "[]",
        "null",
        "[" * 100000,
    ):  # valid JSON of the wrong shape, or nested past the parser's depth
        web.LOGGED_OUT_FILE.write_text(content)
        assert web.logged_in(req, auth) is False
    # other state read for a write keeps healing itself: a malformed file is read as empty and written anew
    other = tmp_path / "state.json"
    other.write_text("{")
    assert web.read_json(other, {}, strict=True) == {}
    assert web.read_json_cached(other, {}, strict=True) == {}


@pytest.mark.parametrize("operation", ["stat", "read_text"])
def test_unreadable_revocation_file_fails_closed(tmp_path, monkeypatch, operation):
    web = _reload_web(tmp_path, monkeypatch)
    auth = {"secret": "test-session-secret"}
    cookie = web.session_value(auth)
    req = SimpleNamespace(cookies={web.SESSION_COOKIE: cookie})
    assert web.logged_in(req, auth), "a missing revocation file is valid"
    web.forget_session(cookie)
    with monkeypatch.context() as patch:
        path_type = type(web.LOGGED_OUT_FILE)
        original = getattr(path_type, operation)

        def denied(path, *args, **kwargs):
            if path == web.LOGGED_OUT_FILE:
                raise PermissionError("revocation file unreadable")
            return original(path, *args, **kwargs)

        patch.setattr(path_type, operation, denied)
        assert web.logged_in(req, auth) is False  # refused, not a 500 on every request
        if operation == "read_text":
            with pytest.raises(PermissionError, match="revocation file unreadable"):
                web.forget_session(cookie)


def test_password_required_avoids_deepcopy_and_caches_logged_out(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {
            **web.read_config(),
            "auth": {"password": web.hash_password("secret123"), "secret": "s1"},
            "series": {i: {"service": "NF", "title": f"t{i}"} for i in range(1, 50)},
        }
    )
    cookie = web.session_value({"secret": "s1"})
    web.LOGGED_OUT_FILE.write_text("{}")

    read_json_calls = 0
    real_read_json = web.read_json

    def counting_read_json(path, default, strict=False, **kwargs):
        nonlocal read_json_calls
        if path == web.LOGGED_OUT_FILE:
            read_json_calls += 1
        return real_read_json(path, default, strict=strict, **kwargs)

    monkeypatch.setattr(web, "read_json", counting_read_json)
    monkeypatch.setattr(
        copy,
        "deepcopy",
        lambda obj: pytest.fail("password_required must not deepcopy config"),
    )

    req = SimpleNamespace(
        path="/api/log",
        cookies={web.SESSION_COOKIE: cookie},
        headers={},
        remote="127.0.0.1",
    )

    async def ok(_req):
        return aiohttp.web.json_response({"ok": True})

    asyncio.run(web.password_required(req, ok))
    asyncio.run(web.password_required(req, ok))
    assert read_json_calls == 1, f"expected LOGGED_OUT_FILE to be cached, read {read_json_calls} times"

    # Logging out that session must immediately invalidate the cache and reject the cookie.
    web.forget_session(cookie)
    with pytest.raises(aiohttp.web.HTTPUnauthorized):
        asyncio.run(web.password_required(req, ok))


def test_the_owner_signs_in_again_when_the_revoked_sessions_list_is_corrupt(tmp_path, monkeypatch):
    """Fail closed without locking the owner out: every old session is refused, and the right password starts afresh."""
    from aiohttp.test_utils import TestClient, TestServer

    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {
            **web.read_config(),
            "auth": {"password": web.hash_password("password1"), "secret": "s1"},
        }
    )
    page = {"X-DownStream": "1"}

    async def go():
        async with (
            TestClient(TestServer(web.app)) as stolen,
            TestClient(TestServer(web.app)) as owner,
        ):
            await stolen.post("/api/login", json={"password": "password1"}, headers=page)
            copied = stolen.session.cookie_jar.filter_cookies(stolen.make_url("/"))[web.SESSION_COOKIE].value
            await stolen.post("/api/logout", headers=page)
            web.LOGGED_OUT_FILE.write_text("{")  # the list that revoked it is now corrupt
            stolen.session.cookie_jar.update_cookies({web.SESSION_COOKIE: copied})
            revoked = (await stolen.get("/api/state", headers=page)).status
            out = await stolen.post("/api/logout", headers=page)  # 503 (#267), the cookie still dropped
            dropped = out.cookies[web.SESSION_COOKIE]
            logout = (
                out.status,
                dropped.value == "" and (dropped["max-age"] == "0" or bool(dropped["expires"])),
            )
            # a wrong password changes nothing: no "log everyone out" for whoever can spoil the list
            wrong = (await owner.post("/api/login", json={"password": "nope"}, headers=page)).status
            assert web.read_config()["auth"]["secret"] == "s1" and web.LOGGED_OUT_FILE.read_text() == "{"
            login = (await owner.post("/api/login", json={"password": "password1"}, headers=page)).status
            back = (await owner.get("/api/session", headers=page)).json()
            stolen.session.cookie_jar.update_cookies({web.SESSION_COOKIE: copied})
            still_revoked = (await stolen.get("/api/state", headers=page)).status
            return (
                revoked,
                logout,
                wrong,
                login,
                (await back)["logged_in"],
                still_revoked,
            )

    assert asyncio.run(go()) == (401, (503, True), 401, 200, True, 401)
    assert web.read_config()["auth"]["secret"] != "s1"  # a new secret: every session from before is gone


def test_engine_bridge_callers_cannot_starve_the_default_executor(tmp_path, monkeypatch):
    """#89: a UI helper waiting on the in-process Engine never holds a default-executor thread the Engine needs."""
    from aiohttp.test_utils import TestClient, TestServer

    from downstream.downloader.core.engine import FakeEngine
    from downstream.downloader.core.engine.sync_adapter import get_default_loop_bridge

    web = _reload_web(tmp_path, monkeypatch)
    web.sonarr_sync.SETTINGS["cache_dir"] = str(tmp_path / "Cache")
    fake = FakeEngine(services=[{"tag": "NF"}])
    listed = fake.catalogue.list_services

    async def list_services(**kwargs):
        await asyncio.to_thread(time.sleep, 0.05)  # an in-process handler's blocking step, on the default executor
        return await listed(**kwargs)

    monkeypatch.setattr(fake.catalogue, "list_services", list_services)
    web.sonarr_sync.set_engine(fake)
    app = aiohttp.web.Application()
    app.router.add_post("/api/downloader/cache/{tag}/clear", web.clear_cache_of)

    async def run():
        loop = asyncio.get_running_loop()
        bridge = get_default_loop_bridge()
        bridge.bind(loop)
        single = concurrent.futures.ThreadPoolExecutor(max_workers=1)  # one thread: one blocked caller starves it
        loop.set_default_executor(single)
        try:
            async with TestClient(TestServer(app)) as client:

                async def clear():
                    return (await client.post("/api/downloader/cache/NF/clear")).status

                return await asyncio.wait_for(asyncio.gather(*(clear() for _ in range(4))), 10)
        finally:
            bridge.unbind(loop)
            single.shutdown(wait=False)

    assert asyncio.run(run()) == [200] * 4


@pytest.mark.parametrize(
    ("loop_name", "worker_name"),
    [
        ("watch_prechecks", "precheck"),
        ("watch_upgrades", "check_upgrades"),
        ("watch_health", "check_health"),
        ("watch_alerts", "check_alerts"),
        ("watch_remote_logins", "check_remote_logins"),
        ("watch_service_lists", "refresh_service_lists"),
        ("watch_upgrade_checks", "run_scheduled_upgrades"),
    ],
)
def test_watch_loops_run_their_engine_callers_on_the_ui_bridge_pool(tmp_path, monkeypatch, loop_name, worker_name):
    """#89: each background loop's round, which may wait on the Engine, runs off the default executor."""

    class Stop(BaseException):
        pass

    web = _reload_web(tmp_path, monkeypatch)
    threads = []

    async def sleep(_seconds):
        if threads:  # the round ran: end the loop
            raise Stop

    upgrades = tmp_path / "upgrades.json"
    upgrades.write_text("{}")
    monkeypatch.setattr(web, "read_config", lambda *_: {"auth": {"user": "set"}, "notifications": {}})
    monkeypatch.setattr(web.sonarr_sync, "SONARR", "http://sonarr.invalid")
    monkeypatch.setattr(web.sonarr_sync, "UPGRADES_FILE", upgrades)
    monkeypatch.setattr(web.sonarr_sync, "send_held", lambda _settings: False)
    monkeypatch.setitem(web.upgrade_scan, "running", False)
    monkeypatch.setattr(web, worker_name, lambda *_: threads.append(threading.current_thread().name))
    monkeypatch.setattr(asyncio, "sleep", sleep)

    with pytest.raises(Stop):
        asyncio.run(getattr(web, loop_name)())
    assert len(threads) == 1 and threads[0].startswith("downstream-ui-sync"), threads


def test_cards_on_disk_reparses_only_changed_file_during_active_download(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    runs_dir = web.sonarr_sync.RUNS_DIR
    runs_dir.mkdir(parents=True, exist_ok=True)
    for i in range(50):
        card_id = f"20261001-0000{i:02d}-000001-111-S01E{i:03d}"
        (runs_dir / f"{card_id}.json").write_text(json.dumps({"id": card_id, "episodeId": i + 1}), encoding="utf-8")
    active = runs_dir / "20261215-120000-000001-999-S01E001.json"
    web.write_atomic(active, json.dumps({"id": active.stem, "episodeId": 9999, "progress": 0}))

    initial = web.cards_on_disk()
    assert len(initial) == 51

    loads_calls = 0
    real_loads = web.json.loads

    def counting_loads(*args, **kwargs):
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(web.json, "loads", counting_loads)

    for tick in range(1, 6):
        web.sonarr_sync.write_run_card(active.stem, {"id": active.stem, "episodeId": 9999, "progress": tick})
        cards = web.cards_on_disk()
        assert len(cards) == 51
        assert cards[0]["progress"] == tick

    assert loads_calls == 5, f"expected only the 1 changed card per tick to be parsed, got {loads_calls}"

    # Deleting a card removes it immediately without re-parsing untouched cards.
    loads_calls = 0
    web.sonarr_sync.delete_run_cards([active.stem])
    cards = web.cards_on_disk()
    assert len(cards) == 50
    assert loads_calls == 0

    # Resetting the coordinator cards cache still forces a full fresh read for existing tests.
    web.sonarr_sync.COORDINATOR._cards_cache = (0, [])
    cards = web.cards_on_disk()
    assert len(cards) == 50
    assert loads_calls == 50


def test_cards_on_disk_serializes_concurrent_readers_without_stampede(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    runs_dir = web.sonarr_sync.RUNS_DIR
    runs_dir.mkdir(parents=True, exist_ok=True)
    for i in range(20):
        card_id = f"20261001-0000{i:02d}-000001-111-S01E{i:03d}"
        (runs_dir / f"{card_id}.json").write_text(json.dumps({"id": card_id, "episodeId": i + 1}), encoding="utf-8")
    active = runs_dir / "20261215-120000-000001-999-S01E001.json"
    web.write_atomic(active, json.dumps({"id": active.stem, "episodeId": 9999, "progress": 0}))
    assert len(web.cards_on_disk()) == 21

    web.sonarr_sync.write_run_card(active.stem, {"id": active.stem, "episodeId": 9999, "progress": 50})

    loads_calls = 0
    loads_lock = threading.Lock()
    real_loads = web.json.loads

    def slow_loads(*args, **kwargs):
        nonlocal loads_calls
        time.sleep(0.02)
        with loads_lock:
            loads_calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(web.json, "loads", slow_loads)
    barrier = threading.Barrier(6)

    def reader():
        barrier.wait()
        return web.cards_on_disk()

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: reader(), range(6)))

    assert all(len(r) == 21 and r[0]["progress"] == 50 for r in results)
    assert loads_calls == 1, f"expected single-flight parse of changed card, got {loads_calls}"


def test_web_handlers_offload_blocking_disk_io_and_open_paths_fast_path(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from downstream.downloader.core.engine import FakeEngine

    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {
            **web.read_config(),
            "auth": {"password": web.hash_password("secret123"), "secret": "s1"},
        }
    )
    cookie = web.session_value({"secret": "s1"})
    loop_thread = threading.get_ident()

    # 1. password_required skips read_auth on OPEN_PATHS and runs auth checks off-loop on protected routes.
    auth_threads: list[int] = []
    real_read_auth = web.read_auth

    def spy_read_auth(*args, **kwargs):
        auth_threads.append(threading.get_ident())
        return real_read_auth(*args, **kwargs)

    monkeypatch.setattr(web, "read_auth", spy_read_auth)

    async def ok(_req):
        return aiohttp.web.json_response({"ok": True})

    open_req = SimpleNamespace(path="/health", method="GET", cookies={}, headers={}, remote="127.0.0.1")
    asyncio.run(web.password_required(open_req, ok))
    assert auth_threads == [], f"OPEN_PATHS should not touch read_auth: {auth_threads}"

    protected_req = SimpleNamespace(
        path="/api/log",
        method="GET",
        cookies={web.SESSION_COOKIE: cookie},
        headers={},
        remote="127.0.0.1",
    )
    asyncio.run(web.password_required(protected_req, ok))
    assert auth_threads and loop_thread not in auth_threads

    # 2. news_seen offloads read_json + write_atomic off the event loop.
    news_threads: list[int] = []
    real_write_atomic = web.write_atomic

    def spy_write_atomic(path, *args, **kwargs):
        if path == web.NEWS_FILE:
            news_threads.append(threading.get_ident())
        return real_write_atomic(path, *args, **kwargs)

    monkeypatch.setattr(web, "write_atomic", spy_write_atomic)
    news_req = SimpleNamespace(json=AsyncMock(return_value={"ids": ["feat-one"]}))
    resp = asyncio.run(web.news_seen(news_req))
    assert resp.status == 200
    assert news_threads and loop_thread not in news_threads

    # 3. release_notes offloads changelog() off the event loop.
    changelog_threads: list[int] = []
    real_changelog = web.changelog

    def spy_changelog():
        changelog_threads.append(threading.get_ident())
        return real_changelog()

    monkeypatch.setattr(web, "changelog", spy_changelog)
    notes_resp = asyncio.run(web.release_notes(SimpleNamespace()))
    assert notes_resp.status == 200
    assert changelog_threads and loop_thread not in changelog_threads

    # 4. watch_backups offloads backup file read_text + send_offsite off the event loop.
    backup_file = tmp_path / "downstream-2026-12-15-0000.yaml"
    backup_file.write_text("settings: {}\n", encoding="utf8")
    read_threads: list[int] = []
    orig_read_text = type(backup_file).read_text

    def spy_backup_read(self, *args, **kwargs):
        if self == backup_file:
            read_threads.append(threading.get_ident())
        return orig_read_text(self, *args, **kwargs)

    class StopLoop(BaseException):
        pass

    monkeypatch.setattr(type(backup_file), "read_text", spy_backup_read)
    monkeypatch.setattr(web, "make_backup", lambda: backup_file)
    monkeypatch.setitem(web.sonarr_sync.SETTINGS, "backup_remote", "s3")
    monkeypatch.setattr(web, "send_offsite", lambda name, text: {"ok": True, "name": name})

    async def stop_sleep(_seconds):
        raise StopLoop

    monkeypatch.setattr(asyncio, "sleep", stop_sleep)
    with pytest.raises(StopLoop):
        asyncio.run(web.watch_backups())
    assert read_threads and loop_thread not in read_threads

    # 5. state offloads update_info, news read_json, and backups_info off the event loop.
    state_threads: list[int] = []
    real_backups_info = web.backups_info
    real_update_info = web.update_info

    def spy_backups_info():
        state_threads.append(threading.get_ident())
        return real_backups_info()

    def spy_update_info():
        state_threads.append(threading.get_ident())
        return real_update_info()

    monkeypatch.setattr(web, "backups_info", spy_backups_info)
    monkeypatch.setattr(web, "update_info", spy_update_info)
    monkeypatch.setattr(web, "sonarr_series", lambda: [])
    monkeypatch.setattr(web, "broadcast_next", lambda *a, **kw: {})
    monkeypatch.setattr(web, "authentication_services", lambda *a, **kw: [])
    monkeypatch.setattr(web.sonarr_sync, "authentication_setups", lambda: [])
    monkeypatch.setattr(web, "dl_options", lambda: {})
    web.sonarr_sync.set_engine(FakeEngine())
    state_resp = asyncio.run(web.state(SimpleNamespace(app={})))
    assert state_resp.status == 200
    assert len(state_threads) >= 2 and loop_thread not in state_threads

    # 6. send_log reads live log chunks off the asyncio event loop.
    runs_dir = web.sonarr_sync.RUNS_DIR
    runs_dir.mkdir(parents=True, exist_ok=True)
    log_path = runs_dir / "run-1.log"
    card_path = runs_dir / "run-1.json"
    log_path.write_bytes(b"hello log\n")
    card_path.write_text(json.dumps({"ended": "2026-12-15T00:00:00Z"}), encoding="utf-8")
    log_threads: list[int] = []
    orig_read_log_step = web._read_log_step

    def spy_read_log_step(log, card, pos):
        log_threads.append(threading.get_ident())
        return orig_read_log_step(log, card, pos)

    monkeypatch.setattr(web, "_read_log_step", spy_read_log_step)
    sent: list[bytes] = []

    class FakeWS:
        closed = False

        async def send_bytes(self, data: bytes) -> None:
            sent.append(data)

    asyncio.run(web.send_log(FakeWS(), "run-1"))
    assert sent == [b"hello log\n"]
    assert log_threads and loop_thread not in log_threads

    # 7. session offloads config read + logged_in/revoked_sessions checks off the event loop.
    session_threads: list[int] = []
    real_logged_in = web.logged_in

    def spy_logged_in(req, auth):
        session_threads.append(threading.get_ident())
        return real_logged_in(req, auth)

    monkeypatch.setattr(web, "logged_in", spy_logged_in)
    session_req = SimpleNamespace(app={}, cookies={web.SESSION_COOKIE: cookie}, headers={}, remote="127.0.0.1")
    session_resp = asyncio.run(web.session(session_req))
    assert session_resp.status == 200
    assert session_threads and loop_thread not in session_threads


def test_readonly_config_refreshes_without_deepcopy(tmp_path, monkeypatch):
    from downstream.web.config_store import ConfigStore

    path = tmp_path / "config.yaml"
    path.write_text("settings: {workers: [{name: one}]}\nseries: {1: {sources: [{service: NF}]}}")
    store = ConfigStore(path)
    monkeypatch.setattr(copy, "deepcopy", lambda *_: pytest.fail("read-only config copied"))
    first = store.read_normalized_readonly()
    assert first is store.read_normalized_readonly()
    assert store.settings_snapshot().values["workers"][0]["name"] == "one"
    assert first["tmdb_countries"] == ("AU",)
    with pytest.raises(TypeError):
        first["series"][1]["sources"][0]["service"] = "X"
    path.write_text("series: {2: {service: SBS}}")
    assert store.read_normalized_readonly()["series"] == {2: {"service": "SBS"}}
    assert first["series"][1]["sources"][0]["service"] == "NF"


def test_session_and_cookie_checks_skip_config_copy(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    auth = {"password": "set", "secret": "s1"}
    web.write_config({**web.read_config(), "auth": auth})
    req = SimpleNamespace(cookies={web.SESSION_COOKIE: web.session_value(auth)}, headers={}, remote="127.0.0.1")
    monkeypatch.setattr(copy, "deepcopy", lambda *_: pytest.fail("session copied config"))
    assert web._session_payload(req, web.COORDINATOR)["logged_in"]
    monkeypatch.setattr(web, "proxy_user", lambda _: pytest.fail("looked up proxy for valid cookie"))
    assert web.signed_in(req, auth)


def test_upgrade_groups_reads_downloader_settings_once(tmp_path, monkeypatch):
    from downstream.downloader.core.engine import FakeEngine

    web = _reload_web(tmp_path, monkeypatch)
    sync = web.sonarr_sync
    coord = web.COORDINATOR
    sync.set_engine(FakeEngine())
    series = {i: {"service": "NF"} for i in range(1, 21)}
    series[1]["options"] = {"--tag": "Own"}
    web.write_config({**web.read_config(), "settings": {"downloader_config_dir": str(tmp_path)}, "series": series})
    (tmp_path / "downstream.yaml").write_text("tag: Default")
    calls, loads = [], []
    original_load = sync.yaml.safe_load
    monkeypatch.setattr(coord.engine.system, "config", lambda: calls.append(1) or SimpleNamespace(dl={}))
    monkeypatch.setattr(sync.yaml, "safe_load", lambda text: loads.append(text) or original_load(text))
    result = json.loads(asyncio.run(web.upgrade_groups(None)).text)
    assert result == {
        "groups": [
            {"group": "Default", "where": "downstream.yaml (tag:)", "series": list(range(2, 21))},
            {"group": "Own", "where": "", "series": [1]},
        ],
        "none": [],
    }
    assert len(calls) == len(loads) == 1


def test_movie_listing_skips_absent_folders_and_reuses_unchanged_state(tmp_path, monkeypatch):
    downloads = tmp_path / "downloads"
    monkeypatch.setenv("DOWNLOADS", str(downloads))
    web = _reload_web(tmp_path, monkeypatch)
    movies, coord = web.movies, web.COORDINATOR
    folder = downloads / "radarr-2"
    folder.mkdir(parents=True)
    (folder / "film.mkv").touch()
    path = movies.state_path(coord)
    path.write_text('{"1":{"failed":{"why":"before"}}}')
    db = coord.state_db()
    reads, stats, requests = [], [], []
    original_read, original_stat = db.get_all_movies_in, type(path).stat

    def count_read(conn, *, strict=False):
        reads.append(1)
        return original_read(conn, strict=strict)

    def count_stat(file, *args, **kwargs):
        if file.parent == downloads and file.name.startswith("radarr-") and file != folder:
            stats.append(file)
        return original_stat(file, *args, **kwargs)

    def library(*args):
        requests.append(1)
        return [{"tmdbId": i, "title": f"Movie {i}"} for i in range(1, 31)]

    monkeypatch.setattr(movies.radarr, "radarr_movies", library)
    monkeypatch.setattr(db, "get_all_movies_in", count_read)
    monkeypatch.setattr(type(path), "stat", count_stat)
    for _ in range(2):
        rows = {row["tmdbId"]: row for row in movies.listing("url", "key", coord, allow_live=True)}
        assert rows[1]["why"] == "before"
        assert rows[2]["waiting"] and rows[2]["status"] == "downloading"
    movies.change_state(coord, 1, failed={"why": "after"})
    assert movies.listing("url", "key", coord, allow_live=True)[0]["why"] == "after"
    assert len(requests) == 3
    assert len(reads) == 2
    assert stats == []


def test_public_config_cache_is_scoped_masked_and_tracks_environment(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    coord = web.JobCoordinator(data_dir=tmp_path / "other")
    coord.data_dir().mkdir()
    config = web.read_config(coord)
    config["auth"] = {"password": "private-password"}
    config["settings"] = {"workers": [{"name": "one", "api_key": "private-key"}]}
    config["series"] = {1: {"sources": [{"service": "NF", "options": {"--proxy": "http://user:private-pass@host"}}]}}
    web.write_config(config, coord)
    from downstream.web.config_store import LEGACY_ENV_ALIASES

    legacy_downloads_env = LEGACY_ENV_ALIASES["DOWNSTREAM_DOWNLOADS"][0]
    monkeypatch.delenv("DOWNSTREAM_DOWNLOADS", raising=False)
    monkeypatch.setenv(legacy_downloads_env, "/first")
    first = web._public_config_cached(coord)
    assert first == web.public_config(web.read_config(coord))
    assert "private-" not in json.dumps(first)
    assert first["settings"]["downloader_downloads"] == "/first"
    assert web._public_config_cached(coord) is first
    monkeypatch.setenv(legacy_downloads_env, "/second")
    assert web._public_config_cached(coord)["settings"]["downloader_downloads"] == "/second"
    monkeypatch.setenv("DOWNSTREAM_DOWNLOADS", "/canonical")
    assert web._public_config_cached(coord)["settings"]["downloader_downloads"] == "/canonical"
    web.write_config({**config, "series": {}}, coord)
    assert web._public_config_cached(coord)["series"] == {}


def test_backup_listing_reuses_metadata_and_refreshes_both_sources(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    folder = tmp_path / "backups"
    folder.mkdir()
    file = folder / "downstream-2026-12-01-0000.yaml"
    file.write_text("saved")
    scans = []
    original = web.os.scandir

    def counted(path):
        if path == folder:
            scans.append(path)
        return original(path)

    monkeypatch.setattr(web.os, "scandir", counted)
    assert web.backups_info()["saved"][0]["size"] == 5
    assert web.backups_info()["count"] == 1 and scans == [folder]
    (tmp_path / "backup_offsite.json").write_text('{"ok": true}')
    assert web.backups_info()["offsite"] == {"ok": True}
    file.unlink()
    assert web.backups_info()["count"] == 0


def test_run_summary_reuses_history_but_refreshes_cards_clears_and_observations(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    coord, sync = web.COORDINATOR, web.sonarr_sync
    coord.runs_dir().mkdir()
    services = [{"tag": "NF", "auth_methods": ["cookies"]}]
    card = {"tvdbId": 1, "service": "NF", "auth_failure": True, "outcome": "failed", "started": "1", "ended": "2"}
    for i in range(3):
        web.write_atomic(coord.runs_dir() / f"{i}.json", json.dumps(card))
    calls = []
    failures = sync.authentication_failures
    monkeypatch.setattr(sync, "authentication_failures", lambda row: calls.append(row) or failures(row))

    def summary():
        return web._run_summary(coord, services, services)

    assert summary().authentication["NF"]["state"] == "needs_user_action"
    assert summary().health[1]["failing"] == 3 and len(calls) == 3
    web.write_atomic(coord.data_path(sync.AUTHENTICATION_CLEARS_FILE.name), '{"":{"NF":"3"}}')
    assert summary().authentication["NF"]["state"] == "unknown"
    web.write_atomic(coord.data_path("authentication.json"), '{"":{"NF":{"state":"validated","observed_at":"4"}}}')
    assert summary().authentication["NF"]["state"] == "validated"
    sync.write_run_card("2", {**card, "outcome": "downloaded", "auth_failure": False, "ended": "5"})
    assert summary().health == {}
    assert summary().authentication["NF"]["validated_at"] == "5"
    services[0]["auth_methods"].clear()
    assert summary().authentication["NF"]["state"] == "anonymous"


def test_shared_recheck_inputs_keep_movie_and_tv_login_rules_separate(tmp_path, monkeypatch):
    from downstream.downloader.core.engine import FakeEngine

    web = _reload_web(tmp_path, monkeypatch)
    fake = FakeEngine(services=[{"tag": "NF", "has_search": True, "auth_methods": ["cookies"]}])
    web.sonarr_sync.set_engine(fake)
    web.COORDINATOR.runs_dir().mkdir()
    web.write_atomic(web.COORDINATOR.runs_dir() / "1.json", '{"service":"NF","ended":"2","outcome":"downloaded"}')
    result = json.loads(asyncio.run(web.recheck_status(SimpleNamespace(query={"services": "1"}))).text)
    assert result["tv"]["services"] == ["NF"] and result["movies"]["services"] == []
    calls = [c[0] for c in fake.calls]
    assert calls.count("catalogue.list_services") == calls.count("auth.list_profiles") == 1


def test_warm_catalogue_skips_thread_until_module_replacement(monkeypatch):
    from downstream.downloader.core import services
    from downstream.downloader.core.api import service_catalogue
    from downstream.downloader.core.engine._catalogue import EmbeddedCatalogue

    async def run(_name, operation, *, policy):
        return await operation(SimpleNamespace(services=None, admin=False, allows=lambda *_: False))

    catalogue = EmbeddedCatalogue(SimpleNamespace(run=run))
    monkeypatch.setattr(services.Services, "get_tags", lambda: ["DEMO"])
    monkeypatch.setattr(service_catalogue, "SERVICE_DETAILS", {})
    monkeypatch.setitem(services.MODULES, "DEMO", SimpleNamespace(AUTH_METHODS=["cookies"]))
    calls = []
    original = asyncio.to_thread

    async def dispatch(fn, *args):
        calls.append(fn)
        return await original(fn, *args)

    monkeypatch.setattr(asyncio, "to_thread", dispatch)
    cold = asyncio.run(catalogue.list_services())
    assert cold.services[0]["auth_methods"] == ["cookies"]
    assert asyncio.run(catalogue.list_services()) == cold and len(calls) == 1
    monkeypatch.setitem(services.MODULES, "DEMO", SimpleNamespace(AUTH_METHODS=["pairing"]))
    assert asyncio.run(catalogue.list_services()).services[0]["auth_methods"] == ["pairing"]
    assert len(calls) == 2


@pytest.mark.parametrize("client", ["sonarr", "radarr"])
async def test_arr_connections_reuse_transport_without_replaying_cookies(client):
    from aiohttp.test_utils import TestServer
    from downstream.web import radarr, sonarr

    seen = []

    async def answer(request):
        seen.append((request.transport, request.headers["X-Api-Key"], request.headers.get("Cookie")))
        response = aiohttp.web.json_response({"version": "1"})
        response.set_cookie("session", "unused")
        return response

    app = aiohttp.web.Application()
    app.router.add_get("/{path:.*}", answer)
    lookup = sonarr.sonarr_status if client == "sonarr" else radarr.radarr_status
    async with TestServer(app) as server:
        url = str(server.make_url("/"))
        assert await asyncio.to_thread(lambda: [lookup(url, key) for key in ("one", "two")]) == ["1", "1"]
    assert seen[0][0] is seen[1][0]
    assert [row[1:] for row in seen] == [("one", None), ("two", None)]


def test_counts_reads_one_consistent_inbox(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    calls = []

    def read():
        calls.append(1)
        return {"items": [{"at": "2", "action": {"kind": "confirm-audio"}}, {"at": "3"}]}

    monkeypatch.setattr(web.sonarr_sync, "read_inbox", read)
    counts = json.loads(asyncio.run(web.counts(None)).text)
    assert (counts["audio_questions"], counts["unread"], len(calls)) == (1, 2, 1)


def test_idle_sonarr_watcher_only_starts_workers_for_pending_events(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    coord = web.COORDINATOR
    queue = web.event_queue(coord)
    workers = []
    tick = 0

    async def advance(_):
        nonlocal tick
        tick += 1
        if tick == 2:
            queue.configure("url", "key")
        if tick == 4:
            assert queue.accept("url", "key", {"eventType": "Download"})
        if tick == 7:
            raise asyncio.CancelledError

    async def dispatch(fn, coordinator):
        workers.append(tick)
        if tick == 5:  # A busy sweep left the first attempt pending without changing the file.
            generation = queue.pending()
            assert generation is not None
            queue.complete(generation)
        return False

    monkeypatch.setattr(web.asyncio, "sleep", advance)
    monkeypatch.setattr(web, "_run_in_daemon_thread", dispatch)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(web.watch_sonarr_events(coord))
    assert workers == [4, 5]


def test_recheck_status_starts_both_libraries_before_waiting_for_either(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    started = set()
    ready = asyncio.Event()

    async def services(coord, library, config):
        started.add(library)
        if len(started) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=1)
        return [library], {}

    monkeypatch.setattr(web, "_library_services", services)
    result = json.loads(asyncio.run(web.recheck_status(SimpleNamespace(query={"services": "1"}))).text)
    assert result["tv"]["services"] == ["tv"]
    assert result["movies"]["services"] == ["movies"]


def test_run_response_refreshes_on_queue_active_retry_and_disk_changes(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    coord = web.COORDINATOR
    coord.runs_dir().mkdir()
    path = coord.runs_dir() / "one.json"
    web.write_atomic(path, '{"id":"one","episodeId":1}')
    request = SimpleNamespace(query={})

    def history():
        return asyncio.run(web.runs(request)).body

    first = history()
    assert history() is first
    assert json.loads(first)[0]["outcome"] == "interrupted"
    coord.active_runs.add("one")
    assert json.loads(history())[0]["outcome"] == "running"
    coord.waiting["two"] = {"id": "two", "paused": False}
    assert json.loads(history())[0]["paused"] is False
    coord.waiting["two"]["paused"] = True
    assert json.loads(history())[0]["paused"] is True
    web.write_atomic(web._deferred_file(coord), '[{"episode":1,"at":123}]')
    assert json.loads(history())[1]["retry_at"] == 123
    web.sonarr_sync.write_run_card("one", {"id": "one", "ended": "now", "outcome": "failed"})
    assert json.loads(history())[1]["outcome"] == "failed"


def test_config_response_and_used_services_refresh_with_inputs(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    entries = [{"tag": "NF"}]

    async def catalogue(request):
        return entries

    monkeypatch.setattr(web, "_async_all_services", catalogue)

    def saved():
        return asyncio.run(web.saved_config(SimpleNamespace())).body

    web.write_config({"series": {1: {"service": "NF", "title": "one"}}})
    first = saved()
    assert saved() is first
    assert web.services_in_use() == ["NF"]
    entries.append({"tag": "STAN"})
    assert json.loads(saved())["services"] == ["NF", "STAN"]
    web.write_config({"series": {1: {"service": "STAN", "title": "two"}}})
    assert json.loads(saved())["config"]["series"]["1"]["service"] == "STAN"
    assert web.services_in_use() == ["STAN"]
    web.write_atomic(tmp_path / "backup_offsite.json", '{"ok":true}')
    assert json.loads(saved())["backups"]["offsite"] == {"ok": True}


def test_options_convert_accepts_frozen_tuple_lists():
    from downstream.web import options

    assert options.convert(("a", "b"), "list") == ["a", "b"]
    assert options.convert(("1080p", "720p"), "int_list") == [1080, 720]


async def test_missing_reads_concurrently_offline_as_series_are_added_filled_and_removed(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {"settings": {"sonarr_url": "https://first"}, "series": {1: {"managed": True}, 2: {"managed": True}}}
    )
    target = web.COORDINATOR.sonarr_target()
    fake = web.sonarr.FakeSonarr()
    web.sonarr_sync.set_sonarr(fake)
    cache = web.episode_cache.Episodes(web.COORDINATOR.state_db(), fake.episodes)
    shelf = SimpleNamespace(read=AsyncMock(return_value=None))
    request = SimpleNamespace(query={}, app={web.catalogue.SHELVES: {"tv": shelf}, web.episode_cache.CACHE: cache})

    async def read():
        result = json.loads((await web.missing(request)).text)
        return [item["episodeId"] for item in result["items"]], result["incomplete"]

    assert await read() == ([], True)
    shelf.read.assert_awaited_once_with(cached_only=True)
    series = [{"id": 10, "tvdbId": 1, "title": "Winter"}]
    versions = {"10": "1:a"}
    shelf.read.return_value = {"series": series, "versions": versions}
    assert await read() == ([], True)
    episode = {"id": 101, "seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2026-10-01T09:00:00Z"}
    cache.save(cache.key(target, 10), [episode], "1:a")
    assert await asyncio.gather(*(read() for _ in range(5))) == [([101], False)] * 5

    series.append({"id": 20, "tvdbId": 2, "title": "Autumn"})
    versions["20"] = "2:a"
    assert await read() == ([101], True)
    cache.save(cache.key(target, 20), [{**episode, "id": 201}], "2:a")
    assert await read() == ([201, 101], False)
    versions["10"] = "1:b"
    assert await read() == ([201, 101], True)
    series.pop(0)
    assert await read() == ([201], False)
    assert fake.calls == []


async def test_missing_returns_complete_empty_list_when_sonarr_is_unconfigured(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    series = {"id": 10, "tvdbId": 1, "title": "Winter", "monitored": True}
    episode = _catchup_episode(1)
    fake = web.sonarr.FakeSonarr(series=[series], episodes=[episode])
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        request = SimpleNamespace(query={}, app=app)
        assert json.loads((await web.missing(request)).text) == {"items": [], "incomplete": False}
        assert fake.calls == []

        web.write_config({"settings": {"sonarr_url": "https://first"}, "series": {1: {"managed": True}}})
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.episode_cache.CACHE].refresh()
        populated = json.loads((await web.missing(request)).text)
        assert [row["episodeId"] for row in populated["items"]] == [101]
        assert not populated["incomplete"]

        web.write_config({"settings": {"sonarr_url": ""}, "series": {1: {"managed": True}}})
        assert json.loads((await web.missing(request)).text) == {"items": [], "incomplete": False}
        assert app[web.catalogue.SHELVES]["tv"].current is None


@pytest.mark.parametrize(
    ("changed", "incomplete"),
    [(("https://second", "a"), True), (("https://first", "b"), True), (("", ""), False)],
)
async def test_missing_discards_results_when_sonarr_changes_during_a_read(tmp_path, monkeypatch, changed, incomplete):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config({"series": {1: {"managed": True}}})
    coord = web.COORDINATOR
    target = web.sonarr.SonarrTarget("https://first", "a")
    monkeypatch.setattr(coord, "sonarr_target", lambda: target)
    cache = web.episode_cache.Episodes(coord.state_db(), Mock())
    cache.save(
        cache.key(target, 1),
        [{"id": 1, "seasonNumber": 1, "episodeNumber": 1, "airDateUtc": "2026-10-01T00:00:00Z"}],
        "1:a",
    )
    shelf = web.catalogue.Shelf(
        coord.state_db(),
        "tv",
        lambda: web.catalogue.fingerprint(target.connection_key),
        lambda: {"series": [{"id": 1, "tvdbId": 1, "title": "Old"}], "versions": {"1": "1:a"}, "art": {}},
        web.artwork.Artwork(tmp_path),
    )
    await shelf.read()
    request = SimpleNamespace(query={}, app={web.catalogue.SHELVES: {"tv": shelf}, web.episode_cache.CACHE: cache})
    assert len(json.loads((await web.missing(request)).text)["items"]) == 1
    cached = cache.cached

    def switch(*args):
        nonlocal target
        result = cached(*args)
        target = web.sonarr.SonarrTarget(*changed)
        return result

    monkeypatch.setattr(cache, "cached", switch)
    for _ in range(2):
        assert json.loads((await web.missing(request)).text) == {"items": [], "incomplete": incomplete}


async def test_schedule_and_calendar_serve_from_local_catalogue_without_upstream_calls(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    mel = ZoneInfo("Australia/Melbourne")
    web = _reload_web(tmp_path, monkeypatch)
    now = datetime(2026, 4, 5, 10, 0, tzinfo=mel).astimezone(timezone.utc)
    # 2026-04-05 is DST fall-back in Melbourne (03:00 AEDT -> 02:00 AEST, 25-hour local day):
    # midnight start is 2026-04-04T13:00:00Z, midnight end is 2026-04-05T14:00:00Z.
    late_aired = (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    # 2026-04-04 23:59:00 AEDT = 2026-04-04T12:59:00Z (previous local day)
    before_midnight = "2026-04-04T12:59:00Z"
    # 2026-04-05 00:05:00 AEDT = 2026-04-04T13:05:00Z (inside 2026-04-05)
    just_after_midnight = "2026-04-04T13:05:00Z"
    # 2026-04-05 23:30:00 AEST = 2026-04-05T13:30:00Z (24.5h after start, still inside 25h DST day)
    late_in_dst_day = "2026-04-05T13:30:00Z"
    # 2026-04-06 00:00:00 AEST = 2026-04-05T14:00:00Z (next local day, excluded from 1-day window)
    next_midnight = "2026-04-05T14:00:00Z"

    series = [
        {"id": 1, "tvdbId": 900001, "title": "Managed Show", "monitored": True},
        {"id": 2, "tvdbId": 900002, "title": "Unmanaged Show", "monitored": True},
        {"id": 3, "tvdbId": 900003, "title": "Broadcast Show", "monitored": True},
    ]
    episodes = [
        # Late missing episode of Managed Show (should appear in /api/schedule)
        {
            "id": 101,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 4,
            "title": "Late Ep",
            "airDate": "2026-04-03",
            "airDateUtc": late_aired,
            "hasFile": False,
            "monitored": True,
        },
        # Managed Show episode just before Melbourne midnight (excluded from 2026-04-05)
        {
            "id": 102,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 5,
            "title": "Before Midnight",
            "airDate": "2026-04-04",
            "airDateUtc": before_midnight,
            "hasFile": False,
            "monitored": True,
        },
        # Managed Show season finale inside DST day (23:30 AEST)
        {
            "id": 103,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 6,
            "title": "Finale Ep",
            "airDate": "2026-04-05",
            "airDateUtc": late_in_dst_day,
            "hasFile": False,
            "monitored": True,
            "finaleType": "season",
        },
        # Unmanaged Show episode just after Melbourne midnight + one at next midnight
        {
            "id": 201,
            "seriesId": 2,
            "seasonNumber": 2,
            "episodeNumber": 1,
            "title": "Unmanaged Premiere",
            "airDate": "2026-04-05",
            "airDateUtc": just_after_midnight,
            "hasFile": False,
            "monitored": True,
            "finaleType": "series",
        },
        {
            "id": 202,
            "seriesId": 2,
            "seasonNumber": 2,
            "episodeNumber": 2,
            "title": "Next Day",
            "airDate": "2026-04-06",
            "airDateUtc": next_midnight,
            "hasFile": False,
            "monitored": True,
        },
        # Broadcast Show: Sonarr date is old, custom broadcast schedules S01E01 on 2026-04-05 at 20:30 Melbourne
        {
            "id": 301,
            "seriesId": 3,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Custom Ep 1",
            "airDate": "2026-01-01",
            "airDateUtc": "2026-01-01T10:00:00Z",
            "hasFile": False,
            "monitored": True,
        },
        # Custom Ep 2 scheduled same evening with 30-min gap -> tests ReleasePlan/release_slot without live reads
        {
            "id": 302,
            "seriesId": 3,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Custom Ep 2",
            "airDate": "2026-01-02",
            "airDateUtc": "2026-01-02T10:00:00Z",
            "hasFile": False,
            "monitored": True,
        },
    ]
    web.write_config(
        {
            "settings": {
                "sonarr_url": "https://first",
                "sonarr_api_key": "k1",
                "timezone": "Australia/Melbourne",
            },
            "series": {
                900001: {
                    "managed": True,
                    "service": "ATVP",
                    "title": "managed-show",
                    "since": "2026-03-01",
                    "release_time": "21:00",
                    "release_gap": 15,
                },
                900003: {
                    "managed": True,
                    "service": "ATVP",
                    "title": "broadcast-show",
                    "since": "2026-03-01",
                    "broadcast": {
                        "from": "S01E01",
                        "start": "2026-04-05",
                        "time": "20:30",
                        "per_evening": 2,
                        "gap": 30,
                    },
                },
            },
        }
    )
    fake = web.sonarr.FakeSonarr(series=series, episodes=episodes)

    def _window_calendar(_target, start_s, end_s, *, include_unmonitored=None, include_subresources="series", **_kw):
        start_dt = web.sonarr_sync.parse_time(start_s).astimezone(timezone.utc)
        end_dt = web.sonarr_sync.parse_time(end_s).astimezone(timezone.utc)
        rows = []
        for ep in fake._episodes:
            if include_unmonitored is False and not ep.get("monitored", True):
                continue
            air = ep.get("airDateUtc")
            if air and start_dt <= web.sonarr_sync.parse_time(air).astimezone(timezone.utc) < end_dt:
                rows.append(fake._attach_subresources(ep, include_subresources))
        return rows

    fake.on_call("calendar", _window_calendar)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    fixed_dt = type(
        "FixedDateTime",
        (datetime,),
        {
            "now": classmethod(lambda cls, tz=None: now.astimezone(tz) if tz else now.replace(tzinfo=None)),
        },
    )
    monkeypatch.setattr(web, "datetime", fixed_dt)
    monkeypatch.setattr(web.sonarr_sync, "datetime", fixed_dt)
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.episode_cache.CACHE].refresh()
        fake.calls.clear()

        # Warm local snapshot: NEITHER /api/schedule NOR /api/calendar may make any upstream Sonarr call.
        sch_resp = await web.schedule(SimpleNamespace(query={}, app=app))
        cal_resp = await web.calendar(SimpleNamespace(query={"start": "2026-04-05", "days": "1"}, app=app))
        assert fake.calls == [], f"expected zero upstream Sonarr calls, got {fake.calls}"

        sch = json.loads(sch_resp.text)
        assert [item["episodeId"] for item in sch["missing"]] == [101, 102]

        cal = json.loads(cal_resp.text)
        by_id = {item["episodeId"]: item for item in cal}
        # Exact DST day boundaries: 102 (before midnight) & 202 (next midnight) excluded; 103, 201, 301, 302 included.
        assert set(by_id) == {103, 201, 301, 302}
        assert by_id[103]["finale"] == "season"
        assert by_id[103]["managed"] is True
        assert by_id[201]["managed"] is False
        assert by_id[201]["finale"] == "series"
        # Custom broadcast in Melbourne AEST (after 03:00 DST fall-back -> +10:00): 20:30 and 21:00.
        assert by_id[301]["release"] == "2026-04-05T20:30:00+10:00"
        assert by_id[302]["release"] == "2026-04-05T21:00:00+10:00"

        # Parity check against live fallback (no shelves/cache attached): identical output for both endpoints.
        live_sch = json.loads((await web.schedule(SimpleNamespace(query={}, app={}))).text)
        live_cal = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-04-05", "days": "1"}, app={}))).text
        )
        assert sch == live_sch
        assert cal == live_cal

        # Spring-forward DST check (2026-10-04: 02:00 AEST -> 03:00 AEDT, 23-hour day)
        # 2026-10-04 00:00 AEST = 2026-10-03T14:00:00Z; 2026-10-05 00:00 AEDT = 2026-10-04T13:00:00Z.
        # Operational due_releases and calendar_episodes must remain live!
        fake.calls.clear()
        web.calendar_episodes(web.series_by_id(web.read_config()), now - timedelta(days=1), now + timedelta(days=1))
        assert any(call[0] == "calendar" for call in fake.calls)
        fake.calls.clear()
        web.due_releases(now)
        assert any(call[0] == "calendar" for call in fake.calls)


async def test_schedule_and_calendar_reflect_background_updates_survive_outage_and_isolate_connections(
    tmp_path, monkeypatch
):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    mel = ZoneInfo("Australia/Melbourne")
    web = _reload_web(tmp_path, monkeypatch)
    now = datetime(2026, 10, 4, 10, 0, tzinfo=mel).astimezone(timezone.utc)
    # 2026-10-04 is DST spring-forward in Melbourne (02:00 AEST -> 03:00 AEDT, 23-hour local day):
    # start = 2026-10-03T14:00:00Z, end = 2026-10-04T13:00:00Z.
    late_aired = (now - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    day1_aired = "2026-10-04T12:30:00Z"  # 2026-10-04 23:30 AEDT (inside 23h DST day)
    day2_aired = "2026-10-04T13:00:00Z"  # 2026-10-05 00:00 AEDT (next local day)

    series = [
        {"id": 1, "tvdbId": 900001, "title": "First Show", "monitored": True},
        {"id": 2, "tvdbId": 900002, "title": "Second Show", "monitored": True},
    ]
    episodes = [
        {
            "id": 101,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Late One",
            "airDate": "2026-10-03",
            "airDateUtc": late_aired,
            "hasFile": False,
            "monitored": True,
        },
        {
            "id": 102,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Tonight",
            "airDate": "2026-10-04",
            "airDateUtc": day1_aired,
            "hasFile": False,
            "monitored": True,
        },
        {
            "id": 201,
            "seriesId": 2,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Unmanaged Ep",
            "airDate": "2026-10-04",
            "airDateUtc": day1_aired,
            "hasFile": False,
            "monitored": True,
        },
        {
            "id": 202,
            "seriesId": 2,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Unmanaged Finale",
            "airDate": "2026-10-06",
            "airDateUtc": "2026-10-06T09:00:00Z",
            "hasFile": False,
            "monitored": True,
            "finaleType": "season",
        },
    ]
    web.write_config(
        {
            "settings": {
                "sonarr_url": "https://first",
                "sonarr_api_key": "k1",
                "timezone": "Australia/Melbourne",
            },
            "series": {
                900001: {"managed": True, "service": "ATVP", "title": "first-show", "since": "2026-09-01"},
            },
        }
    )
    fake = web.sonarr.FakeSonarr(series=series, episodes=episodes)

    def _window_calendar(_target, start_s, end_s, *, include_unmonitored=None, include_subresources="series", **_kw):
        start_dt = web.sonarr_sync.parse_time(start_s).astimezone(timezone.utc)
        end_dt = web.sonarr_sync.parse_time(end_s).astimezone(timezone.utc)
        rows = []
        for ep in fake._episodes:
            if include_unmonitored is False and not ep.get("monitored", True):
                continue
            air = ep.get("airDateUtc")
            if air and start_dt <= web.sonarr_sync.parse_time(air).astimezone(timezone.utc) < end_dt:
                rows.append(fake._attach_subresources(ep, include_subresources))
        return rows

    fake.on_call("calendar", _window_calendar)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    fixed_dt = type(
        "FixedDateTime",
        (datetime,),
        {
            "now": classmethod(lambda cls, tz=None: now.astimezone(tz) if tz else now.replace(tzinfo=None)),
        },
    )
    monkeypatch.setattr(web, "datetime", fixed_dt)
    monkeypatch.setattr(web.episode_cache, "datetime", fixed_dt)
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.episode_cache.CACHE].refresh_calendar(force=True)
        await app[web.episode_cache.CACHE].refresh()

        cal_before = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-04", "days": "1"}, app=app))).text
        )
        assert {item["episodeId"] for item in cal_before} == {102, 201}
        sch_before = json.loads((await web.schedule(SimpleNamespace(query={}, app=app))).text)
        assert [item["episodeId"] for item in sch_before["missing"]] == [101]

        # Mutate monitoring, file status, and air date in Sonarr without changing series counts.
        fake._episodes[0]["hasFile"] = True  # ep 101 now has a file
        fake._episodes[1]["airDateUtc"] = day2_aired  # ep 102 moved across DST midnight to Oct 5
        fake._episodes[1]["airDate"] = "2026-10-05"
        fake._episodes[2]["monitored"] = False  # ep 201 unmonitored

        # Next background refresh updates the local snapshot.
        await app[web.catalogue.SHELVES]["tv"].read(refresh=True)
        await app[web.episode_cache.CACHE].refresh_calendar(force=True)
        await app[web.episode_cache.CACHE].refresh()
        fake.calls.clear()

        sch_after = json.loads((await web.schedule(SimpleNamespace(query={}, app=app))).text)
        assert sch_after["missing"] == []
        cal_day1 = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-04", "days": "1"}, app=app))).text
        )
        assert cal_day1 == []
        cal_day2 = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-05", "days": "1"}, app=app))).text
        )
        assert [item["episodeId"] for item in cal_day2] == [102]
        assert fake.calls == []

        # Outage: Sonarr fails, last snapshot is still served for both endpoints.
        err = web.sonarr.SonarrError("Sonarr unreachable")
        fake.set_error("calendar", err)
        fake.set_error("series_list", err)
        fake.set_error("episodes", err)
        await app[web.episode_cache.CACHE].refresh_calendar(force=True)
        await app[web.episode_cache.CACHE].refresh()
        fake.calls.clear()
        assert json.loads((await web.schedule(SimpleNamespace(query={}, app=app))).text)["missing"] == []
        cal_outage = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-05", "days": "1"}, app=app))).text
        )
        assert [item["episodeId"] for item in cal_outage] == [102]
        assert fake.calls == []

        # Outage after process restart: fresh Shelf and Episodes read SQLite snapshot with zero upstream calls.
        db = coord.state_db()
        db.close()
        restarted_shelf = web.catalogue.Shelf(
            db,
            "tv",
            lambda: web.catalogue.fingerprint(coord.sonarr_target().connection_key),
            Mock(),
            app[web.artwork.CACHE],
        )
        restarted_app = {
            web.catalogue.SHELVES: {"tv": restarted_shelf},
            web.episode_cache.CACHE: web.episode_cache.Episodes(db, fake.episodes),
        }
        fake.calls.clear()
        assert json.loads((await web.schedule(SimpleNamespace(query={}, app=restarted_app))).text)["missing"] == []
        cal_restarted = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-05", "days": "1"}, app=restarted_app))).text
        )
        assert [item["episodeId"] for item in cal_restarted] == [102]
        assert fake.calls == []

        # Half-backfilled library: unmanaged series absent from episodes.v2 is still served from calendar.v1.
        cache = app[web.episode_cache.CACHE]
        unmanaged_key = cache.key(coord.sonarr_target(), 2)
        db.delete_cache_entry(web.episode_cache.ROWS, unmanaged_key)
        db.delete_cache_entry(web.episode_cache.INDEX, unmanaged_key)
        fake.calls.clear()
        cal_half = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-06", "days": "1"}, app=app))).text
        )
        assert [item["episodeId"] for item in cal_half] == [202]
        assert cal_half[0]["managed"] is False
        assert cal_half[0]["finale"] == "season"
        assert fake.calls == []
        assert unmanaged_key in cache.refresh_requested

        # Mid-read Sonarr connection change aborts with 503 and never serves old rows or queues stale refreshes.
        original_target = coord.sonarr_target
        switched = web.sonarr.SonarrTarget("https://switched", "k-next")
        current_target = [original_target()]
        monkeypatch.setattr(coord, "sonarr_target", lambda: current_target[0])
        orig_cached = cache.cached_with_saved

        def switch_mid_read(*args):
            result = orig_cached(*args)
            current_target[0] = switched
            return result

        monkeypatch.setattr(cache, "cached_with_saved", switch_mid_read)
        cache.refresh_requested.clear()
        with pytest.raises(aiohttp.web.HTTPServiceUnavailable):
            await web.schedule(SimpleNamespace(query={}, app=app))
        current_target[0] = original_target()
        with pytest.raises(aiohttp.web.HTTPServiceUnavailable):
            await web.calendar(SimpleNamespace(query={"start": "2026-10-05", "days": "1"}, app=app))
        assert cache.refresh_requested == set()
        monkeypatch.setattr(cache, "cached_with_saved", orig_cached)
        monkeypatch.setattr(coord, "sonarr_target", original_target)

        # Connection change: old rows must NEVER be served (with new Sonarr unreachable -> 502).
        web.write_config(
            {
                "settings": {
                    "sonarr_url": "https://second",
                    "sonarr_api_key": "k2",
                    "timezone": "Australia/Melbourne",
                },
                "series": {
                    900001: {"managed": True, "service": "ATVP", "title": "first-show", "since": "2026-09-01"},
                },
            }
        )
        with pytest.raises(aiohttp.web.HTTPBadGateway):
            await web.schedule(SimpleNamespace(query={}, app=app))
        with pytest.raises(aiohttp.web.HTTPBadGateway):
            await web.calendar(SimpleNamespace(query={"start": "2026-10-05", "days": "1"}, app=app))


async def test_release_gap_plan_overlays_fresher_calendar_snapshot_without_upstream_calls(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    mel = ZoneInfo("Australia/Melbourne")
    web = _reload_web(tmp_path, monkeypatch)
    now = datetime(2026, 10, 4, 10, 0, tzinfo=mel).astimezone(timezone.utc)
    series = [{"id": 1, "tvdbId": 900010, "title": "Double Bill", "monitored": True}]
    episodes = [
        {
            "id": 400,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Old Outside Window",
            "airDate": "2026-01-01",
            "airDateUtc": "2026-01-01T09:00:00Z",
            "hasFile": True,
            "monitored": True,
        },
        {
            "id": 401,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "First Tonight",
            "airDate": "2026-10-04",
            "airDateUtc": "2026-10-04T09:00:00Z",  # 20:00 AEDT
            "hasFile": False,
            "monitored": True,
        },
        {
            "id": 402,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 3,
            "title": "Moved To Same Evening",
            "airDate": "2026-10-05",
            "airDateUtc": "2026-10-05T09:00:00Z",  # initially 20:00 AEDT next day
            "hasFile": False,
            "monitored": True,
        },
    ]
    web.write_config(
        {
            "settings": {
                "sonarr_url": "https://first",
                "sonarr_api_key": "k1",
                "timezone": "Australia/Melbourne",
            },
            "series": {
                900010: {
                    "managed": True,
                    "service": "ATVP",
                    "title": "double-bill",
                    "since": "2026-09-01",
                    "release_time": "21:00",
                    "release_gap": 30,
                },
            },
        }
    )
    fake = web.sonarr.FakeSonarr(series=series, episodes=episodes)

    def _window_calendar(_target, start_s, end_s, *, include_unmonitored=None, include_subresources="series", **_kw):
        start_dt = web.sonarr_sync.parse_time(start_s).astimezone(timezone.utc)
        end_dt = web.sonarr_sync.parse_time(end_s).astimezone(timezone.utc)
        rows = []
        for ep in fake._episodes:
            if include_unmonitored is False and not ep.get("monitored", True):
                continue
            air = ep.get("airDateUtc")
            if air and start_dt <= web.sonarr_sync.parse_time(air).astimezone(timezone.utc) < end_dt:
                rows.append(fake._attach_subresources(ep, include_subresources))
        return rows

    fake.on_call("calendar", _window_calendar)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    fixed_dt = type(
        "FixedDateTime",
        (datetime,),
        {
            "now": classmethod(lambda cls, tz=None: now.astimezone(tz) if tz else now.replace(tzinfo=None)),
        },
    )
    monkeypatch.setattr(web, "datetime", fixed_dt)
    monkeypatch.setattr(web.sonarr_sync, "datetime", fixed_dt)
    monkeypatch.setattr(web.episode_cache, "datetime", fixed_dt)
    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.episode_cache.CACHE].refresh()

        # Move episode 402 onto 2026-10-04 (same evening as 401) and refresh ONLY calendar.v1,
        # so calendar.v1 is fresher than episodes.v2.
        fake._episodes[2]["airDate"] = "2026-10-04"
        fake._episodes[2]["airDateUtc"] = "2026-10-04T09:30:00Z"  # 20:30 AEDT same evening
        await app[web.episode_cache.CACHE].refresh_calendar(force=True)
        fake.calls.clear()

        cal = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-04", "days": "1"}, app=app))).text
        )
        assert fake.calls == []
        by_id = {item["episodeId"]: item for item in cal}
        assert by_id[401]["release"] == "2026-10-04T21:00:00+11:00"
        assert by_id[402]["release"] == "2026-10-04T21:30:00+11:00"

        # Parity check against live fallback.
        live_cal = json.loads(
            (await web.calendar(SimpleNamespace(query={"start": "2026-10-04", "days": "1"}, app={}))).text
        )
        assert cal == live_cal


async def test_upgrades_reads_local_episode_snapshot_without_upstream_calls(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    profiles = web.stream_profiles.templates()
    config = {
        **profiles,
        "settings": {"sonarr_url": "https://first", "sonarr_api_key": "k1"},
        "series": {
            900001: {"service": "ATVP", "title": "show-one", "ladder": "1080p Balanced"},
            900002: {"service": "DSNP", "title": "show-two", "ladder": "1080p Balanced"},
        },
    }
    web.write_config(config)
    series = [
        {
            "id": 1,
            "tvdbId": 900001,
            "title": "Harbor Lights",
            "monitored": True,
            "statistics": {"totalEpisodeCount": 2, "episodeCount": 2, "episodeFileCount": 2, "sizeOnDisk": 2000},
        },
        {
            "id": 2,
            "tvdbId": 900002,
            "title": "The Long Field",
            "monitored": True,
            "statistics": {"totalEpisodeCount": 1, "episodeCount": 1, "episodeFileCount": 1, "sizeOnDisk": 1000},
        },
    ]
    episodes = [
        {
            "id": 1001,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Ep 1",
            "hasFile": True,
            "episodeFileId": 1501,
            "monitored": True,
        },
        {
            "id": 1002,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Ep 2",
            "hasFile": True,
            "episodeFileId": 1502,
            "monitored": True,
        },
        {
            "id": 2001,
            "seriesId": 2,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Ep 1",
            "hasFile": True,
            "episodeFileId": 2501,
            "monitored": True,
        },
    ]
    fake = web.sonarr.FakeSonarr(series=series, episodes=episodes)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    checked = "2026-10-08T00:55:36+00:00"
    parsed_cfg = web.series_by_id(web.read_config())
    stamp_1 = web.profile_fingerprint(parsed_cfg["series"][900001], parsed_cfg)
    find_1 = {
        "episodeId": 1001,
        "tvdbId": 900001,
        "sxxeyy": "S01E01",
        "episodeFileId": 1501,
        "decision": {"score": 900},
        "profile_stamp": stamp_1,
    }
    find_2 = {"episodeId": 2001, "tvdbId": 900002, "sxxeyy": "S01E01", "episodeFileId": 2501}
    web.write_atomic(
        web.UPGRADES_FILE,
        json.dumps({"checked": checked, "items": [find_1, find_2], "scanned": [900001, 900002]}),
    )

    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.episode_cache.CACHE].refresh()
        fake.calls.clear()

        for _ in range(3):
            resp = await web.upgrades(SimpleNamespace(query={}, app=app))
            body = json.loads(resp.text)
            assert [item["episodeId"] for item in body["items"]] == [1001, 2001]

        per_series = json.loads((await web.upgrades(SimpleNamespace(query={"tvdb": "900001"}, app=app))).text)
        assert [item["episodeId"] for item in per_series["items"]] == [1001]
        assert per_series["scanned"] is True
        assert fake.calls == [], f"expected zero upstream Sonarr calls, got {fake.calls}"

        monkeypatch.setattr(
            web,
            "run_cards",
            lambda: [{"instance": "", "tvdbId": 900002, "sxxeyy": "S01E01", "outcome": "running"}],
        )
        movie_item = {"kind": "movie", "tmdbId": 603, "movieFileId": 42, "running": False}
        monkeypatch.setattr(web, "_movie_upgrade_items", AsyncMock(return_value=[movie_item]))
        body = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        by_key = {(i.get("kind", "tv"), i.get("episodeId") or i.get("tmdbId")): i for i in body["items"]}
        assert by_key[("tv", 1001)]["running"] is False
        assert by_key[("tv", 2001)]["running"] is True
        assert by_key[("movie", 603)] == movie_item
        assert json.loads((await web.upgrades(SimpleNamespace(query={"tvdb": "900001"}, app=app))).text)["items"] == [
            {**find_1, "running": False}
        ]

        config["series"][900001]["ladder"] = "4K HDR"
        web.write_config(config)
        after_profile = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i.get("episodeId") for i in after_profile["items"] if i.get("kind") != "movie"] == [2001]
        assert fake.calls == []


async def test_upgrades_syncs_replacement_and_deletion_while_live_replace_refuses_stale_file_ids(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {
            "settings": {"sonarr_url": "https://first", "sonarr_api_key": "k1"},
            "series": {
                900001: {"service": "ATVP", "title": "show-one"},
                900002: {"service": "DSNP", "title": "show-two"},
            },
        }
    )
    series = [
        {
            "id": 1,
            "tvdbId": 900001,
            "title": "Harbor Lights",
            "monitored": True,
            "statistics": {"totalEpisodeCount": 2, "episodeCount": 2, "episodeFileCount": 2, "sizeOnDisk": 2000},
        },
        {
            "id": 2,
            "tvdbId": 900002,
            "title": "The Long Field",
            "monitored": True,
            "statistics": {"totalEpisodeCount": 2, "episodeCount": 2, "episodeFileCount": 2, "sizeOnDisk": 2000},
        },
    ]
    episodes = [
        {
            "id": 1001,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Ep 1",
            "hasFile": True,
            "episodeFileId": 1501,
            "monitored": True,
        },
        {
            "id": 1002,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Ep 2",
            "hasFile": True,
            "episodeFileId": 1502,
            "monitored": True,
        },
        {
            "id": 2001,
            "seriesId": 2,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Ep 1",
            "hasFile": True,
            "episodeFileId": 2501,
            "monitored": True,
        },
        {
            "id": 2002,
            "seriesId": 2,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Ep 2",
            "hasFile": True,
            "episodeFileId": 2502,
            "monitored": True,
        },
    ]
    fake = web.sonarr.FakeSonarr(series=series, episodes=episodes)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())
    monkeypatch.setattr(web, "cdm_refusal", lambda ids: "")
    monkeypatch.setattr(web, "still_on_serve", lambda ids: "")
    started = []
    monkeypatch.setattr(web, "run_sync", lambda ids, **kw: started.append((list(ids), kw.get("replace", False))))

    checked = "2026-10-08T00:55:36+00:00"
    finds = [
        {"episodeId": 1001, "tvdbId": 900001, "sxxeyy": "S01E01", "episodeFileId": 1501},
        {"episodeId": 1002, "tvdbId": 900001, "sxxeyy": "S01E02", "episodeFileId": 1502},
        {"episodeId": 2001, "tvdbId": 900002, "sxxeyy": "S01E01", "episodeFileId": 2501},
        {"episodeId": 2002, "tvdbId": 900002, "sxxeyy": "S01E02"},
    ]
    web.write_atomic(web.UPGRADES_FILE, json.dumps({"checked": checked, "items": finds}))

    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.episode_cache.CACHE].refresh()
        fake.calls.clear()

        fake._episodes[0]["episodeFileId"] = 1999
        fake._episodes[1]["hasFile"] = False
        fake._episodes[1]["episodeFileId"] = 0
        fake._series[0]["statistics"] = {
            "totalEpisodeCount": 2,
            "episodeCount": 2,
            "episodeFileCount": 1,
            "sizeOnDisk": 1500,
        }

        before_sync = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in before_sync["items"]] == [1001, 1002, 2001, 2002]
        assert fake.calls == []

        for ep_id, stale_file in ((1001, 1501), (1002, 1502)):
            with pytest.raises(aiohttp.web.HTTPConflict) as refused:
                await web.download(
                    SimpleNamespace(
                        json=AsyncMock(
                            return_value={
                                "episodeIds": [ep_id],
                                "replace": True,
                                "episodeFileIds": {str(ep_id): stale_file},
                            }
                        )
                    )
                )
            assert refused.value.headers["X-Admission-Code"] == "file_changed"
        assert started == []
        assert any(call[0] == "episodes" for call in fake.calls)

        fake.invalidate_series_cache()
        await app[web.catalogue.SHELVES]["tv"].read(refresh=True)
        await app[web.episode_cache.CACHE].refresh()
        fake.calls.clear()

        after_sync = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in after_sync["items"]] == [2001, 2002]
        assert fake.calls == []

        await web.download(
            SimpleNamespace(
                json=AsyncMock(
                    return_value={
                        "episodeIds": [2001],
                        "replace": True,
                        "episodeFileIds": {"2001": 2501},
                    }
                )
            )
        )
        assert started == [([2001], True)]

        cal_cache = app[web.episode_cache.CACHE]
        cal_target = coord.sonarr_target()
        coord.state_db().set_cache_entry(
            web.episode_cache.CALENDAR,
            cal_cache.calendar_key(cal_target),
            {
                "start": "2026-10-01T00:00:00+00:00",
                "end": "2026-12-31T00:00:00+00:00",
                "saved": time.time() + 60.0,
                "episodes": [
                    {
                        "id": 2001,
                        "seriesId": 2,
                        "seasonNumber": 1,
                        "episodeNumber": 1,
                        "hasFile": True,
                        "episodeFileId": 2999,
                    }
                ],
            },
        )
        fake.calls.clear()
        after_cal = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in after_cal["items"]] == [2002]
        assert fake.calls == []

        fake._series[:] = [fake._series[0]]
        fake.invalidate_series_cache()
        await app[web.catalogue.SHELVES]["tv"].read(refresh=True)
        fake.calls.clear()
        after_delete = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert after_delete["items"] == []
        assert fake.calls == []


async def test_upgrades_missing_stale_partial_errors_outage_concurrency_and_connection_change(tmp_path, monkeypatch):
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {
            "settings": {"sonarr_url": "https://first", "sonarr_api_key": "k1"},
            "series": {
                900001: {"service": "ATVP", "title": "show-one"},
                900002: {"service": "DSNP", "title": "show-two"},
            },
        }
    )
    series = [
        {
            "id": 1,
            "tvdbId": 900001,
            "title": "Show One",
            "monitored": True,
            "statistics": {"totalEpisodeCount": 1, "episodeCount": 1, "episodeFileCount": 1, "sizeOnDisk": 1000},
        },
        {
            "id": 2,
            "tvdbId": 900002,
            "title": "Show Two",
            "monitored": True,
            "statistics": {"totalEpisodeCount": 1, "episodeCount": 1, "episodeFileCount": 1, "sizeOnDisk": 1000},
        },
    ]
    episodes = [
        {
            "id": 1001,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Ep 1",
            "hasFile": True,
            "episodeFileId": 1999,
            "monitored": True,
        },
        {
            "id": 2001,
            "seriesId": 2,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Ep 1",
            "hasFile": True,
            "episodeFileId": 2501,
            "monitored": True,
        },
    ]
    fake = web.sonarr.FakeSonarr(series=series, episodes=episodes)
    web.sonarr_sync.set_sonarr(fake)
    coord = web.COORDINATOR
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    checked = "2026-10-08T00:55:36+00:00"
    find_1 = {"episodeId": 1001, "tvdbId": 900001, "sxxeyy": "S01E01", "episodeFileId": 1501}
    find_2 = {"episodeId": 2001, "tvdbId": 900002, "sxxeyy": "S01E01", "episodeFileId": 2501}
    web.write_atomic(web.UPGRADES_FILE, json.dumps({"checked": checked, "items": [find_1, find_2]}))

    app = {web.artwork.CACHE: web.artwork.Artwork(tmp_path)}
    async with asynccontextmanager(web._catalogue_context(coord))(app):
        shelf = app[web.catalogue.SHELVES]["tv"]
        cache = app[web.episode_cache.CACHE]

        cold = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in cold["items"]] == [1001, 2001]
        assert shelf.wake.is_set()
        assert fake.calls == []

        await shelf.read()
        cache.ready.clear()
        fake.calls.clear()
        no_rows = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in no_rows["items"]] == [1001, 2001]
        assert cache.ready.is_set()
        target = coord.sonarr_target()
        assert cache.refresh_requested == {cache.key(target, "1"), cache.key(target, "2")}
        assert fake.calls == []

        def partial_episodes(_t, *, series_id=None, **_kw):
            if str(series_id) == "2":
                raise web.sonarr.SonarrError("series 2 temporary 500")
            return [dict(ep) for ep in fake._episodes if str(ep["seriesId"]) == str(series_id)]

        fake.on_call("episodes", partial_episodes)
        await cache.refresh()
        fake.calls.clear()
        partial = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in partial["items"]] == [2001]
        assert cache.key(target, "2") in cache.refresh_requested
        assert fake.calls == []

        fake._handlers.pop("episodes", None)
        await cache.refresh()
        fake.calls.clear()
        concurrent = await asyncio.gather(*(web.upgrades(SimpleNamespace(query={}, app=app)) for _ in range(5)))
        assert [[i["episodeId"] for i in json.loads(r.text)["items"]] for r in concurrent] == [[2001]] * 5
        assert fake.calls == []

        future_checked = "2099-01-01T00:00:00+00:00"
        fresh_find = {"episodeId": 2001, "tvdbId": 900002, "sxxeyy": "S01E01", "episodeFileId": 2600}
        web.write_atomic(web.UPGRADES_FILE, json.dumps({"checked": future_checked, "items": [fresh_find]}))
        cache.ready.clear()
        stale_read = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in stale_read["items"]] == [2001]
        assert cache.key(target, "2") in cache.refresh_requested
        assert fake.calls == []

        web.write_atomic(web.UPGRADES_FILE, json.dumps({"checked": checked, "items": [find_1, find_2]}))
        fake.set_error("episodes", web.sonarr.SonarrError("sonarr offline"))
        fake.set_error("series_list", web.sonarr.SonarrError("sonarr offline"))
        db = coord.state_db()
        db.close()
        restarted_shelf = web.catalogue.Shelf(
            db,
            "tv",
            lambda: web.catalogue.fingerprint(coord.sonarr_target().connection_key),
            Mock(),
            app[web.artwork.CACHE],
        )
        restarted_app = {
            web.catalogue.SHELVES: {"tv": restarted_shelf},
            web.episode_cache.CACHE: web.episode_cache.Episodes(db, fake.episodes),
        }
        fake.calls.clear()
        outage = json.loads((await web.upgrades(SimpleNamespace(query={}, app=restarted_app))).text)
        assert [i["episodeId"] for i in outage["items"]] == [2001]
        assert fake.calls == []

        original_target = coord.sonarr_target
        switched = web.sonarr.SonarrTarget("https://second", "k2")
        current_target = [original_target()]
        monkeypatch.setattr(coord, "sonarr_target", lambda: current_target[0])
        orig_cached = cache.cached_with_saved

        def switch_mid_read(*args):
            result = orig_cached(*args)
            current_target[0] = switched
            return result

        monkeypatch.setattr(cache, "cached_with_saved", switch_mid_read)
        with pytest.raises(aiohttp.web.HTTPServiceUnavailable):
            await web.upgrades(SimpleNamespace(query={}, app=app))
        monkeypatch.setattr(cache, "cached_with_saved", orig_cached)
        monkeypatch.setattr(coord, "sonarr_target", original_target)

        web.write_config({"settings": {"sonarr_url": "https://second", "sonarr_api_key": "k2"}})
        shelf.wake.clear()
        fake.calls.clear()
        repointed = json.loads((await web.upgrades(SimpleNamespace(query={}, app=app))).text)
        assert [i["episodeId"] for i in repointed["items"]] == [1001, 2001]
        assert shelf.wake.is_set()
        assert fake.calls == []
