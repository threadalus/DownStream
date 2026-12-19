"""The movie list's reply is kept while everything it is made from is the same, and never longer (#542)."""

import asyncio
import contextlib
import copy
import json
import threading
import time
import zlib
from dataclasses import replace
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from downstream.web import catalogue, jobs
from downstream.web.state_db import StateDBError
from tests.web.test_web_perf import _reload_web

URL, KEY, PASSWORD = "http://radarr:7878", "radarr-key-for-the-unit-tests-0542", "a password for the tests"
PAGE = {"X-DownStream": "1"}
LADDERS = [
    {"name": name, "steps": [{"codec": "", "range": "", "min": height, "max": height}]}
    for name, height in (("Full HD", 1080), ("Ultra HD", 2160))
]


def film(number, **fields):
    return {
        "id": number,
        "tmdbId": number,
        "title": f"Film {number}",
        "year": 2000,
        "monitored": True,
        "hasFile": False,
        **fields,
    }


class Library:
    """A signed-in page over the real app, its Radarr a list of films."""

    def __init__(self, web, downloads, monkeypatch):
        self.web, self.movies, self.coord = web, web.movies, web.COORDINATOR
        self.downloads, self.monkeypatch = downloads, monkeypatch
        self.films = [film(2), film(1), film(3, hasFile=True, movieFile={"id": 30, "size": 5})]
        # Radarr's answer is read afresh each time: equal films, never the same objects
        monkeypatch.setattr(web.radarr, "radarr_movies", lambda *a, **kw: copy.deepcopy(self.films))
        self.built, self.encoded, self.compressed = [], [], []
        where, encode = self.movies.where, json.JSONEncoder.encode

        def count_where(movie, *args, **kwargs):
            self.built.append(movie["tmdbId"])
            return where(movie, *args, **kwargs)

        def count_encode(encoder, value):
            if isinstance(value, dict) and "ended" in value and "radarr" in value:
                self.encoded.append(threading.current_thread())
            return encode(encoder, value)

        def count_compress(name):
            real = getattr(zlib, name)

            def counted(*args, **kwargs):
                self.compressed.append(name)
                return real(*args, **kwargs)

            monkeypatch.setattr(zlib, name, counted)

        monkeypatch.setattr(self.movies, "where", count_where)
        monkeypatch.setattr(json.JSONEncoder, "encode", count_encode)
        count_compress("compress")
        count_compress("compressobj")

    @property
    def work(self):
        return len(self.built), len(self.encoded), len(self.compressed)

    def forget(self):
        for counted in (self.built, self.encoded, self.compressed):
            counted.clear()

    @contextlib.asynccontextmanager
    async def open(self):
        async with TestClient(TestServer(self.web.app)) as page:
            assert (await page.post("/api/login", headers=PAGE, json={"password": PASSWORD})).status == 200
            self.page, self.shelf = page, self.web.app[catalogue.SHELVES]["movies"]
            yield self

    async def raw(self, accept="gzip, deflate"):
        async with self.page.get("/api/movies", headers={**PAGE, "Accept-Encoding": accept}) as reply:
            assert reply.status == 200, await reply.text()
            assert reply.headers["Content-Type"] == "application/json; charset=utf-8"
            return reply.headers.get("Content-Encoding"), await reply.read()

    async def read(self):
        return json.loads((await self.raw())[1])

    async def row(self, number=1):
        return next(m for m in (await self.read())["movies"] if m["tmdbId"] == number)

    def made_now(self):
        """The list made from scratch, as a reply shows it."""
        found = self.movies.listing(URL, KEY, self.coord, library=self.shelf.current["data"]["movies"])
        return json.loads(json.dumps(found))

    def job(self):
        item = jobs.episode_item(1)
        request = jobs.NormalizedJobRequest("NF", "film-1", (item,), {"kind": "manual", "radarr_tmdb": 1})
        added = self.coord.job_store().admit(request)
        assert isinstance(added, jobs.Added)
        return added.job_id

    def job_state(self, state):
        store = self.coord.job_store()
        job = store.load()[0]
        store.save([replace(job, state=state, children=tuple(replace(c, state=state) for c in job.children))])
        return job.id

    def set_config(self, **changes):
        self.web.write_config({**self.web.read_config(), **changes})

    def set_setting(self, **changes):
        self.set_config(settings={**self.web.read_config()["settings"], **changes})

    def drop(self, number=1):
        """A video in a folder of the film's folder, which changes nothing in the downloads folder itself."""
        folder = self.downloads / f"radarr-{number}" / "Film"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "film.mkv").write_bytes(b"film")
        return folder / "film.mkv"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    monkeypatch.setenv("DOWNLOADS", str(downloads))
    web = _reload_web(tmp_path, monkeypatch)
    web.write_config(
        {
            **web.read_config(),
            "settings": {"radarr_url": URL, "radarr_api_key": KEY, "movie_quality_ladder": "Full HD"},
            "quality_ladders": LADDERS,
            "auth": {"password": web.hash_password(PASSWORD), "secret": "s" * 64},
        }
    )
    yield Library(web, downloads, monkeypatch)
    web.movies.importing.clear()


