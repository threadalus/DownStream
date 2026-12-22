"""Availability checks refused for sign-in hold off automatic checks while preserving known seasons (#708)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from downstream.downloader.core.api.errors import EngineError
from downstream.downloader.core.engine.fake import _UNSET
from downstream.downloader.core.remote_protocol import APIErrorCode
from downstream.web import availability, recheck, sync
from tests.web.test_availability import _probe_call_count, _seed_fbi_fake_engine
from tests.web.test_availability_worker_sign_in import ALL, BUILT_IN, FBI, ONE, STAN_PAGE, World

PMTP_PAGE = "https://www.paramountplus.com/shows/fbi"


class HoldoffWorld(World):
    """World with configurable services and helpers for 48-hour simulations and manual refreshes."""

    def __init__(self, tmp_path, monkeypatch, *, services: tuple[str, ...] = ("STAN",)):
        self._services = services
        super().__init__(tmp_path, monkeypatch)

    def engine(self):
        engine = _seed_fbi_fake_engine(self.tmp_path)
        engine.catalogue.services = [s for s in engine.catalogue.services if s["tag"] in self._services]
        return engine

    def refuse_always(
        self,
        backend: str,
        *requests: str,
        error: EngineError | None = None,
    ) -> None:
        err = error or EngineError(APIErrorCode.AUTH_FAILED, "Sign in again")

        def fail(*_, **__):
            raise err

        for request in requests or ("catalogue.list_titles", "catalogue.search"):
            self.engines[backend].on_call(request, fail)

    def allow_again(self, backend: str) -> None:
        for request in ("catalogue.list_titles", "catalogue.search", "catalogue.list_tracks"):
            self.engines[backend]._core._handlers.pop(request, None)

    async def fetch(self, query: str = "") -> tuple[dict, dict[str, int]]:
        for engine in self.engines.values():
            engine.calls.clear()
        suffix = f"?{query}" if query else ""
        response = await self.client.get(f"/api/series/{FBI}/availability{suffix}")
        assert response.status == 200, await response.text()
        body = await response.json()
        asked = {name: n for name, engine in self.engines.items() if (n := _probe_call_count(engine))}
        return body, asked

    async def refresh_managed(self) -> dict[str, int]:
        for engine in self.engines.values():
            engine.calls.clear()
        with self.web.sonarr_sync.on_coordinator(self.coord):
            await self.web._refresh_managed(self.coord)
        return {name: n for name, engine in self.engines.items() if (n := _probe_call_count(engine))}

    async def run_partial_recheck(self, *, days: int = 1) -> dict[str, int]:
        for engine in self.engines.values():
            engine.calls.clear()
        run = recheck.Run(mode="partial", started_at=self.now.timestamp())
        with self.web.sonarr_sync.on_coordinator(self.coord):
            await self.web._run_recheck(self.coord, "tv", recheck.Policy(days=days, mode="partial"), run)
        return {name: n for name, engine in self.engines.items() if (n := _probe_call_count(engine))}


@pytest.fixture
async def make_world(tmp_path, monkeypatch):
    clients: list[TestClient] = []

    async def _create(*, services: tuple[str, ...] = ("STAN",), clock_now: datetime | None = None) -> HoldoffWorld:
        world = HoldoffWorld(tmp_path, monkeypatch, services=services)
        if clock_now is not None:
            world.now = clock_now
        world.configure()
        client = TestClient(TestServer(world.web.build_app(coordinator=world.coord, register_loops=False)))
        await client.start_server()
        clients.append(client)
        login = await client.post("/api/login", headers={"X-DownStream": "1"}, json={"password": world.password})
        assert login.status == 200
        world.client = client
        return world

    yield _create
    for client in clients:
        await client.close()


# ---- AC #1: 48-hour holdoff on built-in engine and worker ----


@pytest.mark.parametrize(("workers", "backend"), [((), BUILT_IN), (("Box",), "Box")])
async def test_refused_signin_holds_off_for_48_hours_on_linked_series(make_world, workers, backend):
    world = await make_world()
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure(*workers, route=backend, show=show)
    world.refuse_always(backend)

    total_calls = 0
    for _ in range(48):
        status, asked = await world.check()
        assert status == "needs_auth"
        total_calls += asked.get(backend, 0)
        managed_asked = await world.refresh_managed()
        total_calls += managed_asked.get(backend, 0)
        world.later(hours=1)

    assert total_calls == 1


@pytest.mark.parametrize(("workers", "backend"), [((), BUILT_IN), (("Box",), "Box")])
async def test_managed_refresh_first_refusal_sends_one_request_over_48_hours(make_world, workers, backend):
    world = await make_world()
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure(*workers, route=backend, show=show)
    world.refuse_always(backend)

    total_calls = 0
    for _ in range(48):
        managed_asked = await world.refresh_managed()
        total_calls += managed_asked.get(backend, 0)
        world.later(hours=1)

    assert total_calls == 1


@pytest.mark.parametrize(("workers", "backend"), [((), BUILT_IN), (("Box",), "Box")])
async def test_track_auth_refusal_holds_off_automatic_checks_for_48_hours(make_world, workers, backend):
    world = await make_world()
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure(*workers, route=backend, show=show)
    world.refuse_always(backend, "catalogue.list_tracks")

    status, initial = await world.check()
    assert status == "needs_auth"
    assert initial.get(backend, 0) == 2  # one list_titles + one list_tracks refusal

    followup_calls = 0
    for _ in range(48):
        followup_calls += (await world.refresh_managed()).get(backend, 0)
        status, asked = await world.check()
        assert status == "needs_auth"
        followup_calls += asked.get(backend, 0)
        world.later(hours=1)

    assert followup_calls == 0


async def test_unlinked_search_refusal_holds_off_partial_recheck_for_48_hours(make_world):
    world = await make_world()
    world.configure()
    world.refuse_always(BUILT_IN, "catalogue.search")

    initial = await world.run_partial_recheck()
    assert initial == {BUILT_IN: 1}
    assert await world.check() == ("needs_auth", {})

    followup_calls = 0
    for _ in range(48):
        world.later(hours=1)
        followup_calls += (await world.run_partial_recheck()).get(BUILT_IN, 0)
        status, asked = await world.check()
        assert status == "needs_auth"
        followup_calls += asked.get(BUILT_IN, 0)

    assert followup_calls == 0


async def test_discover_due_respects_signin_refusal_holdoff_until_signin(make_world):
    world = await make_world()
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure(show=show)
    world.refuse_always(BUILT_IN)
    assert await world.check() == ("needs_auth", {BUILT_IN: 1})

    serie = {"id": 1, "tvdbId": FBI, "title": "FBI", "year": 2018, "monitored": True}
    world.engines[BUILT_IN].calls.clear()
    await world.web._discover_due(world.coord, serie, show)
    assert _probe_call_count(world.engines[BUILT_IN]) == 0

    world.allow_again(BUILT_IN)
    world.later(minutes=1)
    world.signed_in(BUILT_IN)
    world.later(minutes=1)
    world.engines[BUILT_IN].calls.clear()
    await world.web._discover_due(world.coord, serie, show)
    assert _probe_call_count(world.engines[BUILT_IN]) > 0


@pytest.mark.parametrize("button", [ONE, ALL])
async def test_discover_due_releases_holdoff_after_cache_clear(make_world, button):
    world = await make_world(clock_now=datetime.now(timezone.utc))
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure(show=show)
    world.refuse_always(BUILT_IN)
    assert await world.check() == ("needs_auth", {BUILT_IN: 1})

    serie = {"id": 1, "tvdbId": FBI, "title": "FBI", "year": 2018, "monitored": True}
    world.engines[BUILT_IN].calls.clear()
    await world.web._discover_due(world.coord, serie, show)
    assert _probe_call_count(world.engines[BUILT_IN]) == 0

    world.allow_again(BUILT_IN)
    await world.clear(button)
    world.engines[BUILT_IN].calls.clear()
    await world.web._discover_due(world.coord, serie, show)
    assert _probe_call_count(world.engines[BUILT_IN]) > 0


async def test_two_attached_sources_on_same_service_stop_probing_after_first_refusal(make_world):
    world = await make_world()
    second_page = "https://www.stan.com.au/watch/fbi-alt"
    show = {
        "sources": [
            {"service": "STAN", "title": STAN_PAGE},
            {"service": "STAN", "title": second_page},
        ]
    }
    world.configure(show=show)
    world.refuse_always(BUILT_IN)

    body, asked = await world.fetch()
    stan_rows = [row for row in body["services"] if row["service"] == "STAN"]
    assert asked == {BUILT_IN: 1}
    assert len(stan_rows) == 2
    assert all(row["status"] == "needs_auth" for row in stan_rows)
    assert await world.refresh_managed() == {}


# ---- AC #2: Sign-in, cache clear, and manual refresh ask straight away ----


@pytest.mark.parametrize(("workers", "backend"), [((), BUILT_IN), (("Box",), "Box")])
async def test_signin_asks_again_straight_away_after_refusal(make_world, workers, backend):
    world = await make_world()
    world.configure(*workers, route=backend, show={"service": "STAN", "title": STAN_PAGE})
    world.refuse_always(backend)

    assert await world.check() == ("needs_auth", {backend: 1})
    assert await world.refresh_managed() == {}

    world.allow_again(backend)
    world.later(minutes=1)
    world.signed_in(backend)
    world.later(minutes=1)

    status, asked = await world.check()
    assert status == "found" and set(asked) == {backend}


@pytest.mark.parametrize("button", [ONE, ALL])
@pytest.mark.parametrize(
    ("workers", "route", "backend"),
    [
        ((), "", BUILT_IN),
        (("Box",), "Box", "Box"),
        (("Box",), "box", "Box"),
    ],
)
async def test_clearing_cache_asks_again_straight_away_without_prior_auth_record(
    make_world, button, workers, route, backend
):
    world = await make_world(clock_now=datetime.now(timezone.utc))
    world.configure(*workers, route=route, show={"service": "STAN", "title": STAN_PAGE})
    if route == "box":
        world.route("stan", "box")
    world.refuse_always(backend)

    assert await world.check() == ("needs_auth", {backend: 1})
    assert await world.refresh_managed() == {}

    world.allow_again(backend)
    await world.clear(button)

    status, asked = await world.check()
    assert status == "found" and set(asked) == {backend}


@pytest.mark.parametrize("query", ["refresh=1", "service=STAN"])
@pytest.mark.parametrize(("workers", "backend"), [((), BUILT_IN), (("Box",), "Box")])
async def test_manual_refresh_asks_again_straight_away_after_refusal(make_world, query, workers, backend):
    world = await make_world()
    world.configure(*workers, route=backend, show={"service": "STAN", "title": STAN_PAGE})
    world.refuse_always(backend)

    assert await world.check() == ("needs_auth", {backend: 1})
    assert await world.refresh_managed() == {}

    world.allow_again(backend)
    body, asked = await world.fetch(query)
    stan = next(row for row in body["services"] if row["service"] == "STAN")
    assert stan["status"] == "found" and set(asked) == {backend}


# ---- AC #3: Service and worker isolation ----


async def test_one_services_refusal_does_not_hold_off_another_service(make_world):
    world = await make_world(services=("STAN", "PMTP"))
    show = {
        "sources": [
            {"service": "STAN", "title": STAN_PAGE},
            {"service": "PMTP", "title": PMTP_PAGE},
        ]
    }
    world.configure(show=show)

    def list_titles_fail_stan(service, _title_id, **_kwargs):
        if service == "STAN":
            raise EngineError(APIErrorCode.AUTH_FAILED, "Sign in again")
        return _UNSET

    world.engines[BUILT_IN].on_call("catalogue.list_titles", list_titles_fail_stan)

    body, _ = await world.fetch()
    statuses = {row["service"]: row["status"] for row in body["services"]}
    assert statuses == {"STAN": "needs_auth", "PMTP": "found"}

    stan_calls = 0
    pmtp_calls = 0
    for _ in range(48):
        world.later(hours=1)
        world.engines[BUILT_IN].calls.clear()
        with world.web.sonarr_sync.on_coordinator(world.coord):
            await world.web._refresh_managed(world.coord)
        for method, args, _kwargs in world.engines[BUILT_IN].calls:
            if method in ("catalogue.search", "catalogue.list_titles", "catalogue.list_tracks") and args:
                if args[0] == "STAN":
                    stan_calls += 1
                elif args[0] == "PMTP":
                    pmtp_calls += 1

    assert stan_calls == 0
    assert pmtp_calls > 0


async def test_refusal_on_one_worker_does_not_hold_off_signed_in_worker(make_world):
    world = await make_world()
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure("Box", "Attic", route="Box", show=show)
    world.signed_in("Attic")
    world.refuse_always("Box")

    assert await world.check() == ("needs_auth", {"Box": 1})
    assert await world.refresh_managed() == {}

    world.route("STAN", "Attic")
    status, asked = await world.check()
    assert status == "found" and set(asked) == {"Attic"}
    assert "Box" not in asked


# ---- AC #4: Non-auth errors behave as before ----


@pytest.mark.parametrize(("workers", "backend"), [((), BUILT_IN), (("Box",), "Box")])
async def test_network_error_is_still_retried_by_automatic_refresh(make_world, workers, backend):
    world = await make_world()
    world.configure(*workers, route=backend, show={"service": "STAN", "title": STAN_PAGE})
    world.refuse_always(
        backend,
        "catalogue.list_titles",
        "catalogue.search",
        error=EngineError(APIErrorCode.NETWORK_ERROR, "Upstream 503"),
    )

    assert await world.check() == ("error", {backend: 1})
    world.later(hours=1)
    retried = await world.refresh_managed()
    assert retried.get(backend, 0) > 0


# ---- AC #5: Known episodes and qualities are kept when a check is refused ----


@pytest.mark.parametrize(
    ("linked", "fail_request"),
    [
        (True, "catalogue.list_titles"),
        (True, "catalogue.list_tracks"),
        (False, "catalogue.search"),
    ],
)
async def test_known_episodes_and_qualities_are_kept_when_check_is_refused(make_world, linked, fail_request):
    world = await make_world()
    show = {"service": "STAN", "title": STAN_PAGE} if linked else None
    world.configure(show=show)

    initial_body, _ = await world.fetch()
    initial_stan = next(row for row in initial_body["services"] if row["service"] == "STAN")
    assert initial_stan["status"] == "found"
    assert {k: v["episodes"] for k, v in initial_stan["seasons"].items()} == {"1": 22, "6": 13}
    assert initial_stan["seasons"]["1"]["quality"]["height"] == 2160
    assert initial_stan["seasons"]["6"]["quality"]["height"] == 2160

    world.refuse_always(BUILT_IN, fail_request)
    world.later(hours=1)

    for _ in range(2):
        refused_body, _ = await world.fetch("refresh=1")
        refused_stan = next(row for row in refused_body["services"] if row["service"] == "STAN")
        assert refused_stan["status"] == "needs_auth"
        assert refused_body["winners"] == {}
        assert {k: v["episodes"] for k, v in refused_stan["seasons"].items()} == {"1": 22, "6": 13}
        assert refused_stan["seasons"]["1"]["quality"]["height"] == 2160
        assert refused_stan["seasons"]["6"]["quality"]["height"] == 2160


def test_apple_configured_search_auth_refusal_stops_without_listing_titles():
    search_calls = 0
    list_titles_calls = 0

    def fail_search(_tag, _query):
        nonlocal search_calls
        search_calls += 1
        raise EngineError(APIErrorCode.AUTH_FAILED, "Sign in again")

    def list_titles(_show):
        nonlocal list_titles_calls
        list_titles_calls += 1
        return []

    url = "https://tv.apple.com/au/show/fbi/umc.cmc.fbi"
    cached = {
        "service": "ATVP",
        "display_service": "ITUNES",
        "name": "iTunes",
        "catalog": "itunes",
        "status": "found",
        "url": url,
        "seasons": {"1": {"episodes": 22, "quality": {"height": 1080}}},
    }
    rows = availability.probe_service_availability_rows(
        {"tag": "ATVP", "name": "Apple TV+"},
        {"tvdbId": FBI, "title": "FBI", "year": 2018},
        existing_source={"service": "ATVP", "title": url},
        cached_row=cached,
        search_fn=fail_search,
        list_titles_fn=list_titles,
        list_tracks_fn=lambda _show, _ep: [],
        title_key_fn=lambda s: s.lower(),
        now=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    assert search_calls == 1
    assert list_titles_calls == 0
    assert len(rows) == 1
    assert rows[0]["status"] == "needs_auth"
    assert rows[0]["display_service"] == "ITUNES"

    merged = availability.merge_availability_cache_entry(
        {"services": [cached], "service_signatures": {"ATVP": "v1"}, "checked": "2026-06-01T00:00:00+00:00"},
        probed_rows=rows,
        current_tags=["ATVP"],
        service_signatures={"ATVP": "v1"},
        full_probe_signature="v1",
        probe_started=10,
        checked=(datetime(2026, 6, 1, tzinfo=timezone.utc) + timedelta(hours=1)).isoformat(),
    )
    saved = merged["services"][0]
    assert saved["status"] == "needs_auth"
    assert saved["seasons"] == cached["seasons"]


@pytest.mark.parametrize("sibling_status", ["found", "error"])
def test_sibling_expired_or_errored_row_does_not_bypass_needs_auth_holdoff(sibling_status):
    now = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc)
    fresh = (now - timedelta(hours=1)).isoformat()
    expired = (now - timedelta(days=3)).isoformat()
    entry = {
        "checked": fresh,
        "service_signatures": {"ATVP": "v1"},
        "services": [
            {"service": "ATVP", "catalog": "subscription", "status": "needs_auth", "probed_at": fresh},
            {
                "service": "ATVP",
                "display_service": "ITUNES",
                "catalog": "itunes",
                "status": sibling_status,
                "probed_at": expired if sibling_status == "found" else fresh,
            },
        ],
    }

    held = availability.plan_availability_refresh(
        [{"tag": "ATVP"}],
        {"ATVP": "v1"},
        entry,
        partial=True,
        now=now,
        service_ttl=timedelta(days=1),
    )
    assert held.to_probe == ()
    assert len(held.kept_rows["ATVP"]) == 2

    manual = availability.plan_availability_refresh(
        [{"tag": "ATVP"}],
        {"ATVP": "v1"},
        entry,
        force_refresh=True,
        now=now,
    )
    assert [s["tag"] for s in manual.to_probe] == ["ATVP"]

    cleared = availability.plan_availability_refresh(
        [{"tag": "ATVP"}],
        {"ATVP": "v1"},
        entry,
        auth_clears={"": {"ATVP": now.isoformat()}},
        now=now,
    )
    assert [s["tag"] for s in cleared.to_probe] == ["ATVP"]


def test_apple_multi_bucket_list_titles_refusal_short_circuits_remaining_buckets():
    url = "https://tv.apple.com/au/show/fbi/umc.cmc.fbi"
    hit = {"title": "FBI", "url": url, "id": "umc.cmc.fbi"}
    list_titles_calls = 0

    def fail_titles(_show):
        nonlocal list_titles_calls
        list_titles_calls += 1
        raise EngineError(APIErrorCode.AUTH_FAILED, "Sign in again")

    rows = availability.probe_service_availability_rows(
        {"tag": "ATVP", "name": "Apple TV+"},
        {"tvdbId": FBI, "title": "FBI", "year": 2018},
        existing_source={"service": "ATVP", "title": url},
        search_fn=lambda _tag, _query: [hit, {**hit, "catalog": "itunes"}],
        list_titles_fn=fail_titles,
        list_tracks_fn=lambda _show, _ep: [],
        title_key_fn=lambda s: s.lower(),
        now=datetime(2026, 6, 1, tzinfo=timezone.utc),
    )
    assert list_titles_calls == 1
    assert [(row["catalog"], row["status"]) for row in rows] == [
        ("subscription", "needs_auth"),
        ("itunes", "needs_auth"),
    ]


def test_track_auth_refusal_preserves_verified_audio_and_tracks():
    previous = {
        "service": "STAN",
        "status": "found",
        "url": STAN_PAGE,
        "seasons": {
            "1": {
                "episodes": 2,
                "access": {"S01E01": "eligible", "S01E02": "eligible"},
                "quality": {"height": 2160},
                "quality_probed_at": "2026-06-01T00:00:00+00:00",
                "verified": {"S01E01": "2160p", "S01E99": "1080p"},
                "verified_audio": {"S01E01": "en EAC3 5.1", "S01E99": "en AAC 2.0"},
                "verified_tracks": {
                    "S01E01": {"audio": ["en"], "subtitles": ["en"]},
                    "S01E99": {"audio": ["en"], "subtitles": []},
                },
            }
        },
    }
    incoming = {
        "service": "STAN",
        "status": "needs_auth",
        "url": STAN_PAGE,
        "error": "Sign in again",
        "probed_at": "2026-06-01T01:00:00+00:00",
        "seasons": {
            "1": {
                "episodes": 2,
                "access": {"S01E01": "eligible", "S01E02": "eligible"},
                "quality": None,
            }
        },
    }
    merged = availability.merge_availability_cache_entry(
        {"services": [previous], "service_signatures": {"STAN": "v1"}, "checked": "2026-06-01T00:00:00+00:00"},
        probed_rows=[incoming],
        current_tags=["STAN"],
        service_signatures={"STAN": "v1"},
        full_probe_signature="v1",
        probe_started=10,
        checked="2026-06-01T01:00:00+00:00",
    )
    season = merged["services"][0]["seasons"]["1"]
    assert season["quality"] == {"height": 2160}
    assert season["quality_stale"] is True
    assert season["verified"] == {"S01E01": "2160p"}
    assert season["verified_audio"] == {"S01E01": "en EAC3 5.1"}
    assert season["verified_tracks"] == {"S01E01": {"audio": ["en"], "subtitles": ["en"]}}


def test_probe_authentication_cleared_at_ignores_corrupt_entries_and_compares_utc_timestamps():
    corrupt_and_valid = {"": {"*": "zzzz-corrupt", "STAN": "2026-06-01T12:00:00+00:00"}}
    assert sync.probe_authentication_cleared_at("STAN", {}, corrupt_and_valid) == "2026-06-01T12:00:00+00:00"
    assert sync.probe_authentication_cleared_at("STAN", {}, {"": {"STAN": "zzzz-corrupt"}}) == ""

    mixed_formats = {
        "": {
            "*": "2026-06-01T12:00:00Z",
            "STAN": "2026-06-01T12:00:00.500000+00:00",
        }
    }
    assert sync.probe_authentication_cleared_at("STAN", {}, mixed_formats) == "2026-06-01T12:00:00.500000+00:00"

    offset_formats = {
        "": {
            "*": "2026-06-01T14:00:00+02:00",
            "STAN": "2026-06-01T12:00:01Z",
        }
    }
    assert sync.probe_authentication_cleared_at("STAN", {}, offset_formats) == "2026-06-01T12:00:01+00:00"

    plan = availability.plan_availability_refresh(
        [{"tag": "STAN"}],
        {"STAN": "v1"},
        {
            "checked": "2026-06-01T11:00:00+00:00",
            "service_signatures": {"STAN": "v1"},
            "services": [{"service": "STAN", "status": "needs_auth", "probed_at": "2026-06-01T11:00:00+00:00"}],
        },
        auth_clears=corrupt_and_valid,
        now=datetime(2026, 6, 1, 13, 0, tzinfo=timezone.utc),
    )
    assert [s["tag"] for s in plan.to_probe] == ["STAN"]


def test_probe_authentication_cleared_at_selects_worker_backend_bucket():
    worker_cfg = {
        "settings": {"workers": [{"name": "Box", "url": "http://worker.example:8788"}]},
        "service_defaults": {"STAN": {"worker": "box"}},
    }
    worker_newer = {
        "": {"STAN": "2026-06-01T10:00:00+00:00"},
        "Box": {"STAN": "2026-06-01T12:00:00+00:00"},
    }
    assert sync.probe_authentication_cleared_at("STAN", worker_cfg, worker_newer) == "2026-06-01T12:00:00+00:00"

    builtin_newer = {
        "": {"STAN": "2026-06-01T14:00:00+00:00", "*": "2026-06-01T15:00:00+00:00"},
        "Box": {"STAN": "2026-06-01T11:00:00+00:00"},
    }
    assert sync.probe_authentication_cleared_at("STAN", worker_cfg, builtin_newer) == "2026-06-01T11:00:00+00:00"
    assert sync.probe_authentication_cleared_at("STAN", {}, builtin_newer) == "2026-06-01T15:00:00+00:00"
