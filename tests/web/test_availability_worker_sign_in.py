"""Availability reads the sign-in record of the engine that probes each service (#286), and a cache clear resets it (#670)."""

from __future__ import annotations

import asyncio
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from downstream.downloader.core.api.errors import EngineError
from downstream.downloader.core.remote_protocol import APIErrorCode
from downstream.web import availability, sonarr
from downstream.web.coordinator import JobCoordinator
from tests.web.test_availability import _calls_for_service, _probe_call_count, _reload_web, _seed_fbi_fake_engine

BUILT_IN = ""
FBI = 349422
STAN_PAGE = "https://www.stan.com.au/watch/fbi"


class World:
    """The app on its own coordinator and clock. STAN is the only service, and each engine counts what it is asked."""

    def __init__(self, tmp_path, monkeypatch):
        default = tmp_path / "default"
        default.mkdir()
        self.web = _reload_web(default, monkeypatch)
        self.now = datetime(2026, 6, 1, tzinfo=timezone.utc)
        self.tmp_path = tmp_path
        self.engines = {BUILT_IN: self.engine()}
        library = sonarr.FakeSonarr(
            series=[{"id": 1, "tvdbId": FBI, "title": "FBI", "year": 2018, "monitored": True}],
        )
        self.coord = JobCoordinator(
            data_dir=tmp_path, sonarr=library, engine=self.engines[BUILT_IN], clock=lambda: self.now
        )
        self.password = secrets.token_hex(8)
        self.secret = secrets.token_hex(16)
        self.client: Any = None

    def engine(self):
        engine = _seed_fbi_fake_engine(self.tmp_path)
        engine.catalogue.services = [s for s in engine.catalogue.services if s["tag"] == "STAN"]
        return engine

    def configure(self, *workers: str, route: str = "", show: dict | None = None) -> None:
        for name in workers:
            if name not in self.engines:
                self.engines[name] = self.engine()
                self.coord.set_worker_engine(name, self.engines[name])
        self.web.write_config(
            {
                **self.web.read_config(self.coord),
                "auth": {"password": self.web.hash_password(self.password), "secret": self.secret},
                "settings": {
                    "sonarr_url": "http://main",
                    "sonarr_api_key": "key",
                    "radarr_url": "http://radarr",
                    "radarr_api_key": "key",
                    "country": "AU",
                    "cookies_dir": str(self.tmp_path / "cookies"),
                    "workers": [{"name": name, "url": "http://worker.example:8788"} for name in workers],
                },
                "service_defaults": {"STAN": {"worker": route}} if route else {},
                "series": {FBI: show} if show else {},
            },
            self.coord,
        )

    def signed_in(self, backend: str, *, state: str = "validated", service: str = "STAN") -> None:
        with self.web.sonarr_sync.on_coordinator(self.coord):
            self.web.sonarr_sync.record_authentication_observation(service, backend, state, self.now.isoformat())

    def signed_out(self, backend: str, *, service: str = "STAN") -> None:
        self.signed_in(backend, state="needs_user_action", service=service)

    def records(self) -> dict[str, str]:
        """Every saved sign-in, by the key its checks look it up with."""
        with self.web.sonarr_sync.on_coordinator(self.coord):
            return {key: status["state"] for key, status in self.web.authentication_status([], []).items()}

    async def clear(self, button: str) -> None:
        """A Clear button of Settings › Downloader."""
        response = await self.client.post(f"/api/downloader/{button}", headers={"X-DownStream": "1"}, json={})
        assert response.status == 200, await response.text()
        self.later(minutes=1)  # a clear is stamped with the real time, which this clock started from

    def refuse_once(self, backend: str, request: str = "catalogue.search") -> None:
        """The engine's next STAN request fails as signed out, whatever its sign-in record says."""
        self.engines[backend].fail_next(request, EngineError(APIErrorCode.AUTH_FAILED, "Sign in again"))

    async def hold_refusal(self, backend: str):
        """Pause a check between the engine receiving it and refusing it."""
        asked, answer = threading.Event(), threading.Event()  # the engine can run on another loop than this test

        async def held(*_args, **_kwargs):
            asked.set()
            assert await asyncio.to_thread(answer.wait, 10)
            raise EngineError(APIErrorCode.AUTH_FAILED, "Sign in again")

        self.engines[backend].on_call("catalogue.list_titles", held)
        checking = asyncio.create_task(self.check())
        assert await asyncio.to_thread(asked.wait, 10)
        return answer, checking

    def offline(self, **_) -> None:
        raise EngineError(APIErrorCode.NETWORK_ERROR, "No route to host")

    def replace(self, backend: str, engine) -> None:
        """Make ``engine`` first: making one writes the cookie files again, which is a reason to ask by itself."""
        self.engines[backend] = engine
        self.coord.set_worker_engine(backend, engine)

    def route(self, service: str, worker: str) -> None:
        config = self.web.read_config(self.coord)
        defaults = {**config["service_defaults"], service: {"worker": worker}}
        self.web.write_config({**config, "service_defaults": defaults}, self.coord)

    def later(self, **delta) -> None:
        self.now += timedelta(**delta)

    async def check(self, query: str = "") -> tuple[str | None, dict[str, int]]:
        """One look at the series: STAN's row, and what each engine was asked for."""
        for engine in self.engines.values():
            engine.calls.clear()
        response = await self.client.get(f"/api/series/{FBI}/availability{query}")
        assert response.status == 200, await response.text()
        rows = (await response.json())["services"]
        status = next((row["status"] for row in rows if row["service"] == "STAN"), None)
        return status, {name: n for name, engine in self.engines.items() if (n := _probe_call_count(engine))}

    async def message(self) -> str:
        """What the series page says under STAN."""
        rows = (await (await self.client.get(f"/api/series/{FBI}/availability")).json())["services"]
        return next(row["error"] for row in rows if row["service"] == "STAN")

    async def services(self, library: str = "tv") -> list[str]:
        response = await self.client.get("/api/availability/rechecks?services=1")
        return (await response.json())[library]["services"]

    async def probed_by(self) -> str:
        resolve, config = self.web.sonarr_sync.resolve_worker, self.web.read_config(self.coord)
        worker, _ = await self.web._run_ui_sync(resolve, "STAN", config, coordinator=self.coord, require_service=False)
        return worker

    def signature(self) -> str:
        return self.web._read_availability_entry(self.coord, str(FBI))["service_signatures"]["STAN"]