@pytest.fixture
async def library(setup):
    async with setup.open():
        yield setup


async def test_an_unchanged_list_is_sent_again_without_making_encoding_or_compressing_it(library):
    for accept, coding in (("gzip, deflate, br", "deflate"), ("gzip", "gzip"), ("identity", None)):
        first = await library.raw(accept)
        library.forget()
        assert await library.raw(accept) == first
        assert library.work == (0, 0, 0)
        assert first[0] == coding
        assert [m["title"] for m in json.loads(first[1])["movies"]] == ["Film 1", "Film 2", "Film 3"]


async def test_the_list_is_encoded_off_the_event_loop(library):
    await library.read()
    assert library.encoded and threading.current_thread() not in library.encoded


async def test_a_background_sync_that_finds_the_same_films_keeps_the_list(library):
    await library.shelf.read(refresh=True)  # the first one tells the page of itself: `ended` moves (#268)
    first = await library.raw()
    library.forget()
    await library.shelf.read(refresh=True)
    assert await library.raw() == first
    assert library.work[:2] == (0, 0)


class Held:
    """Stops the first reader as it makes the list, until `go_on`; `arrived`: a second one makes it too, or waits."""

    def __init__(self, library):
        self.making, self.arrived, self.go_on = threading.Event(), threading.Event(), threading.Event()
        self.lock, self.maker = getattr(library.coord, "_movies_lock", None), None
        where = library.movies.where

        def held(*args, **kwargs):
            me = threading.current_thread()
            self.maker = self.maker or me
            if self.maker is not me:
                self.arrived.set()
            elif not self.making.is_set():
                self.making.set()
                assert self.go_on.wait(10)
            return where(*args, **kwargs)

        library.monkeypatch.setattr(library.movies, "where", held)
        library.monkeypatch.setattr(library.coord, "_movies_lock", self, raising=False)

    def __enter__(self):
        if self.making.is_set():
            self.arrived.set()
        self.lock.acquire()

    def __exit__(self, *error):
        self.lock.release()


async def test_two_readers_at_once_make_one_list(library):
    held = Held(library)
    first = asyncio.create_task(library.raw())
    try:
        assert await asyncio.to_thread(held.making.wait, 10)
        second = asyncio.create_task(library.raw())
        assert await asyncio.to_thread(held.arrived.wait, 10)
    finally:
        held.go_on.set()
    assert await first == await second
    assert library.built == [2, 1, 3] and len(library.encoded) == 1


async def test_films_added_removed_or_no_longer_monitored_show_at_once(library):
    titles = lambda reply: [(m["title"], m["monitored"]) for m in reply["movies"]]
    assert titles(await library.read()) == [("Film 1", True), ("Film 2", True), ("Film 3", True)]
    library.films.append(film(4, title="film 0"))
    await library.shelf.read(refresh=True)
    assert titles(await library.read()) == [("film 0", True), ("Film 1", True), ("Film 2", True), ("Film 3", True)]
    library.films[:] = [film(1), film(2, monitored=False)]
    await library.shelf.read(refresh=True)
    assert titles(await library.read()) == [("Film 1", True), ("Film 2", False)]
    await library.shelf.set_monitored(library.shelf.source(), 1, False)  # changed from its page, Radarr not asked
    assert titles(await library.read()) == [("Film 1", False), ("Film 2", False)]
    library.films.clear()
    await library.shelf.read(refresh=True)
    empty = await library.read()
    assert empty == await library.read() == {"radarr": True, "movies": [], "ended": library.shelf.published}
    library.films.append(film(5))
    await library.shelf.read(refresh=True)
    assert titles(await library.read()) == [("Film 5", True)]


async def test_an_import_that_ends_moves_the_lists_count(library):
    first = await library.read()
    library.movies.imports_ended += 1
    await library.shelf.read(refresh=True)
    assert (await library.read())["ended"] == library.movies.imports_ended != first["ended"]


