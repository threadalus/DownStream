"""A service that refuses the filters of a track listing (#288) or fails it (#608), by every way one is asked for."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
from collections.abc import Callable, Iterator
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from aiohttp import web

from downstream.downloader.core import remote_service
from downstream.downloader.core.api import (
    auth_policy,
    download_worker,
    relay_pool,
    service_launch,
    service_options,
    session_store,
)
from downstream.downloader.core.api.auth_policy import api_key_authentication
from downstream.downloader.core.api.errors import EngineError, listing_error
from downstream.downloader.core.api.job_channel import JobPayload, WorkerResult
from downstream.downloader.core.api.routes import setup_routes
from downstream.downloader.core.cacher import Cacher
from downstream.downloader.core.config import config
from downstream.downloader.core.engine import EmbeddedEngine, EngineConfig, FakeEngine, RemoteWorkerEngine, TrackList
from downstream.downloader.core.engine.sync_adapter import SyncEngine, get_default_loop_bridge
from downstream.downloader.core.remote_protocol import APIErrorCode
from downstream.downloader.core.service import Service, TrackRequest
from downstream.downloader.core.services import Services
from downstream.downloader.core.title_source import TitleSource
from downstream.downloader.core.titles import Episode, Series
from downstream.downloader.core.tracks import Chapters, Tracks, Video
from downstream.downloader.core.utils import ip_info
from downstream.services.AMZN import AMZN
from downstream.services.STAN import STAN
from downstream.web import quality, sync
from tests.downloader.remote.sessions import stub_service_build
from tests.web.test_sync import episode, load

KEY = "refused-filters-key"
BATCH = ["S01E01", "S01E02"]
AV1_ONLY = {"name": "AV1 only", "steps": [{"codec": "AV1", "range": "", "min": 0, "max": 0}]}
OTHER_FAILURES = [
    Exception("Invalid credentials provided"),
    Exception("Not available in your region"),
    ConnectionError("Connection refused"),
]
SIGNED_OUT = (
    "Stan authentication failed: session expired or access was denied; export current Australian account cookies"
)
FAILURES = {  # as adapters raise them: the same type as a missing manifest
    "AUTH_FAILED": SIGNED_OUT,
    "GEOFENCE": "Not available in your region",
    "NETWORK_ERROR": "Stan network request failed or returned invalid JSON",
}
REFUSED_LADDER = {"AMZN": quality.EVERY_TRACK, "STAN": AV1_ONLY}


def no_manifest() -> Exception:
    return ValueError("Amazon returned no DASH manifest")


def signed_out() -> Exception:
    return ValueError(SIGNED_OUT)


def amazon_refusal() -> Exception:
    hdr = SimpleNamespace(track_request=TrackRequest(ranges=[Video.Range.HDR10]))
    with pytest.raises(ValueError, match="SDR video only") as caught:
        AMZN._streaming_technology(hdr)  # type: ignore[arg-type]
    return caught.value


class Accepted(Exception):
    """The adapter's own filter check let the request through."""


