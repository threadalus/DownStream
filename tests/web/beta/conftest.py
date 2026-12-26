"""The beta UI's browser tests (#447): the real aiohttp app, offline on a free port, a fresh data folder each test."""

import asyncio
import importlib
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable

import pytest
import requests
import yaml
from aiohttp import web as aioweb
from playwright.sync_api import Browser, Page, Request, expect
from playwright.sync_api import Error as PlaywrightError

import beta_harness as harness
import downstream.web.sync as web_sync
import downstream.web.web as web_mod
from tools.ci.check_local import browser_worker_count
from xdist_guard import guard_mixed_beta_xdist, guard_mixed_beta_xdist_args

# match page.set_default_timeout so loaded CI runners don't flake on slow renders
expect.set_options(timeout=5_000)

# what the environment fills in for a new install: a developer's own shell must not reach the tests
SETTINGS_ENV = (
    "DOWNSTREAM_DL_URL",
    "DOWNSTREAM_DL_API_KEY",
    "DOWNLOADS",
    "DOWNSTREAM_DOWNLOADS",
    "COOKIES_DIR",
    "CACHE_DIR",
    "DOWNSTREAM_CONFIG_DIR",
    "DOWNSTREAM_TEMP_DIR",
    "SONARR_URL",
    "SONARR_API_KEY",
    "SONARR_DOWNLOADS",
)


HERE = Path(__file__).parent
ELSEWHERE = re.compile(r"^https?://(?!127\.0\.0\.1[:/])")  # any address but the app under test
_BETA_PASSWORD_HASH: tuple[str, str] | None = None


def _cached_beta_password_hash(web: ModuleType, password: str) -> str:
    """Compute the scrypt password hash once per worker process for the fixed test password."""
    global _BETA_PASSWORD_HASH
    if _BETA_PASSWORD_HASH is None or _BETA_PASSWORD_HASH[0] != password:
        _BETA_PASSWORD_HASH = (password, web.hash_password(password))
    return _BETA_PASSWORD_HASH[1]


def pytest_configure(config: pytest.Config) -> None:
    """Under xdist the controller never runs collection_modifyitems; catch mixed CLI args before workers spawn."""
    guard_mixed_beta_xdist_args(config, beta_root=HERE)


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    return browser_worker_count()