@pytest.fixture
async def world(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch)
    world.configure()
    async with TestClient(TestServer(world.web.build_app(coordinator=world.coord, register_loops=False))) as client:
        login = await client.post("/api/login", headers={"X-DownStream": "1"}, json={"password": world.password})
        assert login.status == 200
        world.client = client
        yield world


# ---- plan_availability_refresh ----


@pytest.mark.parametrize(
    ("workers", "route", "backend"),
    [
        ((), "", BUILT_IN),
        (("Box",), "Box", "Box"),
        (("Box",), "bOX", "Box"),
        (("Box",), "  box ", "Box"),
        ((" Box ",), "box", " Box "),
        (("box@home",), "BOX@home", "box@home"),
        (("Attic", "Box"), "box", "Box"),
    ],
)
async def test_needs_auth_is_asked_again_once_after_a_sign_in_where_it_is_probed(world, workers, route, backend):
    world.configure(*workers, route=route)
    assert await world.probed_by() == backend  # the name every record of this engine is kept under
    world.signed_in(backend)  # valid before and after, so only the newer time can bring the service back
    world.later(minutes=1)
    world.refuse_once(backend)
    assert await world.check() == ("needs_auth", {backend: 1})
    world.later(minutes=1)
    assert await world.check() == ("needs_auth", {})

    world.signed_in(backend)
    world.later(minutes=1)
    status, asked = await world.check()
    assert status == "found" and set(asked) == {backend}
    assert await world.check() == ("found", {})


@pytest.mark.parametrize("elsewhere", [BUILT_IN, "Attic"])
async def test_a_sign_in_on_another_engine_does_not_ask_the_worker_again(world, elsewhere):
    world.configure("Box", "Attic", route="Box")
    for backend in ("Box", elsewhere):
        world.signed_in(backend)
    world.later(minutes=1)
    world.refuse_once("Box")
    assert await world.check() == ("needs_auth", {"Box": 1})
    world.later(minutes=1)
    world.signed_in(elsewhere)
    world.later(minutes=1)
    assert await world.check() == ("needs_auth", {})


# ---- _availability_service_signatures ----


async def test_only_the_workers_own_sign_in_state_changes_the_signature(world):
    world.configure("Box", route="box")
    assert (await world.check())[0] == "found"
    before = world.signature()

    world.signed_in(BUILT_IN)
    assert await world.check() == ("found", {})
    assert world.signature() == before

    world.signed_in("Box")
    status, asked = await world.check()
    assert status == "found" and set(asked) == {"Box"}
    assert world.signature() != before
    assert await world.check() == ("found", {})


def test_a_worker_without_a_record_signs_like_a_service_without_evidence(world):
    """Versions before #286 saved the built-in engine's "unknown" here, so an update alone must not ask again."""
    config = {"service_defaults": {"STAN": {"worker": "Box"}}}
    unknown = {"state": "unknown", "validated_at": None, "observed_at": None, "needs_user_action": None}
    none, recorded = (
        world.web._availability_service_signatures([{"tag": "STAN"}], {"title": "FBI"}, {}, config, {}, auth)
        for auth in ({}, {"STAN@Box": unknown})
    )
    assert none == recorded