class StandIn(TitleSource):
    """An adapter that checks filters with AMZN's or STAN's own code and answers every accepted request itself."""

    drm_type = "Widevine"
    tag = "AMZN"
    failing: dict[int, Callable[[], BaseException]] = {}
    episodes = 2
    asked: list[dict[str, Any]] = []
    get_tracks_for_variants = Service.get_tracks_for_variants

    def __init__(self, parent: Any) -> None:
        params = parent.params
        self.ctx = SimpleNamespace(parent=parent)  # type: ignore[assignment]
        self.log = logging.getLogger("stand-in")
        self.session = requests.Session()
        self.cache = Cacher(self.tag)
        self._input_bridge: Any = None
        self._auth = SimpleNamespace(prepare_stream_allocation=self.accept)
        self.track_request = TrackRequest(
            codecs=list(params.get("vcodec") or []),
            ranges=list(params.get("range_") or []) or [Video.Range.SDR],
            best_available=bool(params.get("best_available")),
            range_fallback=bool(params.get("range_fallback")),
        )
        self.asked.append({"codecs": self.track_request.codecs, "range_fallback": self.track_request.range_fallback})

    @staticmethod
    def accept() -> None:
        raise Accepted

    def authenticate(self, cookies: Any = None, credential: Any = None) -> None:
        return None

    def get_titles(self) -> Series:
        numbers = range(1, self.episodes + 1)
        return Series([Episode(id_=f"ep-{n}", service=StandIn, title="Show", season=1, number=n) for n in numbers])

    def content(self, title: Episode) -> Tracks:
        if failure := self.failing.get(getattr(title, "number", 1)):  # a film has none
            raise failure()
        return Tracks(
            Video(
                url=f"https://cdn.example/{title.id}.mp4",
                language="en",
                codec=Video.Codec.AVC,
                range_=Video.Range.SDR,
                width=1920,
                height=1080,
                bitrate=8_000_000,
                id_=f"{title.id}-video",
            )
        )

    def variant(self, title: Episode, codec: Any, range_: Any) -> Tracks:
        try:
            STAN._get_tracks_variant(self, title, codec, range_)  # type: ignore[arg-type]
        except Accepted:
            return self.content(title)
        raise AssertionError("STAN answered without a stream")

    def get_tracks(self, title: Episode) -> Tracks:
        if self.tag == "STAN":
            return self.get_tracks_for_variants(title, self.variant)  # type: ignore[arg-type, misc]
        tracks = self.content(title)  # as AMZN, which asks for the title's playback envelope before its filter check
        AMZN._streaming_technology(self)  # type: ignore[arg-type]
        return tracks

    def get_chapters(self, title: Episode) -> Chapters:
        return Chapters()