@pytest.hookimpl(trylast=True)  # after pytest's own reordering by parametrized fixtures (browser_name)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """These go last: Playwright's sync API keeps an event loop running in this thread from its first test to the end
    of the session (its playwright fixture is session-wide), and the rest of the suite calls asyncio.run.

    Under pytest-xdist that order is not enough: a worker can run a beta test then an async unit test and hit
    ``RuntimeError: Runner.run() cannot be called from a running event loop``. Fail fast when both kinds are
    collected with ``-n``; CI already runs ``tests/web/beta/`` in its own pytest process.
    """
    guard_mixed_beta_xdist(config, items, beta_root=HERE)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict) -> dict:
    # Once a service worker claims the page, WebKit bypasses page.route and its fake replies.
    return {**browser_context_args, "service_workers": "block"}


@pytest.fixture(scope="session")
def launch_browser(launch_browser, browser_name: str) -> Callable[..., Browser]:
    def launch(**kwargs) -> Browser:
        try:
            return launch_browser(**kwargs)
        except PlaywrightError as error:
            message = str(error).partition("\n")[0]
            if (
                browser_name != "chromium"
                or not message.startswith("BrowserType.launch: Executable doesn't exist at ")
                or "chromium_headless_shell-" not in message
            ):
                raise

        pytest.fail(
            f"{message}\nRun: PLAYWRIGHT_SKIP_BROWSER_GC=1 uv run --group test playwright install --only-shell chromium",
            pytrace=False,
        )

    return launch


class _TrackedReady(asyncio.Event):
    """Event wrapper for Episodes.ready that tracks when background sync() is parked idle."""

    def __init__(self) -> None:
        super().__init__()
        self.idle = asyncio.Event()
        self.idle.set()
        self.hold = False

    def set(self) -> None:
        if not self.hold:
            self.idle.clear()
            super().set()

    async def wait(self) -> bool:
        if not self.is_set():
            self.idle.set()
        try:
            return await super().wait()
        finally:
            self.idle.clear()


@dataclass
class Server:
    url: str
    data: Path
    web: ModuleType  # downstream.web.web as this test loaded it
    sonarr: harness.FakeSonarr
    downloader: harness.FakeDownloader
    loop: asyncio.AbstractEventLoop

    def config(self) -> dict:
        return yaml.safe_load((self.data / "config.yaml").read_text())

    def log_in(self, page: Page) -> None:
        """Signed in via a valid server session cookie without per-test scrypt cost."""
        auth = self.config().get("auth") or {}
        if not auth.get("secret"):
            raise RuntimeError("Server auth is not configured")
        page.context.add_cookies(
            [
                {
                    "name": self.web.SESSION_COOKIE,
                    "value": self.web.session_value(auth),
                    "url": self.url,
                    "httpOnly": True,
                    "sameSite": "Strict",
                }
            ]
        )

    def warm_catalogue(self) -> None:
        """Populate local TV shelf, episode cache, and calendar cache synchronously after mutating fakes."""

        async def _warm() -> None:
            self.web.clear_sonarr_series_cache()
            shelves = self.web.app.get(self.web.catalogue.SHELVES) or {}
            cache = self.web.app.get(self.web.episode_cache.CACHE)
            ready = cache.ready if cache is not None and isinstance(cache.ready, _TrackedReady) else None
            if ready is not None:
                ready.hold = True
            try:
                if ready is not None:
                    await ready.idle.wait()
                if "tv" in shelves:
                    await shelves["tv"].read(refresh=True)
                if cache is not None:
                    index = await cache._hydrate_index()
                    await cache.refresh_calendar(force=True, _index=index)
                    cache.refresh_requested |= set(cache.library)
                    await cache.refresh(_index=index)
            finally:
                if ready is not None:
                    ready.hold = False

        asyncio.run_coroutine_threadsafe(_warm(), self.loop).result(15)


async def _hold_automatic_sync() -> None:
    """Stand in for the hourly sweep. It never downloads.

    Harbor Lights' S01E04 aired three days ago and is still missing, so the real sweep would take it.
    The fake downloader asks a question as soon as that job starts, and a screen that already has one
    audio question then counts two. Sync Now still works.
    """
    while True:
        await asyncio.sleep(3600)


def serve(app: aioweb.Application, port: int = 0) -> tuple[str, asyncio.AbstractEventLoop, Callable[[], None]]:
    """The app on 127.0.0.1 and that port (0: a free one), in its own thread and event loop (Playwright's sync API owns this one)."""
    loop = asyncio.new_event_loop()
    # the page outlives its server (offline_page, autouse, takes it first): its live stream is cut, not awaited a minute
    runner = aioweb.AppRunner(app, shutdown_timeout=0.01)

    async def up() -> int:
        await runner.setup()
        await aioweb.TCPSite(runner, "127.0.0.1", port).start()
        return runner.addresses[0][1]

    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def down() -> None:
        await runner.cleanup()
        # a stream the page closed (signed out) is not the server's to cut: its handler hears of it only when it next
        # writes, up to 15 s on, so it is ended here, not left pending when the loop closes
        rest = asyncio.all_tasks() - {asyncio.current_task()}
        for task in rest:
            task.cancel()
        if rest:
            await asyncio.wait(rest, timeout=5)

    def stop() -> None:
        asyncio.run_coroutine_threadsafe(down(), loop).result(30)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)
        loop.close()

    try:
        port = asyncio.run_coroutine_threadsafe(up(), loop).result(30)
    except BaseException:
        stop()  # a start that failed leaves no loop or half-started app behind
        raise
    return f"http://127.0.0.1:{port}", loop, stop


