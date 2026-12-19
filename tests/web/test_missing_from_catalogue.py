"""Home and Catch-Up list missing episodes from the local catalogue, and say when it is not filled yet (#534)."""

import asyncio
import importlib
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests
from aiohttp.test_utils import TestClient, TestServer

from downstream.web import catalogue, episode_cache
from downstream.web.sonarr import FakeSonarr

A, B = "http://sonarr-a.invalid", "http://sonarr-b.invalid"
START = datetime(2026, 10, 7, tzinfo=timezone.utc)


def ago(days: float) -> str:
    return (START - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def ep(number: int, days: float = 5, **fields) -> dict:
    return {
        "seasonNumber": 1,
        "episodeNumber": number,
        "title": f"Episode {number}",
        "airDateUtc": ago(days),
        "monitored": True,
        "hasFile": False,
        "episodeFileId": 0,
        **fields,
    }


class Library(FakeSonarr):
    """A Sonarr whose counts follow its episodes. `asked` is each series whose episodes were read, `seen` the most at
    once, and `hold` keeps a series' answer back until the test lets it go."""

    def __init__(self, now):
        super().__init__(clock=lambda: now().timestamp())
        self.now = now
        self.shows: dict[int, dict] = {}
        self.eps: dict[int, list[dict]] = {}
        self.asked: list[int] = []
        self.addresses: list[tuple[str, str]] = []
        self.broken: dict[int, Exception] = {}
        self.down: Exception | None = None
        self.hold: dict[int, tuple[threading.Event, threading.Event]] = {}
        self.going = self.seen = 0
        self.on_call("series_list", self._series_list)
        self.on_call("episodes", self._answer)

    def show(self, sid: int, *episodes: dict, **fields) -> None:
        self.shows[sid] = {"id": sid, "tvdbId": 1000 + sid, "title": f"Show {sid:03}", "monitored": True, **fields}
        self.eps[sid] = [{"id": sid * 100 + n, "seriesId": sid, **e} for n, e in enumerate(episodes)]

    def _series_list(self, target):
        self.addresses.append(target.connection_key)
        if self.down:
            raise self.down
        rows = []
        for sid, show in self.shows.items():
            files = sum(e["hasFile"] for e in self.eps[sid])
            due = [e for e in self.eps[sid] if e["monitored"] and datetime.fromisoformat(e["airDateUtc"]) <= self.now()]
            count = {"totalEpisodeCount": len(self.eps[sid]), "episodeFileCount": files, "sizeOnDisk": files}
            count["episodeCount"] = files + sum(not e["hasFile"] for e in due)
            rows.append({**show, "statistics": count})
        return rows

    def _answer(self, target, *, series_id, **_):
        sid = int(series_id)
        self.asked.append(sid)
        self.addresses.append(target.connection_key)
        self.going += 1
        self.seen = max(self.seen, self.going)
        try:
            answer = [dict(e) for e in self.eps[sid]]
            if sid in self.hold:
                read, send = self.hold[sid]
                read.set()
                assert send.wait(10)
            if error := self.down or self.broken.get(sid):
                raise error
            return answer
        finally:
            self.going -= 1


class Server:
    """The real catalogue, episode cache and route. Each sync() is one round of the library's own background sync."""

    def __init__(self, web, sonarr, monkeypatch):
        self.web, self.sonarr, self.monkeypatch = web, sonarr, monkeypatch
        self.busy = False
        refresh = episode_cache.Episodes.refresh

        async def followed(cache):
            self.busy = True
            try:
                await refresh(cache)
            finally:
                self.busy = False
                self.ended.set()

        monkeypatch.setattr(episode_cache.Episodes, "refresh", followed)

    @asynccontextmanager
    async def running(self):
        """A process from its start to its stop: leaving and entering again is a restart."""
        self.ended = asyncio.Event()
        app = self.web.web.Application()
        app[self.web.artwork.CACHE] = self.web.artwork.Artwork(self.web.sonarr_sync.DATA)
        app.cleanup_ctx.append(self.web._catalogue_context(self.web.COORDINATOR))
        app.router.add_get("/api/missing", self.web.missing)
        async with TestClient(TestServer(app)) as self.client:
            self.shelf, self.cache = app[catalogue.SHELVES]["tv"], app[episode_cache.CACHE]
            yield self

    def connect(self, url: str = A, key: str = "k1", managed=()) -> None:
        """Save the Sonarr settings, as the settings page does."""
        self.managed = managed or self.managed
        self.web.write_config(
            {
                "settings": {"sonarr_url": url, "sonarr_api_key": key},
                "series": {1000 + sid: {"service": "ATVP", "title": f"show-{sid}"} for sid in self.managed},
            }
        )

    async def start_sync(self) -> None:
        self.later(minutes=1)
        await self.shelf.read(refresh=True)

    async def idle(self) -> None:
        """The episodes' own background task has nothing left to do for the library it has."""
        while self.busy or self.cache.ready.is_set():
            self.ended.clear()
            await asyncio.wait_for(self.ended.wait(), 10)

    async def sync(self) -> list[int]:
        """Read the library and let the episodes' round end: the series it asked for."""
        before = len(self.sonarr.asked)
        await self.start_sync()
        await self.idle()
        return self.sonarr.asked[before:]

    def later(self, **by) -> None:
        self.clock[0] += timedelta(**by)

    async def get(self, **params) -> dict:
        response = await self.client.get("/api/missing", params=params)
        assert response.status == 200, await response.text()
        return await response.json()

    async def listed(self, **params) -> tuple[list[int], bool]:
        found = await self.get(**params)
        return [item["episodeId"] for item in found["items"]], bool(found.get("incomplete"))


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))
    import downstream.web.sync
    import downstream.web.web

    importlib.reload(downstream.web.sync)
    web = importlib.reload(downstream.web.web)
    clock = [START]

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(web, "datetime", Now)
    for module in (catalogue, episode_cache):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: clock[0].timestamp()))
    # the test runs each round itself
    monkeypatch.setattr(catalogue, "STARTUP_DELAY", 3600)
    sonarr = Library(lambda: clock[0])
    web.sonarr_sync.set_sonarr(sonarr)
    server = Server(web, sonarr, monkeypatch)
    server.clock = clock
    return server