async def test_moving_a_service_between_engines_changes_its_signature(world):
    for backend in (BUILT_IN, "Box", "Attic"):
        world.signed_in(backend)
    seen = []
    for route in ("", "Box", "Attic", ""):
        world.configure("Box", "Attic", route=route)
        world.later(minutes=1)
        status, asked = await world.check()
        assert status == "found" and set(asked) == {route}
        seen.append(world.signature())
    assert len(set(seen)) == 3 and seen[0] == seen[-1]


async def test_a_moved_service_uses_the_new_workers_sign_in(world):
    world.configure("Box", "Attic", route="Box", show={"service": "STAN", "title": STAN_PAGE})
    world.signed_in("Box", state="needs_user_action")
    world.signed_in("Attic")
    assert await world.check() == ("needs_auth", {})
    world.configure("Box", "Attic", route="Attic", show={"service": "STAN", "title": STAN_PAGE})
    status, asked = await world.check()
    assert status == "found" and set(asked) == {"Attic"}


# ---- eligible_services ----


async def test_a_signed_in_worker_stays_eligible_when_the_built_in_engine_needs_sign_in(world):
    world.configure("Box", route="box")
    world.signed_in(BUILT_IN, state="needs_user_action")
    world.signed_in("Box")
    assert "STAN" in await world.services()
    status, asked = await world.check()
    assert status == "found" and set(asked) == {"Box"}


async def test_a_worker_that_needs_sign_in_is_left_out_for_series_but_not_for_movies(world):
    world.configure("Box", route="box")
    world.signed_in(BUILT_IN)
    world.signed_in("Box", state="needs_user_action")  # this record has no validated_at
    assert "STAN" not in await world.services()
    assert "STAN" in await world.services("movies")
    assert await world.check() == (None, {})


async def test_the_built_in_engines_own_record_still_decides_without_a_worker(world):
    world.configure("Box")
    world.signed_in("Box")
    world.signed_in(BUILT_IN, state="needs_user_action")
    assert "STAN" not in await world.services()
    world.later(minutes=1)
    world.signed_in(BUILT_IN)
    assert "STAN" in await world.services()


# ---- Which engine, and how often ----


@pytest.mark.parametrize("backend", [BUILT_IN, "Box"])
@pytest.mark.parametrize(
    ("code", "message", "expected", "calls"),
    [
        (APIErrorCode.AUTH_FAILED, "Sign in again", "needs_auth", 1),
        (APIErrorCode.NETWORK_ERROR, "No route to host", "error", 97),
    ],
)
async def test_48_hours_after_a_linked_service_refuses_a_check(world, backend, code, message, expected, calls):
    world.configure("Box", route=backend, show={"service": "STAN", "title": STAN_PAGE})
    engine = world.engines[backend]

    def refuse(*args, **kwargs):
        raise EngineError(code, message)

    engine.on_call("catalogue.list_titles", refuse)
    engine.on_call("catalogue.search", refuse)
    assert await world.check() == (expected, {backend: 1})
    for _ in range(48):
        world.later(hours=1)
        await world.web._refresh_managed(world.coord)
    # A retry asks for the linked page and searches for other listings.
    assert _probe_call_count(engine) == calls


@pytest.mark.parametrize("backend", [BUILT_IN, "Box"])
@pytest.mark.parametrize("action", ["sign in", "clear", "clear all", "refresh", "refresh service"])
async def test_a_refused_check_can_be_retried_immediately(today, backend, action):
    today.configure("Box", route=backend, show={"service": "STAN", "title": STAN_PAGE})
    today.refuse_once(backend, "catalogue.list_titles")
    assert await today.check() == ("needs_auth", {backend: 1})
    await today.web._refresh_managed(today.coord)
    assert _probe_call_count(today.engines[backend]) == 1

    query = ""
    if action == "sign in":
        today.later(seconds=1)
        today.signed_in(backend)
    elif action in ("clear", "clear all"):
        await today.clear(ONE if action == "clear" else ALL)
    else:
        query = "?refresh=1" if action == "refresh" else "?service=STAN"
    status, asked = await today.check(query)
    assert status == "found" and set(asked) == {backend}
    assert await today.check() == ("found", {})
    today.later(days=1)
    await today.web._refresh_managed(today.coord)
    assert _probe_call_count(today.engines[backend]) > 0


