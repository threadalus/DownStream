"""Exhaustive ADR 0004 contract: warm browsing GET routes must never call live Sonarr or Radarr.

Past regressions (#776, #785, #863, #888, #892) each slipped in when a library
or activity GET handler fell back to live Sonarr/Radarr calls instead of reading
DownStream's local SQLite catalogue and episode cache.

Every GET route in `downstream.web.web.UI_ROUTES` must be classified below:
- `LOCAL_CATALOGUE_READ_ROUTES`: hit against a real `build_app()` with a warm
  local catalogue and poisoned Sonarr/Radarr clients; any live upstream call
  fails the test.
- `NON_CATALOGUE_GET_ROUTES`: explicit allowlist for static assets, streams,
  settings/downloader endpoints, and explicit live-refresh routes.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from aiohttp import web as aiohttp_web
from aiohttp.test_utils import TestClient, TestServer

from downstream.downloader.core.engine import FakeEngine

# Every library / browsing / dashboard GET route in UI_ROUTES -> concrete request path to exercise.
LOCAL_CATALOGUE_READ_ROUTES: dict[str, str] = {
    "/api/state": "/api/state",
    "/api/movies": "/api/movies",
    "/api/series/{series_id:\\d+}/episodes": "/api/series/1/episodes",
    "/api/missing": "/api/missing",
    "/api/upgrades": "/api/upgrades",
    "/api/upgrades/groups": "/api/upgrades/groups",
    "/api/schedule": "/api/schedule",
    "/api/calendar": "/api/calendar?start={today}&days=7",
    "/api/languages": "/api/languages",
    "/api/stats": "/api/stats",
    "/api/counts": "/api/counts",
    "/api/busy": "/api/busy",
    "/api/runs": "/api/runs",
    "/api/ui/health": "/api/ui/health",
    "/api/probe/{tvdb:\\d+}": "/api/probe/900001",
    "/api/series/{tvdb:\\d+}/release": "/api/series/900001/release",
    "/api/series/{tvdb:\\d+}/availability": "/api/series/900001/availability",
    "/api/leftovers": "/api/leftovers",
    "/api/notifications/sent": "/api/notifications/sent",
    "/api/availability/rechecks": "/api/availability/rechecks",
    "/api/inbox": "/api/inbox",
}

# Explicit allowlist for non-catalogue GET routes in UI_ROUTES (each with its reason).
NON_CATALOGUE_GET_ROUTES: dict[str, str] = {
    "/": "SPA HTML shell",
    "/assets/{asset:[^/]+}": "Built Vite static asset",
    "/artwork/{key}": "Cached artwork bytes served by artwork.serve",
    "/health": "Process health probe",
    "/api/session": "UI authentication session status",
    "/api/ui/config": "Saved local downstream.yaml UI config",
    "/api/changelog": "Bundled CHANGELOG.md release notes",
    "/api/push/key": "Local VAPID public key",
    "/api/cookies": "Local cookie file status",
    "/api/services/{tag}": "Local service adapter option metadata",
    "/api/profiles/{service}": "Local streaming profile metadata for one service",
    "/api/downloader/settings": "Local downloader settings file",
    "/api/cdm": "Local CDM device inventory",
    "/api/cdm/routes": "Local CDM routing table",
    "/api/jobs/{batch}/options": "Local queued job options",
    "/api/runs/{run_id}/diagnostic": "Local diagnostic report for one run",
    "/api/log": "Live sync log stream",
    "/api/terminal": "Live terminal WebSocket",
    "/api/runs/live": "Live SSE stream of active runs",
    "/api/downloader/log": "Live downloader log stream",
    "/api/status": "Live downloader engine status",
    "/api/service-checks": "Explicit service health check results",
    "/api/networks": "TMDB broadcaster metadata cache (not Sonarr/Radarr)",
    "/api/series/{series_id:\\d+}": "Explicit single-series live refresh (series_fresh)",
    "/api/library/browse": "Explicit Settings › Audio Sonarr/local folder browser",
    "/api/library/check": "Explicit Settings › Audio Sonarr/local path check",
}


class _PoisonedSonarr:
    """Sonarr client that fails immediately on any live upstream RPC."""

    def __init__(self, calls: list[str]) -> None:
        self._calls = calls

    def reconfigure(self, apply_fn, *, connection_changed: bool = False):
        """Local in-process settings/cache callback (not a live Sonarr RPC)."""
        return apply_fn()

    def __getattr__(self, name: str):
        def _fail(*_args, **_kwargs):
            self._calls.append(f"sonarr.{name}")
            raise AssertionError(
                f"ADR 0004 violation: warm browsing read called live sonarr.{name}() instead of the local catalogue"
            )

        return _fail


def _reload_web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))
    import downstream.web.sync
    import downstream.web.web

    importlib.reload(downstream.web.sync)
    return importlib.reload(downstream.web.web)


def _ui_get_route_paths(web_mod) -> set[str]:
    static_paths = set(web_mod.STATIC)
    return {
        route.path
        for route in web_mod.UI_ROUTES
        if isinstance(route, aiohttp_web.RouteDef) and route.method == "GET" and route.path not in static_paths
    }


def test_every_ui_get_route_is_classified_for_local_catalogue_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _reload_web(tmp_path, monkeypatch)
    actual = _ui_get_route_paths(web)
    tested = set(LOCAL_CATALOGUE_READ_ROUTES)
    exempt = set(NON_CATALOGUE_GET_ROUTES)

    overlap = tested & exempt
    assert overlap == set(), (
        f"Routes appear in both LOCAL_CATALOGUE_READ_ROUTES and NON_CATALOGUE_GET_ROUTES: {overlap}"
    )

    unclassified = sorted(actual - (tested | exempt))
    assert unclassified == [], (
        "Unclassified GET route(s) in downstream/web/web.py::UI_ROUTES: "
        f"{unclassified}. Add each browsing read to LOCAL_CATALOGUE_READ_ROUTES in "
        "tests/web/test_local_catalogue_contract.py (proving zero live Sonarr/Radarr calls), "
        "or document why it is exempt in NON_CATALOGUE_GET_ROUTES."
    )

    stale = sorted((tested | exempt) - actual)
    assert stale == [], f"Stale route(s) in tests/web/test_local_catalogue_contract.py no longer in UI_ROUTES: {stale}"


async def test_all_local_catalogue_get_routes_make_zero_upstream_sonarr_or_radarr_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _reload_web(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    yesterday = (now - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    tomorrow = (now + timedelta(days=1)).isoformat().replace("+00:00", "Z")

    profiles = web.stream_profiles.templates()
    passphrase = f"test-{tmp_path.name}"
    config = {
        **profiles,
        "auth": {"password": web.hash_password(passphrase)},
        "settings": {
            "sonarr_url": "https://sonarr.local",
            "sonarr_api_key": "sonarr-key",
            "radarr_url": "https://radarr.local",
            "radarr_api_key": "radarr-key",
            "downloads": str(tmp_path / "downloads"),
            "timezone": "Australia/Melbourne",
        },
        "series": {
            900001: {
                "managed": True,
                "service": "ATVP",
                "title": "harbor-lights",
                "since": "2026-01-01",
                "ladder": "1080p Balanced",
            }
        },
    }
    web.write_config(config)

    series = [
        {
            "id": 1,
            "tvdbId": 900001,
            "title": "Harbor Lights",
            "titleSlug": "harbor-lights",
            "monitored": True,
            "status": "continuing",
            "images": [],
            "statistics": {"totalEpisodeCount": 2, "episodeCount": 2, "episodeFileCount": 1, "sizeOnDisk": 1000},
        }
    ]
    episodes = [
        {
            "id": 1001,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 1,
            "title": "Pilot",
            "airDate": (now - timedelta(days=1)).date().isoformat(),
            "airDateUtc": yesterday,
            "hasFile": True,
            "episodeFileId": 1501,
            "monitored": True,
        },
        {
            "id": 1002,
            "seriesId": 1,
            "seasonNumber": 1,
            "episodeNumber": 2,
            "title": "Second Tide",
            "airDate": (now + timedelta(days=1)).date().isoformat(),
            "airDateUtc": tomorrow,
            "hasFile": False,
            "episodeFileId": 0,
            "monitored": True,
        },
    ]
    movies_payload = [
        {
            "id": 10,
            "tmdbId": 603,
            "title": "The Matrix",
            "titleSlug": "the-matrix-603",
            "year": 1999,
            "monitored": True,
            "hasFile": False,
            "status": "released",
            "isAvailable": True,
            "images": [],
        }
    ]

    fake_sonarr = web.sonarr.FakeSonarr(series=series, episodes=episodes)
    web.sonarr_sync.set_sonarr(fake_sonarr)
    web.sonarr_sync.set_engine(FakeEngine())
    monkeypatch.setattr(web.sonarr_sync, "authentication_setups", lambda: [])
    monkeypatch.setattr(
        web.radarr,
        "_call",
        lambda method, _url, _key, path, **_kw: list(movies_payload) if method == "GET" and path == "movie" else {},
    )
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    # Seed one saved upgrade find so /api/upgrades exercises its episode-cache path.
    parsed_cfg = web.series_by_id(web.read_config())
    stamp = web.profile_fingerprint(parsed_cfg["series"][900001], parsed_cfg)
    web.write_atomic(
        web.UPGRADES_FILE,
        json.dumps(
            {
                "checked": now.isoformat(),
                "items": [
                    {
                        "episodeId": 1001,
                        "tvdbId": 900001,
                        "sxxeyy": "S01E01",
                        "episodeFileId": 1501,
                        "decision": {"score": 900},
                        "profile_stamp": stamp,
                    }
                ],
                "scanned": [900001],
            }
        ),
    )

    app = web.build_app(register_loops=False)
    async with TestClient(TestServer(app)) as client:
        login = await client.post(
            "/api/login",
            json={"password": passphrase},
            headers={"X-DownStream": "1"},
        )
        assert login.status == 200, await login.text()

        # Seed a cached availability entry so ?cached=1 exercises the series lookup past the empty-cache fast path.
        web._merge_availability_cache(
            web.sonarr_sync.COORDINATOR,
            "900001",
            probed_rows=(),
            kept_rows={},
            current_tags=[],
            service_signatures={},
            full_probe_signature="",
            probe_started=1,
            checked=now.isoformat(),
            membership_started=1,
        )

        # Warm TV shelf, movie shelf, episode cache, and calendar cache once before poisoning upstreams.
        await app[web.catalogue.SHELVES]["tv"].read()
        await app[web.catalogue.SHELVES]["movies"].read()
        await app[web.episode_cache.CACHE].refresh()
        await app[web.episode_cache.CACHE].refresh_calendar()

        upstream_calls: list[str] = []
        web.sonarr_sync.set_sonarr(_PoisonedSonarr(upstream_calls))

        def _poison_radarr(method: str, _url: str, _key: str, path: str, **_kwargs):
            upstream_calls.append(f"radarr.{method}:{path}")
            raise AssertionError(
                f"ADR 0004 violation: warm browsing read called live radarr {method} {path} "
                "instead of the local catalogue"
            )

        monkeypatch.setattr(web.radarr, "_call", _poison_radarr)

        today = datetime.now(ZoneInfo("Australia/Melbourne")).date().isoformat()
        for route_template, raw_path in sorted(LOCAL_CATALOGUE_READ_ROUTES.items()):
            sample_path = raw_path.format(today=today)
            resp = await client.get(sample_path)
            body = await resp.text()
            assert resp.status == 200, (
                f"Warm local-catalogue GET {route_template} ({sample_path}) returned HTTP {resp.status}: {body[:300]}"
            )
            assert upstream_calls == [], (
                f"Warm local-catalogue GET {route_template} ({sample_path}) triggered live upstream calls: {upstream_calls}"
            )

        # Also verify the cached availability path used when opening a series page.
        cached_resp = await client.get("/api/series/900001/availability?cached=1")
        assert cached_resp.status == 200, await cached_resp.text()
        assert upstream_calls == []

        # Even if a background refresh holds the TV shelf lock before `current` is published,
        # series_availability should still read the saved SQLite snapshot instead of calling Sonarr.
        tv_shelf = app[web.catalogue.SHELVES]["tv"]
        tv_shelf.current = None
        async with tv_shelf.lock:
            locked_resp = await client.get("/api/series/900001/availability")
            assert locked_resp.status == 200, await locked_resp.text()
            assert upstream_calls == []

        # An unknown series ID against a warm shelf must return 404 locally without hitting Sonarr.
        missing_resp = await client.get("/api/series/999999/availability")
        assert missing_resp.status == 404, await missing_resp.text()
        assert upstream_calls == []

        # A saved snapshot from a different Sonarr source must NOT be served while the lock is held.
        original_source = tv_shelf.source
        tv_shelf.current = None
        tv_shelf.source = lambda: "different-source"
        try:
            async with tv_shelf.lock:
                stale_resp = await client.get("/api/series/900001/availability")
                assert stale_resp.status == 500
                assert upstream_calls == ["sonarr.series_list"]
        finally:
            tv_shelf.source = original_source
            upstream_calls.clear()


async def test_contract_catches_live_sonarr_regression_on_warm_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prove the warm-route guard catches a real handler calling live Sonarr (as in #863, #888, #892)."""
    web = _reload_web(tmp_path, monkeypatch)
    profiles = web.stream_profiles.templates()
    passphrase = f"test-{tmp_path.name}"
    web.write_config(
        {
            **profiles,
            "auth": {"password": web.hash_password(passphrase)},
            "settings": {
                "sonarr_url": "https://sonarr.local",
                "sonarr_api_key": "sonarr-key",
                "downloads": str(tmp_path / "downloads"),
            },
            "series": {},
        }
    )
    web.sonarr_sync.set_sonarr(web.sonarr.FakeSonarr(series=[], episodes=[]))
    web.sonarr_sync.set_engine(FakeEngine())
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    # Simulate a handler regressing to live sonarr.series_list() (the bug this contract caught in series_availability).
    app = web.build_app(register_loops=False)
    async with TestClient(TestServer(app)) as client:
        login = await client.post(
            "/api/login",
            json={"password": passphrase},
            headers={"X-DownStream": "1"},
        )
        assert login.status == 200
        calls: list[str] = []
        web.sonarr_sync.set_sonarr(_PoisonedSonarr(calls))
        # Cold TV shelf forces series_availability's live fallback, proving the poison trips on real RPCs.
        resp = await client.get("/api/series/900001/availability")
        assert resp.status == 500
        assert calls == ["sonarr.series_list"]