@pytest.fixture
def downstream(tmp_path, monkeypatch, request):
    """start(config) runs the server: config None is a new install, else it is written as config.yaml (the password
    is set to harness.PASSWORD). backup puts that config in backups/, as an automatic backup. replaces stops that
    server and starts this one at its address. The hourly sync never starts, so a test that runs on the hour sees no
    download it didn't ask for."""
    servers, stops = [], []

    def start(
        config: dict | None = None,
        *,
        backup: dict | None = None,
        env: dict[str, str] | None = None,
        replaces: Server | None = None,
    ) -> Server:
        port = 0
        if replaces:
            stops.pop(servers.index(replaces))()
            servers.remove(replaces)
            port = int(replaces.url.rsplit(":", 1)[1])
        monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))  # read at import: the reload below takes it
        monkeypatch.setenv("SETUP_TOKEN", harness.SETUP_CODE)
        for name in SETTINGS_ENV:
            monkeypatch.delenv(name, raising=False)
        for name, value in (env or {}).items():
            monkeypatch.setenv(name, value)
        sonarr, downloader = (
            harness.FakeSonarr(tmp_path / "downloads"),
            harness.FakeDownloader(tmp_path),
        )
        monkeypatch.setattr(requests.Session, "request", sonarr.request)
        importlib.reload(web_sync)
        web_sync.set_engine(downloader.engine)
        web = importlib.reload(web_mod)
        # after the reload, which registered the real hourly sweep
        web.COORDINATOR.loops.register("run_automatic_syncs", _hold_automatic_sync)
        orig_episodes_init = web.episode_cache.Episodes.__init__

        def _init_episodes(self_cache, *args, **kwargs):
            orig_episodes_init(self_cache, *args, **kwargs)
            self_cache.ready = _TrackedReady()

        monkeypatch.setattr(web.episode_cache.Episodes, "__init__", _init_episodes)
        for folder in ("downloads", "cookies", "downloader/WVDs", "downloader/PRDs"):
            (tmp_path / folder).mkdir(parents=True, exist_ok=True)
        (tmp_path / "downloader" / "downstream.yaml").write_text("serve:\n  api_secret: x\n")
        if backup is not None:
            web.COORDINATOR.data_path("backups").mkdir(parents=True)
            (web.COORDINATOR.data_path("backups") / f"downstream-{harness.NOW:%Y-%m-%d-%H%M}.yaml").write_text(
                web.backup_text(backup)
            )
        if config is not None:
            auth = {
                "password": _cached_beta_password_hash(web, harness.PASSWORD),
                "secret": "beta" * 16,
                "changed": harness.NOW.isoformat(),
            }
            web.write_config({**config, "auth": auth})
        url, loop, stop = serve(web.app, port)
        stops.append(stop)
        servers.append(Server(url, tmp_path, web, sonarr, downloader, loop))
        return servers[-1]

    def idle(server: Server) -> bool:
        sync = web_sync
        for card_id in list(sync.waiting):  # what a test left queued is taken out, not started
            sync.take_out(card_id)
        sync.stop_waiting_runs(list(sync.EpisodeRun.active))  # a run already off the queue, held by a pause, ends there
        if sync.pause_all_active:  # else the resume below would pause each job again
            sync.resume_all()
        for batch in list(sync.paused_jobs):  # a job left paused would hold its thread for good: the app's own resume
            sync.pause_job(batch, False)  # wakes what waits on the pause
        for job in server.downloader.jobs.values():
            job["status"] = "cancelled"
        return not (
            server.web.running()
            or any(thread.is_alive() for thread in server.web.sync_threads)
            or sync.running_jobs
            or sync.EpisodeRun.active
            or server.web.servicecheck.state()["running"]
        )  # servicecheck is not loaded again each test

    yield start
    if "page" in request.fixturenames:  # a route handler still fetching from the server stopped below fails the test
        page = request.getfixturevalue("page")
        page.unroute_all(behavior="ignoreErrors")
        page.route(ELSEWHERE, lambda route: route.abort())  # still offline until the page closes
    for stop in stops:  # first: the page outlives its server, and what it asked last would start once idle was seen
        stop()
    for server in servers:  # a download left running would write its end into the next test's data folder
        harness.wait_until(lambda: idle(server), 15)


@pytest.fixture(autouse=True)
def offline_page(request) -> list[Request]:
    """Block external requests and return the ones this page aborted."""
    aborted: list[Request] = []

    def block(route):
        # WebKit can emit requestfailed before abort() returns.
        aborted.append(route.request)
        route.abort()

    if "page" in request.fixturenames:
        page = request.getfixturevalue("page")
        page.set_default_timeout(5_000)
        page.route(ELSEWHERE, block)
        # fill() sends no key press. WebKit then runs a waiting redraw between the edit and React's input handler, which
        # puts the old text back. Any listener on the event before the edit lets that redraw finish first, as a key does.
        page.context.add_init_script("addEventListener('beforeinput', () => {}, true)")
    return aborted


@pytest.fixture(params=[390, 1280], ids=["390px", "1280px"])
def screen(request, page: Page) -> Page:
    """The page at a phone's width and a desktop's: each core path runs at both."""
    page.set_viewport_size({"width": request.param, "height": 844 if request.param == 390 else 800})
    return page