async def test_a_scheduled_refusal_stops_only_that_service_on_that_worker(world):
    world.configure("Box", "Attic", route="box", show={"service": "STAN", "title": STAN_PAGE})
    world.signed_in("Attic")
    local = world.engines[BUILT_IN]
    local.catalogue.services.append({"tag": "BINGE", "has_search": True, "auth_methods": ["cookies"]})
    world.refuse_once("Box", "catalogue.list_titles")
    await world.web._refresh_managed(world.coord)
    assert _probe_call_count(world.engines["Box"]) == 1
    assert _calls_for_service(local, "BINGE")

    local.calls.clear()
    world.later(days=1)
    await world.web._refresh_managed(world.coord)
    assert _probe_call_count(world.engines["Box"]) == 1
    assert _calls_for_service(local, "BINGE")
    world.route("STAN", "Attic")
    assert (await world.check())[0] == "found"
    assert _calls_for_service(world.engines["Attic"], "STAN")
    world.route("STAN", "Box")
    assert await world.check() == ("needs_auth", {})


async def test_a_refusal_also_holds_off_other_series_in_the_same_scan(world):
    world.configure(show={"service": "STAN", "title": STAN_PAGE})
    world.coord.sonarr.add_series({"id": 2, "tvdbId": 202, "title": "Other Show", "monitored": True})
    config = world.web.read_config(world.coord)
    config["series"][202] = {"service": "STAN", "title": "https://www.stan.com.au/watch/other"}
    world.web.write_config(config, world.coord)
    world.refuse_once(BUILT_IN, "catalogue.list_titles")
    await world.web._refresh_managed(world.coord)
    assert _probe_call_count(world.engines[BUILT_IN]) == 1


@pytest.mark.parametrize("mode", ["partial", "full"])
async def test_only_a_manual_library_recheck_retries_a_refused_service(world, mode):
    world.configure("Box", route="Box", show={"service": "STAN", "title": STAN_PAGE})
    world.refuse_once("Box", "catalogue.list_titles")
    assert await world.check() == ("needs_auth", {"Box": 1})
    settings = {**world.coord.settings(), "tv_recheck_days": 1, "tv_recheck_mode": mode}
    assert await world.web._start_recheck(world.coord, "tv", settings)
    await world.coord.rechecks["tv"].task
    assert _probe_call_count(world.engines["Box"]) == 1
    assert await world.web._start_recheck(world.coord, "tv", settings, mode)
    await world.coord.rechecks["tv"].task
    assert _probe_call_count(world.engines["Box"]) > 1
    assert await world.check() == ("found", {})


@pytest.mark.parametrize("request_name", ["catalogue.search", "catalogue.list_titles", "catalogue.list_tracks"])
async def test_a_refusal_keeps_known_episodes_and_qualities_without_picking_a_winner(world, request_name):
    if request_name != "catalogue.search":
        other = STAN_PAGE + "-another"
        catalogue = world.engines[BUILT_IN].catalogue
        catalogue.titles["STAN", other] = catalogue.titles["STAN", STAN_PAGE]
        catalogue.tracks["STAN", other] = catalogue.tracks["STAN", STAN_PAGE]
        world.configure(show={"sources": [{"service": "STAN", "title": url} for url in (STAN_PAGE, other)]})
    assert (await world.check())[0] == "found"
    url = f"/api/series/{FBI}/availability"
    before = {row["url"]: row["seasons"] for row in (await (await world.client.get(url)).json())["services"]}
    assert len(before) == (1 if request_name == "catalogue.search" else 2)
    assert all(seasons["1"]["episodes"] == 22 and seasons["1"]["quality"]["video"] for seasons in before.values())
    world.refuse_once(BUILT_IN, request_name)
    for query in ("?refresh=1", "?cached=1"):
        view = await (await world.client.get(url + query)).json()
        assert not view["winners"]
        assert {row["url"]: row["seasons"] for row in view["services"] if row["status"] == "needs_auth"} == before


@pytest.mark.parametrize("newer", [FBI, 202], ids=["same-series", "another-series"])
async def test_a_late_refusal_cannot_block_a_newer_successful_refresh(world, newer):
    world.configure("Box", route="Box", show={"service": "STAN", "title": STAN_PAGE})
    if newer != FBI:
        world.coord.sonarr.add_series({"id": 2, "tvdbId": newer, "title": "Other Show", "monitored": True})
        config = world.web.read_config(world.coord)
        config["series"][newer] = {"service": "STAN", "title": STAN_PAGE}
        world.web.write_config(config, world.coord)
    working = world.engine()
    answer, checking = await world.hold_refusal("Box")
    world.replace("Box", working)
    try:
        response = await world.client.get(f"/api/series/{newer}/availability?refresh=1")
        assert response.status == 200, await response.text()
        assert any(row["status"] == "found" and row["service"] == "STAN" for row in (await response.json())["services"])
    finally:
        answer.set()
        await checking
    saved = world.coord.state_db().get_cache_entries(world.web.AVAILABILITY_REFUSALS)
    assert saved["STAN@Box"]["evidence"] is None
    world.later(days=1)
    # A different series has no cached listing for FBI, so it also needs search and tracks.
    assert await world.check() == ("found", {"Box": 1 if newer == FBI else 3})