async def test_cached_series_availability_on_cold_tv_shelf_wakes_shelf_without_live_sonarr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _reload_web(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    passphrase = f"test-{tmp_path.name}"
    web.write_config(
        {
            **web.stream_profiles.templates(),
            "auth": {"password": web.hash_password(passphrase)},
            "settings": {
                "sonarr_url": "https://sonarr.local",
                "sonarr_api_key": "sonarr-key",
                "downloads": str(tmp_path / "downloads"),
            },
            "series": {
                900001: {
                    "managed": True,
                    "service": "ATVP",
                    "title": "harbor-lights",
                    "since": "2026-01-01",
                    "ladder": "1080p Balanced",
                }
            },
        }
    )
    web.sonarr_sync.set_sonarr(web.sonarr.FakeSonarr(series=[], episodes=[]))
    web.sonarr_sync.set_engine(FakeEngine())
    monkeypatch.setattr(web.sonarr_sync, "authentication_setups", lambda: [])
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    app = web.build_app(register_loops=False)
    async with TestClient(TestServer(app)) as client:
        login = await client.post("/api/login", json={"password": passphrase}, headers={"X-DownStream": "1"})
        assert login.status == 200

        # Seed a cached availability entry so ?cached=1 passes the empty-cache fast path.
        web._merge_availability_cache(
            web.sonarr_sync.COORDINATOR,
            "900001",
            probed_rows=(),
            kept_rows={},
            current_tags=[],
            service_signatures={},
            full_probe_signature="",
            probe_started=1,
            checked=now.isoformat(),
            membership_started=1,
        )

        tv_shelf = app[web.catalogue.SHELVES]["tv"]
        assert not tv_shelf.wake.is_set()

        calls: list[str] = []
        web.sonarr_sync.set_sonarr(_PoisonedSonarr(calls))

        resp = await client.get("/api/series/900001/availability?cached=1")
        assert resp.status == 200, await resp.text()
        assert await resp.json() == {"tvdb_id": 900001, "cached": True, "services": []}
        assert tv_shelf.wake.is_set()
        assert calls == []

        # Legacy bare app without a mounted TV shelf keeps its existing live Sonarr fallback.
        bare_req = SimpleNamespace(app={}, match_info={"tvdb": "900001"}, query={"cached": "1"})
        with pytest.raises(AssertionError, match=r"sonarr\.series_list"):
            await web.series_availability(bare_req)
        assert calls == ["sonarr.series_list"]


async def test_schedule_and_calendar_partial_episode_cache_misses_stay_local_and_queue_on_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _reload_web(tmp_path, monkeypatch)
    mel = ZoneInfo("Australia/Melbourne")
    now = datetime.now(timezone.utc)
    two_days_ago = (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    tomorrow = (now + timedelta(days=1)).isoformat().replace("+00:00", "Z")
    today_str = now.astimezone(mel).date().isoformat()
    two_days_ago_str = (now - timedelta(days=2)).astimezone(mel).date().isoformat()
    tomorrow_str = (now + timedelta(days=1)).astimezone(mel).date().isoformat()
    next_week_str = (now + timedelta(days=7)).astimezone(mel).date().isoformat()

    def _ep(eid: int, sid: int, num: int, title: str, air_date: str, air_utc: str) -> dict:
        return {
            "id": eid,
            "seriesId": sid,
            "seasonNumber": 1,
            "episodeNumber": num,
            "title": title,
            "airDate": air_date,
            "airDateUtc": air_utc,
            "hasFile": False,
            "monitored": True,
        }

    passphrase = f"test-{tmp_path.name}"
    base_show = {"managed": True, "service": "ATVP", "since": "2020-01-01", "ladder": "1080p Balanced"}
    web.write_config(
        {
            **web.stream_profiles.templates(),
            "auth": {"password": web.hash_password(passphrase)},
            "settings": {
                "sonarr_url": "https://sonarr.local",
                "sonarr_api_key": "sonarr-key",
                "downloads": str(tmp_path / "downloads"),
                "timezone": "Australia/Melbourne",
            },
            "series": {
                900001: {**base_show, "title": "cached-show"},
                900002: {**base_show, "title": "gap-show", "release_time": "21:00", "release_gap": 15},
                900003: {
                    **base_show,
                    "title": "broadcast-show",
                    "broadcast": {"from": "S01E01", "start": next_week_str, "time": "20:30"},
                },
            },
        }
    )

    series = [
        {"id": 1, "tvdbId": 900001, "title": "Cached Show", "monitored": True},
        {"id": 2, "tvdbId": 900002, "title": "Gap Show", "monitored": True},
        {"id": 3, "tvdbId": 900003, "title": "Broadcast Show", "monitored": True},
        {"id": 4, "tvdbId": 900004, "title": "Unmanaged Show", "monitored": True},
    ]
    episodes = [
        _ep(1001, 1, 1, "Cached Late", two_days_ago_str, two_days_ago),
        _ep(1002, 1, 2, "Cached Upcoming", tomorrow_str, tomorrow),
        _ep(2000, 2, 1, "Gap Late", two_days_ago_str, two_days_ago),
        _ep(2001, 2, 2, "Gap Upcoming 1", tomorrow_str, tomorrow),
        _ep(2002, 2, 3, "Gap Upcoming 2", tomorrow_str, tomorrow),
        _ep(3001, 3, 5, "Broadcast Episode", tomorrow_str, tomorrow),
        _ep(3002, 3, 1, "Broadcast Past Sonarr Air", two_days_ago_str, two_days_ago),
        _ep(4001, 4, 1, "Unmanaged Upcoming", tomorrow_str, tomorrow),
    ]

    web.sonarr_sync.set_sonarr(web.sonarr.FakeSonarr(series=series, episodes=episodes))
    web.sonarr_sync.set_engine(FakeEngine())
    monkeypatch.setattr(web.sonarr_sync, "authentication_setups", lambda: [])
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    app = web.build_app(register_loops=False)
    async with TestClient(TestServer(app)) as client:
        login = await client.post("/api/login", json={"password": passphrase}, headers={"X-DownStream": "1"})
        assert login.status == 200

        await app[web.catalogue.SHELVES]["tv"].read()
        cache = app[web.episode_cache.CACHE]
        await cache.refresh()
        await cache.refresh_calendar(force=True)

        # Evict series 2 (gap plan + candidate), 3 (broadcast plan), and 4 (unmanaged candidate) from episodes.v2.
        db = web.sonarr_sync.COORDINATOR.state_db()
        target = web.sonarr_sync.COORDINATOR.sonarr_target()
        for sid in (2, 3, 4):
            key = cache.key(target, sid)
            db.delete_cache_entry(web.episode_cache.ROWS, key)
            db.delete_cache_entry(web.episode_cache.INDEX, key)

        upstream_calls: list[str] = []
        web.sonarr_sync.set_sonarr(_PoisonedSonarr(upstream_calls))

        loop = asyncio.get_running_loop()
        loop_thread = threading.current_thread()
        queued_calls: list[set[str]] = []
        orig_queue_refresh = cache.queue_refresh

        def _spy_queue_refresh(t, series_ids):
            # Must run strictly on the async event loop, never inside asyncio.to_thread.
            assert asyncio.get_running_loop() is loop
            assert threading.current_thread() is loop_thread
            queued_calls.append({str(s) for s in series_ids})
            return orig_queue_refresh(t, series_ids)

        monkeypatch.setattr(cache, "queue_refresh", _spy_queue_refresh)

        # Case 1: calendar.v1 covers the requested window.
        cache.ready.clear()
        cache.refresh_requested.clear()
        sch_resp = await client.get("/api/schedule")
        assert sch_resp.status == 200, await sch_resp.text()
        assert upstream_calls == []
        assert {item["episodeId"] for item in (await sch_resp.json())["missing"]} == {1001, 2000}
        assert queued_calls == [{"2", "3"}]
        assert cache.ready.is_set()
        assert {cache.key(target, 2), cache.key(target, 3)} <= cache.refresh_requested

        queued_calls.clear()
        cache.ready.clear()
        cache.refresh_requested.clear()
        cal_resp = await client.get(f"/api/calendar?start={today_str}&days=7")
        assert cal_resp.status == 200, await cal_resp.text()
        assert upstream_calls == []
        # Series 1 (cached) + Series 2 & 4 (calendar.v1); uncached broadcast Series 3 is not misdated.
        cal_items = await cal_resp.json()
        assert {item["episodeId"] for item in cal_items} == {1002, 2001, 2002, 4001}
        cal_by_id = {item["episodeId"]: item for item in cal_items}
        assert datetime.fromisoformat(cal_by_id[2002]["release"]) - datetime.fromisoformat(
            cal_by_id[2001]["release"]
        ) == timedelta(minutes=15)
        assert queued_calls == [{"2", "3", "4"}]
        assert cache.ready.is_set()
        assert {cache.key(target, 2), cache.key(target, 3), cache.key(target, 4)} <= cache.refresh_requested

        # Case 2: calendar.v1 is absent (partial episode-cache miss without calendar coverage).
        db.delete_cache_entry(web.episode_cache.CALENDAR, cache.calendar_key(target))
        queued_calls.clear()
        cache.ready.clear()
        sch_no_cal = await client.get("/api/schedule")
        assert sch_no_cal.status == 200, await sch_no_cal.text()
        assert upstream_calls == []
        assert [item["episodeId"] for item in (await sch_no_cal.json())["missing"]] == [1001]
        assert queued_calls == [{"2", "3"}]
        assert cache.ready.is_set()

        queued_calls.clear()
        cache.ready.clear()
        cal_no_cal = await client.get(f"/api/calendar?start={today_str}&days=7")
        assert cal_no_cal.status == 200, await cal_no_cal.text()
        assert upstream_calls == []
        assert [item["episodeId"] for item in await cal_no_cal.json()] == [1002]
        assert queued_calls == [{"2", "3", "4"}]
        assert cache.ready.is_set()


async def test_save_config_release_change_wakes_tv_shelf_without_live_sonarr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _reload_web(tmp_path, monkeypatch)
    passphrase = f"test-{tmp_path.name}"
    web.write_config(
        {
            **web.stream_profiles.templates(),
            "auth": {"password": web.hash_password(passphrase)},
            "settings": {
                "sonarr_url": "https://sonarr.local",
                "sonarr_api_key": "sonarr-key",
                "downloads": str(tmp_path / "downloads"),
                "timezone": "Australia/Melbourne",
            },
            "series": {
                900001: {
                    "managed": True,
                    "service": "ATVP",
                    "title": "harbor-lights",
                    "since": "2026-01-01",
                    "ladder": "1080p Balanced",
                }
            },
        }
    )
    series = [{"id": 1, "tvdbId": 900001, "title": "Harbor Lights", "monitored": True}]
    web.sonarr_sync.set_sonarr(web.sonarr.FakeSonarr(series=series, episodes=[]))
    web.sonarr_sync.set_engine(FakeEngine(services=[{"tag": "ATVP"}]))
    monkeypatch.setattr(web.sonarr_sync, "authentication_setups", lambda: [])
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())
    monkeypatch.setattr(web, "_watch_managed_refresh", AsyncMock())

    app = web.build_app(register_loops=False)
    async with TestClient(TestServer(app)) as client:
        login = await client.post("/api/login", json={"password": passphrase}, headers={"X-DownStream": "1"})
        assert login.status == 200

        tv_shelf = app[web.catalogue.SHELVES]["tv"]
        await tv_shelf.read()
        tv_shelf.wake.clear()

        upstream_calls: list[str] = []
        web.sonarr_sync.set_sonarr(_PoisonedSonarr(upstream_calls))

        loaded = (await (await client.get("/api/ui/config")).json())["config"]

        # Unrelated settings save must not wake the TV shelf or hit live Sonarr.
        other_resp = await client.put(
            "/api/ui/config",
            json={
                "settings": {**loaded["settings"], "history_days": 45},
                "changed": ["settings"],
                "base": loaded["versions"],
            },
            headers={"X-DownStream": "1"},
        )
        assert other_resp.status == 200, await other_resp.text()
        assert not tv_shelf.wake.is_set()
        assert upstream_calls == []

        loaded = (await (await client.get("/api/ui/config")).json())["config"]
        show = loaded["series"]["900001"]

        # Changing release settings must return 200 immediately, wake the TV shelf, and make zero live Sonarr calls.
        resp = await client.put(
            "/api/ui/config",
            json={
                "series": {"900001": {**show, "release_time": "21:30"}},
                "changed": ["series:900001"],
                "base": loaded["versions"],
            },
            headers={"X-DownStream": "1"},
        )
        assert resp.status == 200, await resp.text()
        saved = await resp.json()
        assert saved["series"]["900001"]["release_time"] == "21:30"
        assert tv_shelf.wake.is_set()
        assert upstream_calls == []


async def test_movie_list_uses_shelf_without_allow_live_and_refreshes_on_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = _reload_web(tmp_path, monkeypatch)
    passphrase = f"test-{tmp_path.name}"
    web.write_config(
        {
            **web.stream_profiles.templates(),
            "auth": {"password": web.hash_password(passphrase)},
            "settings": {
                "radarr_url": "https://radarr.local",
                "radarr_api_key": "radarr-key",
                "downloads": str(tmp_path / "downloads"),
            },
            "series": {},
        }
    )
    matrix = {
        "id": 10,
        "tmdbId": 603,
        "title": "The Matrix",
        "titleSlug": "the-matrix-603",
        "year": 1999,
        "monitored": True,
        "hasFile": False,
        "status": "released",
        "isAvailable": True,
        "images": [],
    }
    thing = {
        "id": 11,
        "tmdbId": 1091,
        "title": "The Thing",
        "titleSlug": "the-thing-1091",
        "year": 1982,
        "monitored": True,
        "hasFile": False,
        "status": "released",
        "isAvailable": True,
        "images": [],
    }
    radarr_payload = [matrix]
    radarr_calls: list[str] = []

    def fake_radarr_call(method: str, _url: str, _key: str, path: str, **_kw):
        radarr_calls.append(f"{method}:{path}")
        if method == "GET" and path == "movie":
            return list(radarr_payload)
        return {}

    web.sonarr_sync.set_engine(FakeEngine())
    monkeypatch.setattr(web.sonarr_sync, "authentication_setups", lambda: [])
    monkeypatch.setattr(web.radarr, "_call", fake_radarr_call)
    monkeypatch.setattr(web.episode_cache.Episodes, "sync", AsyncMock())
    monkeypatch.setattr(web.catalogue.Shelf, "sync", AsyncMock())

    listing_calls: list[dict[str, object]] = []
    real_listing = web.movies.listing

    def spy_listing(*args, **kwargs):
        listing_calls.append(dict(kwargs))
        return real_listing(*args, **kwargs)

    monkeypatch.setattr(web.movies, "listing", spy_listing)

    app = web.build_app(register_loops=False)
    async with TestClient(TestServer(app)) as client:
        login = await client.post("/api/login", json={"password": passphrase}, headers={"X-DownStream": "1"})
        assert login.status == 200

        movie_shelf = app[web.catalogue.SHELVES]["movies"]
        await movie_shelf.read()
        radarr_calls.clear()

        # Warm GET /api/movies serves from the local shelf with zero live Radarr calls and no allow_live=True.
        warm_resp = await client.get("/api/movies")
        assert warm_resp.status == 200, await warm_resp.text()
        warm_body = await warm_resp.json()
        assert [m["tmdbId"] for m in warm_body["movies"]] == [603]
        assert radarr_calls == []
        assert len(listing_calls) == 1
        assert "allow_live" not in listing_calls[-1]
        assert isinstance(listing_calls[-1]["library"], list)

        # Explicit GET /api/movies?refresh=1 refreshes the shelf from live Radarr, still without allow_live=True.
        radarr_payload.append(thing)
        refresh_resp = await client.get("/api/movies?refresh=1")
        assert refresh_resp.status == 200, await refresh_resp.text()
        refresh_body = await refresh_resp.json()
        assert {m["tmdbId"] for m in refresh_body["movies"]} == {603, 1091}
        assert radarr_calls == ["GET:movie"]
        assert len(listing_calls) == 2
        assert "allow_live" not in listing_calls[-1]
        assert isinstance(listing_calls[-1]["library"], list)

        # Even if a mounted shelf somehow held library=None, movie_list must never silently call live Radarr
        # or misreport the local shelf state as a Radarr outage.
        radarr_calls.clear()
        movie_shelf.current["data"] = {**movie_shelf.current["data"], "movies": None}
        corrupt_resp = await client.get("/api/movies")
        corrupt_text = await corrupt_resp.text()
        assert corrupt_resp.status == 503, corrupt_text
        assert "DownStream" in corrupt_text
        assert "radarr" not in corrupt_text.lower()
        assert radarr_calls == []

        # Legacy bare app with no shelves mounted passes allow_live=True explicitly.
        listing_calls.clear()
        bare_resp = await web.movie_list(SimpleNamespace(app={}, query={}))
        assert bare_resp.status == 200
        bare_body = json.loads(bare_resp.text)
        assert {m["tmdbId"] for m in bare_body["movies"]} == {603, 1091}
        assert radarr_calls == ["GET:movie"]
        assert listing_calls == [{"allow_live": True}]