def held(sonarr: Library, sid: int) -> tuple[threading.Event, threading.Event]:
    sonarr.hold[sid] = threading.Event(), threading.Event()
    return sonarr.hold[sid]


def downloaded(server, **times) -> None:
    """DownStream's own record of a finished download of series 1, episode 1."""
    run = "20261007-000110-000000-1001-S01E01"
    server.web.COORDINATOR.state_db().upsert_run(
        run,
        {
            "id": run,
            "episodeId": 100,
            "tvdbId": 1001,
            "sxxeyy": "S01E01",
            "started": server.clock[0].isoformat(),
            "outcome": "downloaded",
            **times,
        },
    )


async def happened(event: threading.Event) -> None:
    assert await asyncio.to_thread(event.wait, 10)


async def test_a_filled_catalogue_lists_missing_episodes_without_asking_sonarr(server):
    for sid in range(1, 21):
        server.sonarr.show(sid, ep(1, hasFile=True), ep(2))
    server.connect(managed=range(1, 21))
    async with server.running():
        await server.sync()
        server.sonarr.calls.clear()
        answers = await asyncio.gather(*(server.listed() for _ in range(12)))
        assert answers == [([sid * 100 + 1 for sid in range(1, 21)], False)] * 12
        assert server.sonarr.calls == []

    server.sonarr.down = requests.ConnectionError("offline")
    async with server.running():  # restarted while Sonarr is off, and asked by several pages at once
        answers = await asyncio.gather(*(server.listed() for _ in range(12)))
        assert answers == [([sid * 100 + 1 for sid in range(1, 21)], False)] * 12
        assert server.sonarr.calls == []


async def test_the_filters_and_the_order_match_a_live_read(server):
    sonarr = server.sonarr
    sonarr.show(1, ep(1, 40), ep(2, 3), ep(3, 3, hasFile=True), ep(4, -2), ep(5, 2, monitored=False), title="Zebra")
    sonarr.show(2, ep(1, 3), ep(1, 3, seasonNumber=0), ep(2, 3), ep(3, 8), title="Aardvark")  # S00E01: a special
    sonarr.show(3, ep(1, 3), title="Not managed")
    sonarr.show(4, ep(1, 3), monitored=False)
    sonarr.show(5, ep(1, 3, hasFile=True))
    sonarr.show(6, ep(1, 3), ep(2, 1))  # its first one waits in the downloads folder
    server.connect(managed=[1, 2, 4, 5, 6])
    (server.web.sonarr_sync.DOWNLOADS / "downloader-1006-S01E01").mkdir(parents=True)
    async with server.running():
        await server.sync()
        for days, expected in [("", [100, 203, 200, 202, 101, 601]), ("7", [200, 202, 101, 601]), ("2", [601])]:
            local, live = await server.get(days=days), await server.get(days=days, refresh="1")
            assert [item["episodeId"] for item in local["items"]] == expected
            assert local == live  # every field, in the same order