async def follow(library, *steps):
    """Read twice, then after each change: film 1 as expected, and the whole list as one made from scratch."""
    for change, expected in steps:
        await library.read()
        change()
        for _ in range(2):
            row = await library.row()
            assert {field: row[field] for field in expected} == expected
        assert (await library.read())["movies"] == library.made_now()


async def test_a_download_that_starts_fails_tells_its_cause_and_ends_shows_each_time(library):
    card = {"id": "20990101-000000-000000-direct-x", "outcome": "failed", "cause": "Licence refused"}

    def tell():
        library.web.sonarr_sync.write_run_card(card["id"], {**card, "batch": library.coord.job_store().load()[0].id})

    await follow(
        library,
        (library.job, {"status": "downloading", "why": ""}),
        (lambda: library.job_state("failed"), {"status": "missing", "why": "The download failed"}),
        (tell, {"status": "missing", "why": "Licence refused"}),
        (lambda: library.job_state("completed"), {"status": "missing", "why": ""}),
    )


async def test_saved_movie_state_shows_at_once(library):
    change = lambda **fields: lambda: library.movies.change_state(library.coord, 1, **fields)
    await follow(
        library,
        (change(failed={"why": "No room", "at": 1}), {"status": "missing", "why": "No room"}),
        (change(failed=None), {"status": "missing", "why": ""}),
    )


async def test_a_film_handed_to_radarr_shows_while_it_is(library):
    await follow(
        library,
        (lambda: library.movies.importing.add(1), {"status": "downloading"}),
        (lambda: library.movies.importing.discard(1), {"status": "missing"}),
    )


async def test_a_scan_that_took_too_long_shows_its_failure_though_nothing_was_written(library):
    now = time.time()
    clock = SimpleNamespace(time=lambda: now)
    library.monkeypatch.setattr(library.movies, "time", clock)
    scan = {"pending": {"url": URL, "at": now}, "failed": {"why": "Radarr did not answer", "at": now}}
    later = now + library.web.sonarr_sync.IMPORT_WAIT + 1
    await follow(
        library,
        (lambda: library.movies.change_state(library.coord, 1, **scan), {"status": "downloading", "why": ""}),
        (lambda: setattr(clock, "time", lambda: later), {"status": "missing", "why": "Radarr did not answer"}),
    )


@pytest.mark.parametrize("listable", [True, False])
async def test_a_file_that_arrives_in_or_leaves_the_downloads_folder_shows_at_once(library, listable):
    (library.downloads / "radarr-1" / "Film").mkdir(parents=True)
    if not listable:  # a mount that opens a folder by its name but refuses to list them

        def refuse(path):
            raise PermissionError(13, "Permission denied", str(path))

        library.monkeypatch.setattr(library.movies.os, "scandir", refuse)
        library.monkeypatch.setattr(
            library.movies.sonarr_sync,
            "videos_in",
            lambda folder: [f for f in [folder / "Film/film.mkv"] if f.exists()],
        )
    elsewhere = library.downloads.parent / "elsewhere"
    (elsewhere / "radarr-1" / "Film").mkdir(parents=True)
    (elsewhere / "radarr-1" / "Film" / "film.mkv").write_bytes(b"film")
    await follow(
        library,
        (library.drop, {"waiting": True, "status": "downloading"}),
        (lambda: library.drop().unlink(), {"waiting": False, "status": "missing"}),
        (lambda: library.set_setting(downloads=str(elsewhere)), {"waiting": True, "status": "downloading"}),
    )


async def test_a_quality_setting_shows_at_once(library):
    config = library.web.read_config()
    ladder = library.movies.movie_ladder({}, config)
    search = {"matches": [], "searched": ["NF"], "ladder_name": "Full HD"}
    stamped = {**search, "ladder_stamp": library.movies.ladder_fingerprint(ladder, config)}
    await follow(
        library,
        (lambda: library.movies.change_state(library.coord, 1, search=stamped), {"search": stamped, "setup": {}}),
        (lambda: library.set_setting(movie_quality_ladder="Ultra HD"), {"search": None, "setup": {}}),
        (lambda: library.set_config(movies={1: {"ladder": "Full HD"}}), {"setup": {"ladder": "Full HD"}}),
    )


async def test_a_damaged_config_keeps_the_last_good_one_until_it_is_mended(library):
    path = library.coord.config_store.config_path()
    library.set_config(movies={1: {"ladder": "Full HD"}})
    good = await library.read()
    text = path.read_text(encoding="utf-8")
    path.write_text("movies: [unclosed", encoding="utf-8")
    assert await library.read() == good
    assert library.coord.config_store.load_error
    path.write_text(text.replace("ladder: Full HD", "ladder: Ultra HD"), encoding="utf-8")
    assert (await library.row())["setup"] == {"ladder": "Ultra HD"}