async def test_a_linked_service_whose_worker_needs_sign_in_is_never_asked_over_and_over(world):
    show = {"service": "STAN", "title": STAN_PAGE}
    world.configure("Box", route="Box", show=show)
    world.signed_in("Box", state="needs_user_action")
    for _ in range(48):
        assert await world.check() == ("needs_auth", {})
        with world.web.sonarr_sync.on_coordinator(world.coord):
            await world.web._refresh_managed(world.coord)
        assert _probe_call_count(world.engines["Box"]) == 0
        world.later(hours=1)


async def test_a_worker_named_by_the_series_or_its_source_is_not_the_engine_that_probes(world):
    """Only the service's default routes a probe, so its worker's record is the one that counts."""
    source = {"service": "STAN", "title": STAN_PAGE, "worker": "Attic", "backend": "Attic"}
    world.configure("Box", "Attic", route="Box", show={"worker": "Attic", "backend": "Attic", "sources": [source]})
    world.signed_in("Attic", state="needs_user_action")
    world.signed_in("Box")
    status, asked = await world.check()
    assert status == "found" and set(asked) == {"Box"}

    world.later(minutes=1)
    world.signed_in("Attic")
    world.signed_in("Box", state="needs_user_action")
    assert await world.check() == ("needs_auth", {})


async def test_a_worker_that_is_not_configured_any_more_never_borrows_the_built_in_record(world):
    world.configure("Box", route="Gone")
    world.signed_in(BUILT_IN, state="needs_user_action")
    assert "STAN" in await world.services()
    assert await world.check() == ("error", {})

    world.signed_in("Gone", state="needs_user_action")
    world.signed_in(BUILT_IN)
    assert "STAN" not in await world.services()


# ---- Clearing the cache (#670) ----

ONE, ALL = "cache/STAN/clear", "maintenance/clear-cache"
both_buttons = pytest.mark.parametrize("button", [ONE, ALL])


@pytest.fixture
def today(world):
    """``world`` on today's clock: a clear is stamped with the real time, and only newer records outlive it."""
    world.now = datetime.now(timezone.utc)
    return world


@both_buttons
@pytest.mark.parametrize(
    ("workers", "route", "backend"),
    [
        (("Box",), "Box", "Box"),
        (("Box",), "bOX", "Box"),
        (("Box",), "  box ", "Box"),
        ((" Box ",), "box", " Box "),
        (("Attic", "Box"), "box", "Box"),
    ],
)
async def test_a_cleared_cache_brings_the_workers_service_back(today, button, workers, route, backend):
    today.configure(*workers, route=route)
    today.signed_out(backend)
    assert await today.check() == (None, {})
    assert "STAN" not in await today.services()

    await today.clear(button)
    assert "STAN" in await today.services()
    status, asked = await today.check()
    assert status == "found" and set(asked) == {backend}
    assert await today.check() == ("found", {})


@both_buttons
async def test_a_cleared_cache_brings_a_linked_service_back(today, button):
    today.configure("Box", route="box", show={"service": "STAN", "title": STAN_PAGE})
    today.signed_out("Box")
    assert await today.check() == ("needs_auth", {})
    await today.clear(button)
    status, asked = await today.check()
    assert status == "found" and set(asked) == {"Box"}


@both_buttons
@pytest.mark.parametrize("backend", [BUILT_IN, "Box"])
async def test_a_linked_service_still_signed_out_after_the_clear_goes_out_again(today, button, backend):
    """A worker's service goes out as the built-in engine's does, with the same message."""
    today.configure("Box", route=backend, show={"service": "STAN", "title": STAN_PAGE})
    today.signed_out(backend)
    assert await today.check() == ("needs_auth", {})
    assert await today.message() == "Sign in required"

    await today.clear(button)
    today.refuse_once(backend, "catalogue.list_titles")
    assert await today.check() == ("needs_auth", {backend: 1})
    assert await today.message() == "Sign in again"
    assert await today.check() == ("needs_auth", {})

    today.later(minutes=1)
    today.signed_out(backend)  # the next download there fails too
    assert await today.check() == ("needs_auth", {})
    assert await today.message() == "Sign in required"