@pytest.mark.parametrize("read_before", [(), (1,)], ids=["nothing read", "one series read"])
async def test_a_catalogue_still_being_filled_is_said_to_be_incomplete(server, read_before):
    for sid in (1, 2, 3):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=[1, 2, 3])
    first = [1, 2, 3][len(read_before)]
    reading, send = held(server.sonarr, first)
    async with server.running():
        await server.start_sync()
        await happened(reading)
        server.sonarr.calls.clear()
        assert await server.listed() == ([sid * 100 for sid in read_before], True)
        assert await server.listed(days="1") == ([], True)  # nothing in the window is not "nothing missing" either
        assert server.sonarr.calls == []
        send.set()
        await server.idle()
        assert await server.listed() == ([100, 200, 300], False)


async def test_the_fill_is_bounded_starts_with_what_the_list_needs_and_goes_on_after_a_restart(server, monkeypatch):
    monkeypatch.setattr(episode_cache, "BACKFILL_BATCH", 4)
    for sid in range(1, 11):
        server.sonarr.show(sid, ep(1, hasFile=sid not in (5, 8, 9)))
    server.connect(managed=[2, 5, 9])  # 5 and 9 have gaps, 2 has none, 8 has one but is not managed
    async with server.running():
        assert await server.sync() == [5, 9, 2, 8]
        assert await server.listed() == ([500, 900], False)  # every series the list needs is read
        assert await server.sync() == [1, 3, 4, 6]
    async with server.running():
        assert await server.sync() == [7, 10]
        assert await server.sync() == []
    assert server.sonarr.seen == 1  # one request at a time


async def test_a_stop_in_the_middle_of_the_fill_keeps_what_was_read(server):
    for sid in range(1, 5):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 5))
    reading, send = held(server.sonarr, 3)
    async with server.running():
        await server.start_sync()
        await happened(reading)
        send.set()
        server.sonarr.down = requests.ConnectionError("offline")  # the answer under way is lost with the process
    server.sonarr.down, server.sonarr.hold = None, {}
    server.sonarr.asked.clear()
    async with server.running():
        await server.sync()
        assert server.sonarr.asked == [3, 4]
        assert await server.listed() == ([100, 200, 300, 400], False)


async def test_one_unreadable_series_stops_no_other_and_is_tried_again_after_a_pause(server):
    for sid in range(1, 6):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 6))
    server.sonarr.broken[1] = requests.HTTPError("500")
    async with server.running():
        assert await server.sync() == [1, 2, 3, 4, 5]
        assert await server.listed() == ([200, 300, 400, 500], True)  # never shown as all there is
        assert await server.sync() == []
        server.later(seconds=episode_cache.RETRY_SECONDS)
        assert await server.sync() == [1]
        assert await server.sync() == []
        del server.sonarr.broken[1]
        server.later(seconds=episode_cache.RETRY_SECONDS)
        assert await server.sync() == [1]
        assert await server.listed() == ([100, 200, 300, 400, 500], False)


async def test_unreadable_series_do_not_take_every_turn(server, monkeypatch):
    monkeypatch.setattr(episode_cache, "BACKFILL_BATCH", 2)
    monkeypatch.setattr(episode_cache, "RETRY_SECONDS", 0)
    for sid in range(1, 5):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 5))
    server.sonarr.broken = {1: requests.HTTPError("500"), 2: requests.HTTPError("500")}
    async with server.running():
        assert [await server.sync() for _ in range(3)] == [[1, 2], [3, 4], [1, 2]]


async def test_a_sonarr_that_goes_off_during_the_fill_is_not_asked_for_every_series(server):
    for sid in range(1, 31):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 31))
    reading, send = held(server.sonarr, 3)
    async with server.running():
        await server.start_sync()
        await happened(reading)
        server.sonarr.down = requests.ConnectionError("offline")
        send.set()
        await server.idle()
        assert len(server.sonarr.asked) == 2 + episode_cache.GIVE_UP_AFTER
        assert await server.listed() == ([100, 200], True)
        server.sonarr.down = None
        await server.sync()  # back: the rest is read, the ones that failed after their pause
        server.later(seconds=episode_cache.RETRY_SECONDS)
        await server.sync()
        assert await server.listed() == ([sid * 100 for sid in range(1, 31)], False)