@pytest.fixture(params=["AMZN", "STAN"])
def adapter(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> type[StandIn]:
    monkeypatch.setattr(StandIn, "tag", request.param)
    monkeypatch.setattr(StandIn, "failing", {})
    monkeypatch.setattr(StandIn, "asked", [])
    monkeypatch.setattr(config, "credentials", {})
    monkeypatch.setattr(config.directories, "cache", tmp_path / "cache")
    monkeypatch.setattr(config.directories, "cookies", tmp_path / "cookies")
    monkeypatch.setattr(auth_policy, "validate_service", lambda service, policy=None: service)
    monkeypatch.setattr(auth_policy, "resolve_handler_proxy", lambda *args: (None, []))
    monkeypatch.setattr(auth_policy, "server_account_for", lambda *args: False)
    monkeypatch.setattr(service_launch, "server_login_material", lambda *args: (None, None))
    monkeypatch.setattr(Services, "load", lambda service: StandIn)
    stub_service_build(monkeypatch, lambda: None)
    monkeypatch.setattr(service_options, "instantiate_service", lambda parent, *args: StandIn(parent))
    return StandIn


@pytest.fixture
def server(adapter: type[StandIn], monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The real REST routes on a loopback port: a remote worker, and the far end of a relay."""
    monkeypatch.setattr(session_store, "session_store", None)
    monkeypatch.setattr(config, "serve", {})
    app = web.Application(middlewares=[api_key_authentication])
    app["config"] = {"users": [KEY]}
    setup_routes(app)

    async def close_store(_: web.Application) -> None:
        await session_store.get_session_store().close()

    app.on_cleanup.append(close_store)
    loop = asyncio.new_event_loop()
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", 0).start())
    thread = Thread(target=loop.run_forever, daemon=True)
    thread.start()
    host, port = runner.addresses[0][:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)
        loop.close()


@pytest.fixture(params=["engine", "http", "relay"])
def route(
    request: pytest.FixtureRequest, adapter: type[StandIn], monkeypatch: pytest.MonkeyPatch
) -> Iterator[SimpleNamespace]:
    """A way to ask: this process's engine, a remote worker's REST API, or a ``remote_services`` relay."""
    extra: dict[str, Any] = {}
    engine: Any = EmbeddedEngine()
    if request.param != "engine":
        url = request.getfixturevalue("server")
        if request.param == "http":
            engine = RemoteWorkerEngine(url, api_key=KEY, name="worker")
        else:
            extra = {"remote": "far"}
            monkeypatch.setattr(config, "remote_services", {"far": {"url": url, "api_key": KEY}})
            monkeypatch.setattr(remote_service, "remote_service_list", lambda name: [{"tag": adapter.tag}])
            monkeypatch.setattr(relay_pool, "_remote_pool", {})
    bridged = SyncEngine(engine)
    yield SimpleNamespace(name=request.param, engine=bridged, extra=extra)
    leases = list(relay_pool._remote_pool.values())
    relay_pool.close_remote_services([lease.service for lease in leases if lease.service])
    if request.param == "http":
        get_default_loop_bridge().run(engine.close())


def ask(route: SimpleNamespace, wanted: list[str], ladder: dict | None, adapter: type[StandIn]) -> list[dict]:
    """The episodes as DownStream's own caller gets them."""
    request = {"service": adapter.tag, "title_id": "show", "wanted": wanted, **route.extra}
    return sync.list_tracks({"service": adapter.tag}, {}, request, ladder, route.engine)


def refusal(route: SimpleNamespace, wanted: list[str], adapter: type[StandIn]) -> EngineError:
    """The error of one filtered listing, with no caller to retry it."""
    filters = {"service_params": {}, "range_": ["DV", "HDR10"], "vcodec": ["AV1"], "range_fallback": True}
    with pytest.raises(EngineError) as caught:
        route.engine.catalogue.list_tracks(adapter.tag, "show", wanted=wanted, options={**filters, **route.extra})
    return caught.value


def numbers(episodes: list[dict]) -> list[int]:
    return [ep["title"]["number"] for ep in episodes if ep["video"]]


def test_a_batch_refused_for_its_filters_is_listed_again_without_them(
    route: SimpleNamespace, adapter: type[StandIn]
) -> None:
    assert numbers(ask(route, BATCH, REFUSED_LADDER[adapter.tag], adapter)) == [1, 2]
    assert [plan["range_fallback"] for plan in adapter.asked] == [True, False]


def test_a_batch_refused_for_its_filters_has_one_code_on_every_route(
    route: SimpleNamespace, adapter: type[StandIn]
) -> None:
    error = refusal(route, BATCH, adapter)
    assert (error.code, error.http_status) == ("FILTERS_REJECTED", 400)
    assert error.details["refused_episodes"] == ["S1E01", "S1E02"]
    assert error.details["unavailable_episodes"] == []
    assert error.message.startswith(
        f"{adapter.tag} refused the codec or range for S1E01, S1E02. Ask again without vcodec and range_."
    )


def test_one_refused_episode_names_the_reason_and_what_to_do(route: SimpleNamespace, adapter: type[StandIn]) -> None:
    reason = {"AMZN": "Amazon playback currently supports AVC", "STAN": "Stan web playback currently supports SDR"}
    assert (
        "The streaming service refused the codec or range. "
        f"Leave both out, or choose ones it offers: {reason[adapter.tag]} video only"
    ) in refusal(route, ["S01E01"], adapter).message


def test_a_batch_without_manifests_is_asked_for_once(route: SimpleNamespace, adapter: type[StandIn]) -> None:
    adapter.failing = {1: no_manifest, 2: no_manifest}
    assert numbers(ask(route, BATCH, quality.EVERY_TRACK, adapter)) == []
    assert len(adapter.asked) == 1


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
def test_a_batch_without_manifests_is_still_no_content(route: SimpleNamespace, adapter: type[StandIn]) -> None:
    adapter.failing = {1: no_manifest, 2: no_manifest}
    error = refusal(route, BATCH, adapter)
    assert (error.code, error.http_status) == ("NO_CONTENT", 404)
    assert error.details["unavailable_episodes"] == ["S1E01", "S1E02"]
    assert ask(route, BATCH, quality.EVERY_TRACK, adapter) == []


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
def test_a_mixed_batch_keeps_the_refused_episode(route: SimpleNamespace, adapter: type[StandIn]) -> None:
    adapter.failing = {2: no_manifest}
    error = refusal(route, BATCH, adapter)
    assert error.code == "FILTERS_REJECTED"
    assert error.details["refused_episodes"] == ["S1E01"]
    assert error.details["unavailable_episodes"] == ["S1E02"]
    adapter.asked.clear()
    assert numbers(ask(route, BATCH, quality.EVERY_TRACK, adapter)) == [1]
    assert len(adapter.asked) == 2


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
@pytest.mark.parametrize("failure", [no_manifest, amazon_refusal], ids=["no-manifest", "refused"])
def test_a_batch_with_a_success_lists_it_and_names_the_rest(
    route: SimpleNamespace, adapter: type[StandIn], failure: Callable[[], Exception]
) -> None:
    adapter.failing = {2: failure}
    found = route.engine.catalogue.list_tracks(adapter.tag, "show", wanted=BATCH, options=route.extra)
    assert numbers(found.raw["episodes"]) == [1]
    assert found.raw["unavailable_episodes"] == ["S1E02"]


def test_one_episode_refused_for_its_filters_is_listed_again_without_them(
    route: SimpleNamespace, adapter: type[StandIn]
) -> None:
    [episode] = ask(route, ["S01E01"], REFUSED_LADDER[adapter.tag], adapter)
    assert episode["title"]["number"] == 1 and episode["video"]
    assert len(adapter.asked) == 2


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
def test_one_episode_without_a_manifest_is_asked_for_once(route: SimpleNamespace, adapter: type[StandIn]) -> None:
    adapter.failing = {1: no_manifest}
    with pytest.raises(EngineError, match="no DASH manifest"):
        ask(route, ["S01E01"], quality.EVERY_TRACK, adapter)
    assert len(adapter.asked) == 1


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
@pytest.mark.parametrize("failure", OTHER_FAILURES, ids=["sign-in", "region", "network"])
def test_a_sign_in_region_or_network_failure_is_never_a_refusal(
    route: SimpleNamespace, adapter: type[StandIn], failure: Exception
) -> None:
    adapter.failing = {1: lambda: failure, 2: lambda: failure}
    assert refusal(route, BATCH, adapter).code != "FILTERS_REJECTED"
    adapter.asked.clear()
    with pytest.raises(EngineError, match=str(failure)):
        ask(route, BATCH, quality.EVERY_TRACK, adapter)
    assert len(adapter.asked) == 1

    adapter.failing = {2: lambda: failure}  # beside a refused episode: named apart from it
    mixed = refusal(route, BATCH, adapter)
    assert mixed.details["refused_episodes"] == ["S1E01"]
    assert mixed.details["unavailable_episodes"] == ["S1E02"]


def failed(route: SimpleNamespace, wanted: list[str], adapter: type[StandIn]) -> EngineError:
    """The error of one listing without filters."""
    with pytest.raises(EngineError) as caught:
        route.engine.catalogue.list_tracks(adapter.tag, "show", wanted=wanted, options=route.extra)
    return caught.value


def codes(rows: list[dict[str, Any]]) -> dict[str, str]:
    assert len({row["episode"] for row in rows}) == len(rows)
    return {row["episode"]: row["error_code"] for row in rows}


@pytest.mark.parametrize("code", FAILURES)
def test_a_batch_that_fails_for_one_reason_reports_it(
    route: SimpleNamespace, adapter: type[StandIn], code: str
) -> None:
    adapter.failing = {n: lambda: ValueError(FAILURES[code]) for n in (1, 2)}
    error = failed(route, BATCH, adapter)
    alone = failed(route, ["S01E01"], adapter)
    assert (error.code, error.http_status) == (code, EngineError.default_http_status(code))  # type: ignore[arg-type]
    assert error.retryable is (code == "NETWORK_ERROR")
    assert FAILURES[code] in error.message and FAILURES[code] in alone.message
    assert error.details["unavailable_episodes"] == ["S1E01", "S1E02"]
    assert codes(error.details["unavailable_reasons"]) == {"S1E01": code, "S1E02": code}

    with pytest.raises(EngineError) as caught:  # with range_fallback, which a ladder sets
        ask(route, BATCH, quality.EVERY_TRACK, adapter)
    assert caught.value.code == code


def test_a_batch_that_fails_for_several_reasons_reports_the_first_that_is_not_a_missing_episode(
    route: SimpleNamespace, adapter: type[StandIn]
) -> None:
    adapter.episodes = 4
    adapter.failing = {
        1: no_manifest,
        2: signed_out,
        3: lambda: ConnectionError("Connection refused"),
        4: lambda: SystemExit(1),
    }
    error = failed(route, ["S01E01-S01E04"], adapter)
    assert error.code == "AUTH_FAILED" and SIGNED_OUT in error.message
    assert codes(error.details["unavailable_reasons"]) == {
        "S1E01": "NO_CONTENT",
        "S1E02": "AUTH_FAILED",
        "S1E03": "NETWORK_ERROR",
        "S1E04": "SERVICE_ERROR",
    }


def test_a_mixed_batch_says_why_each_episode_failed(route: SimpleNamespace, adapter: type[StandIn]) -> None:
    adapter.episodes = 4
    adapter.failing = {2: no_manifest, 3: amazon_refusal, 4: signed_out}
    found = route.engine.catalogue.list_tracks(adapter.tag, "show", wanted=["S01E01-S01E04"], options=route.extra).raw
    assert [ep["title"]["number"] for ep in found["episodes"]] == [1]
    assert found["unavailable_episodes"] == ["S1E02", "S1E03", "S1E04"]
    assert codes(found["unavailable_reasons"]) == {
        "S1E02": "NO_CONTENT",
        "S1E03": "FILTERS_REJECTED",
        "S1E04": "AUTH_FAILED",
    }
    assert "no DASH manifest" in found["unavailable_reasons"][0]["message"]
    assert SIGNED_OUT in found["unavailable_reasons"][2]["message"]


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
@pytest.mark.parametrize("failing", [(1, 2), (2,)], ids=["all", "some"])
def test_the_reasons_of_a_batch_hold_no_secret(
    route: SimpleNamespace, adapter: type[StandIn], failing: tuple[int, ...], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    reason = "Login failed for https://me:hunter2@amazon.example/in?token=s3cr3t-value"
    adapter.failing = {n: lambda: ValueError(reason) for n in failing}
    if len(failing) == 2:
        error = failed(route, BATCH, adapter)
        answer = {"message": error.message, "details": error.details}
    else:
        answer = route.engine.catalogue.list_tracks(adapter.tag, "show", wanted=BATCH, options=route.extra).raw
    logged = " ".join(r.getMessage() for r in caplog.records if r.name == "downstream.engine")
    for text in (json.dumps(answer), logged):
        assert "Login failed for" in text
        assert "hunter2" not in text and "s3cr3t-value" not in text


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
def test_a_cancelled_batch_ends_as_cancelled_and_asks_no_further_episode(adapter: type[StandIn]) -> None:
    started, release = Event(), Event()
    asked: list[int] = []

    def hang() -> Exception:
        asked.append(1)
        started.set()
        assert release.wait(30)
        return ValueError(SIGNED_OUT)

    adapter.failing = {1: hang, 2: lambda: asked.append(2) or ValueError(SIGNED_OUT)}  # type: ignore[func-returns-value]

    async def cancel() -> None:
        listing = asyncio.create_task(EmbeddedEngine().catalogue.list_tracks(adapter.tag, "show", wanted=BATCH))
        try:
            assert await asyncio.to_thread(started.wait, 30)
            listing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await listing
        finally:
            release.set()

    asyncio.run(cancel())
    assert asked == [1]


@pytest.fixture
def library(adapter: type[StandIn], monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> SimpleNamespace:
    """A series of four 720p files, each with an upgrade to 1080p that an earlier check found on the service."""
    from downstream.web import web as module

    sync_module = load(tmp_path, monkeypatch)
    page = importlib.reload(module)
    steps = [{"codec": "AVC", "range": "SDR", "min": h, "max": h} for h in (1080, 720)]
    config_file = sync_module.read_file()
    config_file["quality_ladders"] = [{"name": "L", "steps": steps}]
    config_file["series"] = {1: {"service": adapter.tag, "title": "show", "ladder": "L"}}
    files = [
        {
            "id": n,
            "seriesId": 7,
            "seasonNumber": 1,
            "episodeNumber": n,
            "hasFile": True,
            "episodeFileId": 70 + n,
            "episodeFile": {"id": 70 + n, "mediaInfo": {"resolution": "1280x720", "videoCodec": "h264"}},
        }
        for n in (1, 2, 3, 4)
    ]
    extra: dict[str, Any] = {}
    monkeypatch.setattr(sync_module, "read_file", lambda *args: config_file)
    monkeypatch.setattr(sync_module, "sonarr_series", lambda wanted: {1: {"id": 7, "tvdbId": 1, "title": "Show"}})
    monkeypatch.setattr(sync_module, "sonarr_get", lambda path, **params: files)
    monkeypatch.setattr(
        sync_module,
        "download_request",
        lambda show, *args: {"service": show["service"], "title_id": "show", "wanted": [], **extra},
    )
    monkeypatch.setitem(sync_module.SETTINGS, "upgrade_recheck_days", 0)  # every check asks again
    monkeypatch.setattr(page, "UPGRADE_PAUSE", 0)
    adapter.episodes = 4

    def check(engine: Any) -> SimpleNamespace:
        sync_module.set_engine(engine)
        complete = page.scan_upgrades()
        seen = page.read_json(page.upgrades_seen_file(), {})
        return SimpleNamespace(
            complete=complete,
            errors=page.upgrade_errors,
            found=sorted(item["episodeId"] for item in page.read_json(page.UPGRADES_FILE, {})["items"]),
            absent=sorted(int(id_) for id_, kept in seen.items() if kept.get("absent")),
            kept=sorted(int(id_) for id_, kept in seen.items() if kept["item"]),
        )

    return SimpleNamespace(check=check, show=config_file["series"][1], config=config_file)


def missing(adapter: type[StandIn]) -> list[int]:
    """Episode 2 when it has no manifest. With ``range_fallback``, STAN lists it without tracks instead."""
    return [2] if adapter.tag == "AMZN" else []


WEB_ROUTES = pytest.mark.parametrize("route", ["engine", "http"], indirect=True)  # a relay's tracks are never checked


@WEB_ROUTES
@pytest.mark.parametrize("code", FAILURES)
def test_an_upgrade_check_whose_batch_fails_keeps_every_earlier_find(
    route: SimpleNamespace,
    adapter: type[StandIn],
    library: SimpleNamespace,
    code: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = library.check(route.engine)
    assert (first.complete, first.found, first.absent) == (True, [1, 2, 3, 4], [])
    adapter.failing = {n: lambda: ValueError(FAILURES[code]) for n in (1, 2, 3, 4)}
    after = library.check(route.engine)
    assert (after.complete, after.errors) == (False, 1)
    assert (after.found, after.kept, after.absent) == ([1, 2, 3, 4], [1, 2, 3, 4], [])
    assert FAILURES[code] in capsys.readouterr().out


@WEB_ROUTES
def test_an_upgrade_check_stores_only_the_missing_episode_of_a_mixed_batch_as_absent(
    route: SimpleNamespace, adapter: type[StandIn], library: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert library.check(route.engine).found == [1, 2, 3, 4]
    adapter.failing = {2: no_manifest, 3: amazon_refusal, 4: signed_out}
    after = library.check(route.engine)
    assert (after.complete, after.errors) == (False, 2)
    assert (after.found, after.kept, after.absent) == ([1, 3, 4], [1, 3, 4], missing(adapter))
    told = capsys.readouterr().out
    assert f"S01E04: Authentication failed: {SIGNED_OUT}" in told and "S01E02" not in told

    adapter.failing = {2: no_manifest}  # signed in again
    healed = library.check(route.engine)
    assert (healed.complete, healed.errors, healed.found) == (True, 0, [1, 3, 4])
    assert healed.absent == missing(adapter)


@WEB_ROUTES
def test_an_upgrade_check_of_several_services_waits_for_the_one_that_failed(
    route: SimpleNamespace, adapter: type[StandIn], library: SimpleNamespace
) -> None:
    other = {"AMZN": "STAN", "STAN": "AMZN"}[adapter.tag]
    listed = [{"service": adapter.tag, "title": "show"}, {"service": other, "title": "show"}]
    library.config["series"][1] = {"ladder": "L", "sources": listed}
    library.config["settings"] = {"service_priority": [other, adapter.tag]}
    assert library.check(route.engine).found == [1, 2, 3, 4]
    adapter.failing = {2: no_manifest, 3: amazon_refusal, 4: signed_out}
    after = library.check(route.engine)
    assert (after.complete, after.errors) == (False, 4)  # both services answer alike
    assert (after.found, after.kept, after.absent) == ([1, 3, 4], [1, 3, 4], missing(adapter))


def worker(raw: dict[str, Any] | EngineError) -> SyncEngine:
    """A worker that gives this answer to every listing."""
    engine = FakeEngine(config=EngineConfig(dl={}, cdm={}))

    def answer(*args: Any, **kwargs: Any) -> TrackList:
        if isinstance(raw, EngineError):
            raise raw
        return TrackList(raw=raw)

    engine.on_call("catalogue.list_tracks", answer)
    return engine.sync()


def part(number: int, height: int = 1080, **title: Any) -> dict[str, Any]:
    video = [{"height": height, "codec": "AVC", "range": "SDR"}]
    return {"title": {"season": 1, "number": number, **title}, "video": video}


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
@pytest.mark.parametrize(
    "odd",
    [
        "S1E02",
        [None],
        [{}],
        [{"episode": "S1E02", "message": "no code"}],
        [{"episode": None, "error_code": "AUTH_FAILED", "message": ""}],
        [{"episode": "two", "error_code": "AUTH_FAILED", "message": ""}],
        7,
    ],
    ids=repr,
)
def test_a_malformed_reason_never_stops_an_upgrade_check(library: SimpleNamespace, odd: Any) -> None:
    good = {"episode": "S1E04", "error_code": "AUTH_FAILED", "message": SIGNED_OUT}
    reasons = [*odd, good] if isinstance(odd, list) else odd
    names = ["S1E02", "S1E04"]
    after = library.check(
        worker({"episodes": [part(1), part(3)], "unavailable_episodes": names, "unavailable_reasons": reasons})
    )
    assert after.found == [1, 3]
    assert after.absent == ([2] if isinstance(odd, list) else [2, 4])  # without a reason: as from an older worker


def test_a_remapped_listing_error_keeps_its_wait_and_its_proxy_refusal() -> None:
    error = EngineError(
        APIErrorCode.SERVICE_ERROR, "slow down", {"remote_code": "RATE_LIMITED"}, retry_after=9, proxy_refused=True
    )
    found = listing_error(error)
    assert (found.code, found.http_status, found.retryable) == (APIErrorCode.RATE_LIMITED, 429, True)
    assert (found.retry_after, found.proxy_refused) == (9, True)


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
def test_an_older_worker_that_gives_no_reason_is_read_as_before(library: SimpleNamespace) -> None:
    names = ["S1E02", "S1E03", "S1E04"]
    some = library.check(worker({"episodes": [part(1)], "unavailable_episodes": names}))
    assert (some.complete, some.found, some.absent) == (True, [1], [2, 3, 4])
    none = library.check(
        worker(
            EngineError(
                APIErrorCode.NO_CONTENT,
                "No available episodes found. Unavailable: S1E01, S1E02, S1E03, S1E04",
                details={"unavailable_episodes": ["S1E01", *names]},
            )
        )
    )
    assert (none.complete, none.found, none.absent) == (True, [], [1, 2, 3, 4])


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
def test_an_episode_with_a_part_that_failed_is_not_judged_by_its_other_part(library: SimpleNamespace) -> None:
    rest = [part(n) for n in (2, 3, 4)]
    assert library.check(worker({"episodes": [part(1), *rest]})).found == [1, 2, 3, 4]
    failed_part = {"episode": "S1E01.2", "error_code": "AUTH_FAILED", "message": "Authentication failed"}
    after = library.check(
        worker(
            {
                "episodes": [part(1, height=720, part=1), *rest],
                "unavailable_episodes": ["S1E01.2"],
                "unavailable_reasons": [failed_part],
            }
        )
    )
    assert (after.complete, after.found, after.kept, after.absent) == (False, [1, 2, 3, 4], [1, 2, 3, 4], [])


@pytest.fixture(params=["local", "relay"])
def work(
    request: pytest.FixtureRequest, adapter: type[StandIn], monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> Callable[[dict[str, Any]], WorkerResult]:
    """Fail a job in the worker's own code against the stand-in, here or through a ``remote_services`` relay."""
    remote: dict[str, Any] = {}
    if request.param == "relay":
        remote = {"remote": "far"}
        far = {"url": request.getfixturevalue("server"), "api_key": KEY}
        monkeypatch.setattr(config, "remote_services", {"far": far})
        monkeypatch.setattr(remote_service, "remote_service_list", lambda name: [{"tag": adapter.tag}])
    monkeypatch.setattr(ip_info, "get_ip_info", lambda *args, **kwargs: None)
    monkeypatch.setattr(download_worker, "relay_prompts", lambda *args, **kwargs: None)
    monkeypatch.setattr(config.directories, "temp", tmp_path / "temp")
    monkeypatch.setattr(config, "output_template", {"series": "{title}", "movies": "{title}"})

    def run(params: dict[str, Any]) -> WorkerResult:
        params = {k: v for k, v in params.items() if k not in ("service", "title_id", "output_dir")} | remote
        payload, result = tmp_path / "payload.json", tmp_path / "result.json"
        payload.write_text(json.dumps(vars(JobPayload("job", adapter.tag, "show", params))))
        assert download_worker.main(["worker", str(payload), str(result)]) == 1
        return WorkerResult(**json.loads(result.read_text()))

    return run


@pytest.fixture
def downloads(
    work: Callable[[dict[str, Any]], WorkerResult],
    adapter: type[StandIn],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> Callable[[dict[str, Any]], list[list[str]]]:
    """Download one episode with a ladder that tries its unlisted first step, and give the codecs of each job.

    The first job is the worker's own.
    """
    module = load(tmp_path, monkeypatch)
    monkeypatch.setattr(module, "no_cdm", lambda *args, **kwargs: "")

    def run(step: dict[str, Any]) -> list[list[str]]:
        listed = {"video": [{"height": 1080, "codec": "AVC", "range": "SDR"}]}
        engine = FakeEngine(services=[{"tag": adapter.tag, "cli_params": []}], config=EngineConfig(dl={}, cdm={}))
        engine.on_call("catalogue.list_tracks", lambda *args, **kwargs: TrackList(raw={"episodes": [listed]}))
        module.set_engine(engine.sync())
        settings = module.read_file()
        steps = [step, {"codec": "AVC", "range": "SDR", "min": 1080, "max": 1080}]
        settings["quality_ladders"] = [{"name": "unlisted first", "blind": True, "steps": steps}]
        settings["series"][111] = {
            "service": adapter.tag,
            "title": "show",
            "ladder": "unlisted first",
            "options": {"--best-available": True},
        }
        asked: list[list[str]] = []

        def job(payload: dict[str, Any], run: Any = None) -> list[str]:
            asked.append(payload["vcodec"])
            if len(asked) > 1:
                return []
            result = work({**payload, "wanted": ["S01E01"]})
            raise module.JobFailed(str(result.message), error_code=str(result.error_code))

        monkeypatch.setattr(module, "run_job_retrying", job)
        module.sync(settings, {}, [episode(111, 1, 1)], manual=True, kind="manual")
        return asked

    return run


@pytest.mark.parametrize("adapter", ["STAN"], indirect=True)
@pytest.mark.parametrize("codec, range_", [("AV1", "SDR"), ("HEVC", "HDR10")], ids=["codec", "range"])
def test_a_download_whose_unlisted_step_is_refused_takes_the_listed_step(
    downloads: Callable[[dict[str, Any]], list[list[str]]], codec: str, range_: str
) -> None:
    assert downloads({"codec": codec, "range": range_, "min": 1080, "max": 1080}) == [[codec], ["AVC"]]


@pytest.mark.parametrize("adapter", ["AMZN"], indirect=True)
@pytest.mark.parametrize("failure", OTHER_FAILURES, ids=["sign-in", "region", "network"])
def test_a_download_that_fails_for_another_reason_never_takes_the_listed_step(
    downloads: Callable[[dict[str, Any]], list[list[str]]], adapter: type[StandIn], failure: Exception
) -> None:
    adapter.failing = {1: lambda: failure}
    assert downloads({"codec": "HEVC", "range": "SDR", "min": 1080, "max": 1080}) == [["HEVC"]]