@both_buttons
@pytest.mark.parametrize("backend", [BUILT_IN, "Box"])
async def test_a_service_still_signed_out_after_the_clear_goes_out_again(today, button, backend):
    today.configure("Box", route=backend)
    today.signed_out(backend)
    await today.clear(button)
    today.refuse_once(backend)
    assert await today.check() == ("needs_auth", {backend: 1})
    assert await today.check() == ("needs_auth", {})

    today.later(minutes=1)
    today.signed_out(backend)
    assert "STAN" not in await today.services()
    assert await today.check() == (None, {})


@pytest.mark.parametrize(
    ("button", "built_in"),
    [(ONE, {"STAN": "unknown", "NINE": "needs_user_action"}), (ALL, {"STAN": "unknown", "NINE": "unknown"})],
)
async def test_a_clear_leaves_every_other_workers_and_services_record_alone(today, button, built_in):
    """The built-in engine's records are cleared as before: its cache is the one that was emptied."""
    today.configure("Box", "Attic", route="box")
    for service in ("STAN", "NINE"):
        for backend in (BUILT_IN, "Box", "Attic"):
            today.signed_out(backend, service=service)
    others = {key: "needs_user_action" for key in ("NINE@Box", "STAN@Attic", "NINE@Attic")}
    await today.clear(button)
    assert today.records() == {**built_in, "STAN@Box": "unknown", **others}


@both_buttons
async def test_a_service_on_the_built_in_engine_clears_no_workers_record(today, button):
    """A worker written on a series has never routed a check, so a clear doesn't follow it either."""
    today.configure("Box", show={"service": "STAN", "title": STAN_PAGE, "worker": "Box"})
    today.signed_out(BUILT_IN)
    today.signed_out("Box")
    await today.clear(button)
    assert today.records() == {"STAN": "unknown", "STAN@Box": "needs_user_action"}
    status, asked = await today.check()
    assert status == "found" and set(asked) == {BUILT_IN}


async def test_clearing_all_caches_clears_each_service_on_its_own_worker(today):
    today.configure("Box", "Attic", route="Box")
    today.route("NINE", "attic")
    for service in ("STAN", "NINE"):
        for backend in ("Box", "Attic"):
            today.signed_out(backend, service=service)
    await today.clear(ALL)
    out = "needs_user_action"
    assert today.records() == {"STAN@Box": "unknown", "NINE@Attic": "unknown", "STAN@Attic": out, "NINE@Box": out}


@both_buttons
async def test_a_clear_finds_the_record_of_a_route_written_by_hand_in_another_case(today, button):
    today.configure("Box")
    today.route("stan", "box")
    today.signed_out("Box")
    assert "STAN" not in await today.services()
    await today.clear(button)
    assert today.records()["STAN@Box"] == "unknown"
    assert "STAN" in await today.services()


@both_buttons
async def test_a_clear_works_for_a_worker_that_is_not_configured_any_more(today, button):
    today.configure("Box", route="Gone")
    today.signed_out("Gone")
    today.signed_out("Box")
    assert await today.check() == (None, {})
    await today.clear(button)
    assert today.records()["STAN@Box"] == "needs_user_action"
    assert await today.check() == ("error", {})  # as for any route to a missing worker


@both_buttons
async def test_a_clear_never_asks_the_worker_so_it_works_while_it_is_offline(today, button):
    today.configure("Box", route="Box")
    working = today.engine()
    today.signed_out("Box")
    today.engines["Box"].on_call("system.health", today.offline)
    today.engines["Box"].calls.clear()
    await today.clear(button)
    assert today.engines["Box"].calls == []
    assert (await today.check())[0] == "error"  # asked, and not called signed out

    today.replace("Box", working)
    today.later(days=1)
    status, asked = await today.check()
    assert status == "found" and set(asked) == {"Box"}


@both_buttons
async def test_a_clear_during_a_check_is_not_lost_when_the_check_is_saved(today, button):
    """The check began before the clear, so its answer is saved under the old sign-in state and asked for again."""
    today.configure("Box", route="Box", show={"service": "STAN", "title": STAN_PAGE})
    working = today.engine()
    today.signed_in("Box")
    answer, checking = await today.hold_refusal("Box")
    await today.clear(button)
    answer.set()
    assert (await checking)[0] == "needs_auth"

    today.replace("Box", working)
    status, calls = await today.check()
    assert status == "found" and set(calls) == {"Box"}


@both_buttons
@pytest.mark.parametrize("ends", ["validated", "needs_user_action"])
async def test_a_download_that_ends_after_the_clear_has_the_last_word(today, button, ends):
    today.configure("Box", route="Box")
    today.signed_out("Box")
    today.engines["Box"].on_call("jobs.list", lambda **_: [{"service": "STAN", "status": "downloading"}])
    await today.clear(button)
    assert today.records()["STAN@Box"] == "unknown"
    today.signed_in("Box", state=ends)
    assert today.records()["STAN@Box"] == ends
    assert ("STAN" in await today.services()) is (ends == "validated")