async def test_a_sonarr_never_reached_is_an_error_not_an_empty_list(server):
    server.connect(managed=[1])
    server.sonarr.down = requests.ConnectionError("offline")
    async with server.running():
        response = await server.client.get("/api/missing")
        assert response.status == 502 and "Can't reach Sonarr" in await response.text()


async def test_nothing_managed_is_complete_at_once(server):
    server.sonarr.show(1, ep(1))
    server.managed = []
    server.connect()
    held(server.sonarr, 1)[1].set()
    async with server.running():
        assert await server.listed() == ([], False)


async def test_changes_during_the_fill_are_taken_in_before_the_rest_of_it(server):
    for sid in range(1, 8):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 9))
    async with server.running():
        reading, send = held(server.sonarr, 4)
        await server.start_sync()
        await happened(reading)
        server.sonarr.eps[1].append({"id": 150, "seriesId": 1, **ep(2, 4)})  # an episode added to a series already read
        server.sonarr.show(8, ep(1))  # a series added
        server.sonarr.shows[2]["monitored"] = False
        del server.sonarr.shows[3], server.sonarr.shows[5]  # removed: one read already, one not yet
        await server.start_sync()
        assert await server.listed() == ([100], True)  # the new episode is not read yet, and said so
        send.set()
        await server.idle()
        after = server.sonarr.asked[server.sonarr.asked.index(4) + 1 :]
        assert set(after[:3]) == {1, 2, 8}  # what changed comes before the rest of the fill
        assert after[3:] == [6, 7]
        assert await server.listed() == ([100, 400, 600, 700, 800, 150], False)


@pytest.mark.parametrize("change", [{"url": B}, {"key": "k2"}], ids=["address", "key"])
async def test_a_changed_connection_never_shows_the_old_rows(server, change):
    for sid in range(1, 6):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 6))
    async with server.running():
        reading, send = held(server.sonarr, 2)
        await server.start_sync()
        await happened(reading)
        server.connect(**change)  # during the fill
        new = server.web.sonarr_sync.sonarr_target().connection_key
        before = len(server.sonarr.addresses)
        send.set()
        await server.idle()
        assert server.sonarr.addresses[before:] == []  # the old Sonarr is asked nothing more

        server.sonarr.hold = {}
        for sid in range(1, 6):  # the same series IDs are other shows there
            server.sonarr.eps[sid][0].update(id=sid * 100 + 50)
        server.sonarr.hold[1] = reading, send = threading.Event(), threading.Event()
        assert await server.listed() == ([], True)
        await happened(reading)
        send.set()
        await server.idle()
        assert await server.listed() == ([sid * 100 + 50 for sid in range(1, 6)], False)
        assert set(server.sonarr.addresses[before:]) == {new}

        server.connect(A if "url" in change else B, "k3")  # after it
        server.sonarr.down = requests.ConnectionError("offline")
        assert (await server.client.get("/api/missing")).status == 502


async def test_a_connection_changed_while_changed_series_are_read_ends_the_round(server):
    for sid in range(1, 4):
        server.sonarr.show(sid, ep(1))
    server.connect(managed=range(1, 4))
    async with server.running():
        await server.sync()
        for sid in range(1, 4):
            server.sonarr.show(sid, ep(1), ep(2))
        reading, send = held(server.sonarr, 1)
        server.sonarr.hold = dict.fromkeys(range(1, 4), (reading, send))
        await server.start_sync()
        await happened(reading)
        server.connect(B)
        before = len(server.sonarr.addresses)
        send.set()
        await server.idle()
        assert server.sonarr.addresses[before:] == []


async def test_a_connection_changed_during_the_library_fetch_gives_no_old_rows(server, monkeypatch):
    server.sonarr.show(1, ep(1))
    server.connect(managed=[1])
    async with server.running():
        fetch = server.shelf.fetch

        def changed():
            data = fetch()
            server.connect(B)
            return data

        monkeypatch.setattr(server.shelf, "fetch", changed)
        assert await server.listed() == ([], True)


async def test_a_connection_changed_while_the_list_is_read_gives_no_old_rows(server, monkeypatch):
    server.sonarr.show(1, ep(1))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        read = server.web._missing_items

        def changed(*args):
            server.connect(B)
            return read(*args)

        monkeypatch.setattr(server.web, "_missing_items", changed)
        assert await server.listed() == ([], True)


async def test_an_episode_that_airs_after_the_snapshot_is_listed_with_sonarr_off(server):
    server.sonarr.show(1, ep(1, -1))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        assert await server.listed() == ([], False)
        server.sonarr.down = requests.ConnectionError("offline")
        server.later(days=2)
        assert await server.listed() == ([100], False)