async def test_a_saved_state_that_could_not_be_read_is_never_kept(library):
    library.movies.change_state(library.coord, 1, failed={"why": "No room", "at": 1})
    assert (await library.row())["why"] == "No room"
    db, kept = library.coord.state_db(), getattr(library.coord, "_movies_response", None)
    with library.monkeypatch.context() as broken:

        def refuse(cached):
            raise StateDBError("disk I/O error")

        broken.setattr(db, "read_movies_cached", refuse)
        for _ in range(2):
            library.forget()
            assert (await library.row())["why"] == ""
            assert library.built == [2, 1, 3]
            assert getattr(library.coord, "_movies_response", None) is kept
    assert (await library.row())["why"] == "No room"


async def test_jobs_that_could_not_be_read_fail_the_reply_and_not_the_next(library):
    await library.read()
    library.job()
    with library.monkeypatch.context() as broken:

        def refuse(store):
            raise jobs.JobStoreError("Cannot load job store")

        broken.setattr(jobs.JobStore, "load", refuse)
        assert (await library.page.get("/api/movies", headers=PAGE)).status == 500
    assert (await library.row())["status"] == "downloading"


async def test_a_change_published_while_the_list_is_made_shows_to_the_reader_after_it(library):
    held = Held(library)
    first = asyncio.create_task(library.read())
    try:
        assert await asyncio.to_thread(held.making.wait, 10)
        library.movies.change_state(library.coord, 2, failed={"why": "No room", "at": 1})
        await library.shelf.set_monitored(library.shelf.source(), 3, False)
        second = asyncio.create_task(library.read())
        assert await asyncio.to_thread(held.arrived.wait, 10)
    finally:
        held.go_on.set()
    assert [m["monitored"] for m in (await first)["movies"]] == [True, True, True]
    changed = [("", True), ("No room", True), ("", False)]
    assert [(m["why"], m["monitored"]) for m in (await second)["movies"]] == changed
    rows = (await library.read())["movies"]
    assert [(m["why"], m["monitored"]) for m in rows] == changed and rows == library.made_now()


async def test_what_is_over_before_the_next_read_leaves_no_trace_in_it(library):
    now = time.time()
    clock = SimpleNamespace(time=lambda: now)
    library.monkeypatch.setattr(library.movies, "time", clock)
    scan = {"pending": {"url": URL, "at": now}, "failed": {"why": "Radarr did not answer", "at": now}}
    library.movies.change_state(library.coord, 3, **scan)
    library.films[2] = film(3)
    held = Held(library)
    first = asyncio.create_task(library.read())
    try:
        assert await asyncio.to_thread(held.making.wait, 10)
        library.movies.importing.add(1)
        clock.time = lambda: now + library.web.sonarr_sync.IMPORT_WAIT + 1
    finally:
        held.go_on.set()
    await first
    library.movies.importing.discard(1)
    clock.time = lambda: now  # set back by a time server
    assert [m["status"] for m in (await library.read())["movies"]] == ["missing", "missing", "downloading"]


async def test_a_restart_makes_the_list_again_with_what_changed_meanwhile(setup, tmp_path, monkeypatch):
    async with setup.open():
        before = await setup.read()
    web = _reload_web(tmp_path, monkeypatch)
    web.movies.change_state(web.COORDINATOR, 1, failed={"why": "No room", "at": 1})
    async with Library(web, setup.downloads, monkeypatch).open() as again:
        after = (await again.read())["movies"]
        assert [m["title"] for m in after] == [m["title"] for m in before["movies"]]
        assert [m["why"] for m in after] == ["No room", "", ""]


async def test_a_kept_list_goes_to_nobody_signed_out_and_stops_with_radarr(library):
    await library.read()
    async with aiohttp.ClientSession() as stranger:
        refused = await stranger.get(library.page.make_url("/api/movies"), headers=PAGE)
        assert refused.status == 401 and "Film" not in await refused.text()
    library.set_setting(radarr_url="")
    gone = await library.read()
    assert (gone["radarr"], gone["movies"]) == (False, [])


async def test_editing_a_list_given_to_a_caller_leaves_the_reply_alone(library):
    first = await library.raw()
    rows = library.movies.listing(URL, KEY, library.coord, library=library.shelf.current["data"]["movies"])
    rows[0]["title"] = "Edited"
    del rows[1:]
    assert await library.raw() == first