@both_buttons
@pytest.mark.parametrize("damaged", ["settings", "service_defaults"])
async def test_a_clear_is_still_recorded_when_a_section_of_the_config_is_damaged(today, button, damaged):
    today.signed_out(BUILT_IN)
    path = today.coord.config_store.config_path()
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()), damaged: 3}))
    await today.clear(button)
    assert today.records() == {"STAN": "unknown"}


@both_buttons
@pytest.mark.parametrize("damaged", [3, {"Box": 3}, [3]])
async def test_a_clear_is_still_recorded_when_the_workers_list_is_damaged(today, button, damaged):
    today.configure("Box", route="Box")
    today.signed_out("Box")
    path = today.coord.config_store.config_path()
    config = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({**config, "settings": {**config["settings"], "workers": damaged}}))
    await today.clear(button)
    assert today.records() == {"STAN@Box": "unknown"}


@both_buttons
@pytest.mark.parametrize("damage", [None, "{", "[]", '{"Box": 3}'])
@pytest.mark.parametrize("name", ["authentication.json", "authentication-cleared.json"])
async def test_a_clear_works_with_damaged_or_missing_records(today, button, damage, name):
    today.configure("Box", route="Box")
    card = {"service": "STAN", "backend": "Box", "auth_failures": {"STAN": today.now.isoformat()}}
    today.signed_out("Box")
    path = today.coord.data_path(name)
    path.unlink(missing_ok=True) if damage is None else path.write_text(damage)

    def state() -> str:
        with today.web.sonarr_sync.on_coordinator(today.coord):
            return today.web.authentication_status([card], [])["STAN@Box"]["state"]

    assert state() == "needs_user_action"  # the download's own record still says so
    await today.clear(button)
    assert state() == "unknown"


async def test_late_success_cannot_clear_a_newer_refusal_on_another_series(world):
    world.configure("Box", route="Box", show={"service": "STAN", "title": STAN_PAGE})
    world.coord.sonarr.add_series({"id": 2, "tvdbId": 202, "title": "Other Show", "monitored": True})
    config = world.web.read_config(world.coord)
    config["series"][202] = {"service": "STAN", "title": STAN_PAGE}
    world.web.write_config(config, world.coord)
    working = world.engine()
    asked, answer = threading.Event(), threading.Event()

    async def held(*args, **kwargs):
        asked.set()
        assert await asyncio.to_thread(answer.wait, 10)
        return await working.catalogue.list_titles(*args, **kwargs)

    world.engines["Box"].on_call("catalogue.list_titles", held)
    checking = asyncio.create_task(world.check())
    try:
        assert await asyncio.to_thread(asked.wait, 10)
        world.replace("Box", working)
        world.refuse_once("Box", "catalogue.list_titles")
        response = await world.client.get("/api/series/202/availability?refresh=1")
        assert (await response.json())["services"][0]["status"] == "needs_auth"
    finally:
        answer.set()
        assert (await checking)[0] == "found"
    world.later(days=1)
    assert await world.check() == ("needs_auth", {})


async def test_due_discovery_respects_a_saved_refusal(world):
    world.refuse_once(BUILT_IN)
    assert await world.check() == ("needs_auth", {BUILT_IN: 1})
    await world.web._discover_due(world.coord, {"tvdbId": FBI, "title": "FBI"}, {})
    assert _probe_call_count(world.engines[BUILT_IN]) == 1


async def test_unreadable_refusal_cache_still_allows_checks(world, monkeypatch):
    db = world.coord.state_db()
    read = db.get_cache_entries

    def failing(store, *args, **kwargs):
        if store == world.web.AVAILABILITY_REFUSALS:
            raise OSError("unavailable")
        return read(store, *args, **kwargs)

    monkeypatch.setattr(db, "get_cache_entries", failing)
    assert (await world.check())[0] == "found"


async def test_auth_change_then_refusal_preserves_known_listing(world):
    assert (await world.check())[0] == "found"
    before = world.web._read_availability_entry(world.coord, str(FBI))
    world.signed_in(BUILT_IN)
    world.refuse_once(BUILT_IN)
    assert (await world.check("?refresh=1"))[0] == "needs_auth"
    assert before["service_signatures"]["STAN"] != world.signature()
    after = world.web._read_availability_entry(world.coord, str(FBI))
    assert after["services"][0]["seasons"] == before["services"][0]["seasons"]