async def test_an_episode_downloaded_or_deleted_after_the_snapshot_leaves_the_list(server):
    server.sonarr.show(1, ep(1), ep(2), ep(3))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        assert await server.listed() == ([100, 101, 102], False)
        # DownStream's own download ended: the row is from before it, and the next sync has not run
        server.later(seconds=10)
        downloaded(server, ended=server.clock[0].isoformat())
        server.sonarr.eps[1][0]["hasFile"] = True
        del server.sonarr.eps[1][1]  # taken out of Sonarr
        assert await server.listed() == ([101, 102], False)
        await server.sync()
        assert await server.listed() == ([102], False)
        server.sonarr.eps[1][0]["hasFile"] = False  # its file deleted later: missing again, whatever ran before
        await server.sync()
        assert await server.listed() == ([100, 102], False)


@pytest.mark.parametrize(
    ("times", "listed"),
    [
        ({}, [100]),  # an old record without an end
        ({"ended": None}, [100]),
        ({"ended": ago(9)}, [100]),
        ({"ended": ago(9), "imported": ago(-1)}, []),  # kept in the downloads folder, then imported by hand
    ],
)
async def test_a_download_hides_its_episode_only_when_it_was_imported_after_the_read(server, times, listed):
    server.sonarr.show(1, ep(1))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        downloaded(server, **times)
        assert await server.listed() == (listed, False)


async def test_a_download_deleted_before_the_next_sync_is_missing_again_after_it(server):
    server.sonarr.show(1, ep(1), ep(2))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        server.later(seconds=10)
        downloaded(server, ended=server.clock[0].isoformat())  # and its file deleted in Sonarr before the next sync
        assert await server.listed() == ([101], False)
        assert await server.sync() == []  # the library looks as it did before the download
        assert await server.listed() == ([100, 101], False)

    server.sonarr.down = requests.ConnectionError("offline")
    async with server.running():
        assert await server.listed() == ([100, 101], False)


async def test_a_sync_after_import_does_not_confirm_cached_pre_import_counts(server):
    server.sonarr.show(1, ep(1), ep(2))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        server.later(seconds=35)
        assert await server.listed(refresh=1) == ([100, 101], False)
        server.later(seconds=10)
        downloaded(server, ended=server.clock[0].isoformat())
        server.sonarr.eps[1][0]["hasFile"] = True
        server.later(seconds=15)
        await server.shelf.read(refresh=True)
        await server.idle()
        assert await server.listed() == ([101], False)


async def test_a_disconnected_library_forgets_its_last_sync(server):
    server.sonarr.show(1, ep(1))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        server.connect(B)
        assert await server.shelf.read(cached_only=True) is None
        assert server.shelf.asked == 0


async def test_a_download_stays_off_the_list_until_its_changed_series_is_read_again(server):
    server.sonarr.show(1, ep(1), ep(2))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        server.later(seconds=10)
        downloaded(server, ended=server.clock[0].isoformat())
        server.sonarr.eps[1][0]["hasFile"] = True
        reading, send = held(server.sonarr, 1)
        await server.start_sync()
        await happened(reading)
        assert await server.listed() == ([101], True)
        send.set()
        await server.idle()
        assert await server.listed() == ([101], False)


async def test_a_series_that_changed_is_incomplete_until_it_is_read_again(server):
    server.sonarr.show(1, ep(1))
    server.sonarr.show(2, ep(1))
    server.connect(managed=[1, 2])
    async with server.running():
        await server.sync()
        assert await server.listed() == ([100, 200], False)
        reading, send = held(server.sonarr, 1)
        server.sonarr.eps[1].append({"id": 150, "seriesId": 1, **ep(2, 4)})
        await server.start_sync()
        await happened(reading)
        assert await server.listed() == ([100, 200], True)
        send.set()
        await server.idle()
        assert await server.listed() == ([100, 200, 150], False)


async def test_the_check_before_a_download_asks_sonarr(server):
    """Catch-Up reads the list again before it queues: a manual download is not refused for an episode with a file."""
    server.sonarr.show(1, ep(1), ep(2))
    server.connect(managed=[1])
    async with server.running():
        await server.sync()
        server.sonarr.eps[1][0]["hasFile"] = True  # imported by another download client since
        server.sonarr.asked.clear()
        assert await server.listed() == ([100, 101], False)
        assert server.sonarr.asked == []
        assert await server.listed(refresh="1") == ([101], False)
        assert server.sonarr.asked == [1]