async def test_switching_worker_then_refusal_does_not_reuse_another_workers_listing(world):
    world.configure("Box")
    assert (await world.check())[0] == "found"
    world.route("STAN", "Box")
    world.refuse_once("Box")
    assert (await world.check("?refresh=1"))[0] == "needs_auth"
    after = world.web._read_availability_entry(world.coord, str(FBI))
    assert not after["services"][0]["seasons"]


async def test_network_error_during_manual_retry_does_not_clear_a_refusal(world):
    world.refuse_once(BUILT_IN)
    assert (await world.check())[0] == "needs_auth"
    world.engines[BUILT_IN].fail_next("catalogue.search", EngineError(APIErrorCode.NETWORK_ERROR, "Offline"))
    assert (await world.check("?refresh=1"))[0] == "error"
    assert await world.check() == ("needs_auth", {})


async def test_rerouting_records_the_new_workers_first_refusal_only_once(world):
    world.configure("Box", "Attic", route="Box", show={"service": "STAN", "title": STAN_PAGE})
    world.refuse_once("Box", "catalogue.list_titles")
    assert await world.check() == ("needs_auth", {"Box": 1})
    world.route("STAN", "Attic")
    world.refuse_once("Attic", "catalogue.list_titles")
    assert await world.check() == ("needs_auth", {"Attic": 1})
    saved = world.coord.state_db().get_cache_entries(world.web.AVAILABILITY_REFUSALS)
    assert saved["STAN@Attic"]["evidence"] and saved["STAN@Box"]["evidence"]
    for _ in range(48):
        world.later(hours=1)
        await world.web._refresh_managed(world.coord)
    assert _probe_call_count(world.engines["Attic"]) == 1


def test_refusal_keeps_a_separate_title_only_error_without_duplicating_the_refusal():
    known = {"service": "STAN", "url": STAN_PAGE, "status": "found", "seasons": {"1": {"episodes": 22}}}
    error = {"service": "STAN", "title": "Another listing", "status": "error", "error": "Offline"}
    refusal = {"service": "STAN", "status": "needs_auth", "error": "Sign in required"}
    rows = availability._keep_refused_listings([refusal, error], [known])
    assert len(rows) == 2
    assert rows[0]["status"] == "needs_auth" and rows[0]["seasons"] == known["seasons"]
    assert rows[1] == error


async def test_clear_all_retries_a_worker_routed_in_lowercase_without_download_history(today):
    today.configure("Box", show={"service": "STAN", "title": STAN_PAGE})
    today.route("stan", "box")
    today.refuse_once("Box", "catalogue.list_titles")
    assert await today.check() == ("needs_auth", {"Box": 1})
    await today.clear(ALL)
    assert (await today.check())[0] == "found"


async def test_cached_view_keeps_quality_when_another_series_is_refused(world):
    world.configure(show={"service": "STAN", "title": STAN_PAGE})
    world.coord.sonarr.add_series({"id": 2, "tvdbId": 202, "title": "Other Show", "monitored": True})
    config = world.web.read_config(world.coord)
    config["series"][202] = {"service": "STAN", "title": STAN_PAGE}
    world.web.write_config(config, world.coord)
    url = "/api/series/202/availability"
    before = (await (await world.client.get(url)).json())["services"][0]
    assert before["seasons"]["1"]["quality"]["video"]
    world.refuse_once(BUILT_IN, "catalogue.list_titles")
    assert await world.check("?refresh=1") == ("needs_auth", {BUILT_IN: 1})
    cached = await (await world.client.get(url + "?cached=1")).json()
    assert _probe_call_count(world.engines[BUILT_IN]) == 1
    assert not cached["winners"] and not cached["configured_winners"]
    [row] = cached["services"]
    assert row["status"] == "needs_auth" and row["seasons"] == before["seasons"]


@pytest.mark.parametrize("mode", ["partial", "full"])
async def test_manual_library_retry_stops_after_the_first_fresh_refusal(world, mode):
    world.configure(show={"service": "STAN", "title": STAN_PAGE})
    world.coord.sonarr.add_series({"id": 2, "tvdbId": 202, "title": "Other Show", "monitored": True})
    config = world.web.read_config(world.coord)
    config["series"][202] = {"service": "STAN", "title": STAN_PAGE}
    world.web.write_config(config, world.coord)
    world.refuse_once(BUILT_IN, "catalogue.list_titles")
    assert await world.check() == ("needs_auth", {BUILT_IN: 1})
    world.refuse_once(BUILT_IN, "catalogue.list_titles")
    assert await world.web._start_recheck(world.coord, "tv", world.coord.settings(), mode)
    await world.coord.rechecks["tv"].task
    assert _probe_call_count(world.engines[BUILT_IN]) == 2
