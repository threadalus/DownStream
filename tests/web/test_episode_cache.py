import asyncio
import math
import random
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from downstream.web import episode_cache, sonarr
from downstream.web.state_db import StateDB


EPISODE = {"id": 1, "seasonNumber": 1, "episodeNumber": 1}


@pytest.fixture
def db(tmp_path):
    db = StateDB(tmp_path / "state.db")
    yield db
    db.close()


async def test_cache_restarts_and_separates_sonarr_connections(db):
    client = Mock()
    client.episodes.side_effect = [[EPISODE], []]
    first = sonarr.SonarrTarget("https://one", "a")
    second = sonarr.SonarrTarget("https://two", "a")
    cache = episode_cache.Episodes(db, client.episodes)
    assert await asyncio.gather(cache.read(first, "3"), cache.read(first, "3")) == [[EPISODE]] * 2
    db.close()
    cache = episode_cache.Episodes(db, client.episodes)
    assert await cache.read(first, "3") == [EPISODE]
    assert await cache.read(second, "3") == []
    assert await cache.read(second, "3") == []
    assert client.episodes.call_count == 2


async def test_cached_only_read_of_a_reused_sonarr_id_is_incomplete(db):
    target = sonarr.SonarrTarget("https://one", "a")
    fetch = Mock()
    cache = episode_cache.Episodes(db, fetch)
    key = cache.key(target, 3)
    cache.save(key, [EPISODE], "101:old")
    cache.publish({key: (target, 3, "202:new")})

    assert await cache.read(target, 3, cached_only=True) is None
    fetch.assert_not_called()


@pytest.mark.parametrize("during_read", [False, True], ids=["saved", "saved while waiting"])
async def test_reused_sonarr_id_hides_the_previous_shows_episodes_until_background_refresh(db, during_read):
    target = sonarr.SonarrTarget("https://one", "a")
    replacement = {**EPISODE, "id": 2}
    fetch = Mock(return_value=[replacement])
    cache = episode_cache.Episodes(db, fetch)
    key = cache.key(target, 3)
    cache.publish({key: (target, 3, "202:new")})
    cache.ready.clear()

    if during_read:
        waiting = asyncio.Event()

        class SeriesLock(asyncio.Lock):
            async def acquire(self):
                if self.locked():
                    waiting.set()
                return await super().acquire()

        lock = cache.locks[key] = SeriesLock()
        async with lock:
            read = asyncio.create_task(cache.read(target, 3))
            await asyncio.wait_for(waiting.wait(), 2)
            cache.save(key, [EPISODE], "101:old")
        assert await read == []
    else:
        cache.save(key, [EPISODE], "101:old")
        assert await cache.read(target, 3) == []

    fetch.assert_not_called()
    assert cache.ready.is_set()
    await cache.refresh()
    assert await cache.read(target, 3) == [replacement]
    cache.publish({key: (target, 3, "202:changed")})
    assert await cache.read(target, 3) == [replacement]
    fetch.assert_called_once_with(target, 3)


async def test_only_new_changed_or_due_series_refresh_and_outages_keep_existing_rows(db, monkeypatch):
    client = Mock()
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, client.episodes)

    def library(counts):
        return {
            cache.key(target, sid): (target, sid, episode_cache.version({"statistics": {"totalEpisodeCount": count}}))
            for sid, count in counts.items()
        }

    cache.publish(library({"1": 1, "2": 1}))
    client.episodes.return_value = [EPISODE]
    await cache.read(target, "1")
    await cache.read(target, "2")
    await cache.refresh()
    assert client.episodes.call_count == 2
    cache.publish(library({"1": 2, "2": 1, "3": 1}))
    clock = Mock()
    clock.time.return_value = episode_cache.time.time()
    clock.monotonic.return_value = 100
    monkeypatch.setattr(episode_cache, "time", clock)
    client.episodes.side_effect = OSError
    await cache.refresh()
    assert sorted(call.args[1] for call in client.episodes.call_args_list[2:]) == ["1", "3"]
    assert await cache.read(target, "1") == [EPISODE]
    await cache.refresh()
    assert client.episodes.call_count == 4
    clock.monotonic.return_value += 60
    client.episodes.side_effect = None
    client.episodes.return_value = [EPISODE, {**EPISODE, "id": 2, "episodeNumber": 2}]
    await cache.refresh()
    assert len(await cache.read(target, "1")) == 2
    assert len(await cache.read(target, "3")) == 2
    assert len(await cache.read(target, "2")) == 1
    assert client.episodes.call_count == 6
    monkeypatch.setattr(episode_cache, "MAX_AGE", 0)
    await cache.refresh()
    assert client.episodes.call_count == 9


async def test_poster_quality_uses_local_files_and_survives_restart(db):
    target = sonarr.SonarrTarget("https://one", "a")
    fetch = Mock(
        return_value=[
            {"id": i, "episodeNumber": i, "seasonNumber": n, "hasFile": True, "file": {"height": h}}
            for i, (n, h) in enumerate([(0, 480), (1, 1080), (1, 720), (2, 1080)], 1)
        ]
    )
    cache = episode_cache.Episodes(db, fetch)
    key = cache.key(target, 1)
    cache.publish({key: (target, 1, "v1")})
    await cache.read(target, 1)
    restarted = episode_cache.Episodes(db, fetch)
    restarted.publish(cache.library)
    await restarted.refresh()
    assert restarted.heights(target, 1, "v1") == [720, 1080]
    assert restarted.heights(target, 1, "v2") == []
    assert fetch.call_count == 1


async def test_adding_the_tvdb_id_to_revisions_keeps_existing_episodes_and_quality(db):
    target = sonarr.SonarrTarget("https://one", "a")
    fetch = Mock(side_effect=AssertionError("Refetched unchanged episodes"))
    cache = episode_cache.Episodes(db, fetch)
    key = cache.key(target, 3)
    episode = {**EPISODE, "hasFile": True, "file": {"height": 720}}
    old = episode_cache.fingerprint([9003, None, None, None, None, None, None, None])
    cache.save(key, [episode], old)
    assert await cache.tvdb_id(target, 3) is None
    revision = episode_cache.version({"tvdbId": 9003})
    cache.publish({key: (target, 3, revision)})
    assert await cache.read(target, 3) == [episode]
    await cache.refresh()
    assert cache.heights(target, 3, revision) == [720]
    assert await cache.tvdb_id(target, 3) == 9003
    assert await cache.tvdb_id(sonarr.SonarrTarget("https://two", "a"), 3) is None
    fetch.assert_not_called()


def _cached(cache, target, revisions):
    return {sid: (rows, complete) for sid, (rows, complete, _) in cache.cached_with_saved(target, revisions).items()}


def test_poster_quality_uses_current_library_revision(db):
    from downstream.web import web

    cache = episode_cache.Episodes(db, Mock())
    target = sonarr.SonarrTarget("https://one", "a")
    cache.quality[cache.key(target, 1)] = ("rev", [720])
    snapshot = {"series": [{"tvdbId": 10, "id": 1}], "versions": {"1": "rev"}}
    assert web._poster_qualities(snapshot, target, cache)[0]["diskHeights"] == [720]
    snapshot["versions"]["1"] = "new"
    assert web._poster_qualities(snapshot, target, cache)[0]["diskHeights"] == []


async def test_backfill_refresh_limits_new_series_to_one_bounded_batch(db, monkeypatch):
    clock = Mock()
    clock.time.return_value = 1000
    clock.monotonic.return_value = 0
    monkeypatch.setattr(episode_cache, "time", clock)
    target = sonarr.SonarrTarget("https://one", "a")
    fetch = Mock(return_value=[])
    cache = episode_cache.Episodes(db, fetch)
    cache.publish(
        {cache.key(target, series_id): (target, series_id, f"{series_id}:revision") for series_id in range(25)}
    )

    await cache.refresh()

    assert fetch.call_count == 10
    clock.monotonic.return_value = 59
    cache.publish(cache.library)
    await cache.refresh()
    assert fetch.call_count == 10
    clock.monotonic.return_value = 60
    await cache.refresh()
    assert fetch.call_count == 20


def test_cached_rows_require_the_current_catalogue_revision(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    key = cache.key(target, 3)
    cache.save(key, [EPISODE], "3:old")

    assert _cached(cache, target, {3: "3:old"}) == {3: ([EPISODE], True)}
    assert _cached(cache, target, {3: "3:new"}) == {3: ([EPISODE], False)}
    assert _cached(cache, target, {3: "4:new"}) == {}


async def test_unchanged_gap_series_refreshes_when_monitoring_changes_leave_counts_equal(db, monkeypatch):
    clock = Mock()
    clock.time.return_value = 1000
    clock.monotonic.return_value = 1000
    monkeypatch.setattr(episode_cache, "time", clock)
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock(side_effect=[[], [EPISODE]]))
    key = cache.key(target, 3)
    cache.publish({key: (target, 3, "3:v1")}, priority=[key])
    await cache.refresh()
    assert _cached(cache, target, {3: "3:v1"}) == {3: ([], True)}
    clock.time.return_value += 3 * 3600
    assert _cached(cache, target, {3: "3:v1"}) == {3: ([], False)}
    await cache.refresh()
    assert _cached(cache, target, {3: "3:v1"}) == {3: ([EPISODE], True)}


def test_episode_revision_changes_for_sonarr_inventory_and_metadata_updates():
    base = {
        "tvdbId": 3,
        "lastInfoSync": "2026-12-01T00:00:00Z",
        "nextAiring": "2026-12-02T00:00:00Z",
        "monitored": True,
        "seasonType": "official",
        "statistics": {
            "totalEpisodeCount": 10,
            "episodeCount": 8,
            "episodeFileCount": 7,
            "sizeOnDisk": 100,
        },
    }
    for field, value in (
        ("lastInfoSync", "2026-12-02T00:00:00Z"),
        ("nextAiring", "2026-12-03T00:00:00Z"),
        ("monitored", False),
    ):
        assert episode_cache.version({**base, field: value}) != episode_cache.version(base)
    for field, value in (("totalEpisodeCount", 11), ("episodeCount", 9), ("episodeFileCount", 8), ("sizeOnDisk", 200)):
        changed = {**base, "statistics": {**base["statistics"], field: value}}
        assert episode_cache.version(changed) != episode_cache.version(base)


async def test_backfill_prioritizes_monitored_series_with_saved_gaps(db):
    target = sonarr.SonarrTarget("https://one", "a")
    calls = []

    def fetch(_target, series_id):
        calls.append(int(series_id))
        return []

    cache = episode_cache.Episodes(db, fetch)
    library = {cache.key(target, series_id): (target, series_id, f"{series_id}:revision") for series_id in range(1, 13)}
    cache.publish(library, priority=[cache.key(target, 11), cache.key(target, 3)])

    await cache.refresh()

    assert calls == [3, 11, 1, 2, 4, 5, 6, 7, 8, 9]


async def test_backfill_progress_survives_restart_halfway_through_library(db):
    target = sonarr.SonarrTarget("https://one", "a")
    first_calls = []
    first = episode_cache.Episodes(db, lambda _target, series_id: first_calls.append(int(series_id)) or [])
    library = {first.key(target, series_id): (target, series_id, f"{series_id}:revision") for series_id in range(1, 21)}
    first.publish(library)
    await first.refresh()
    assert len(first_calls) == episode_cache.BATCH_SIZE

    second_calls = []
    second = episode_cache.Episodes(db, lambda _target, series_id: second_calls.append(int(series_id)) or [])
    second.publish(library)
    await second.refresh()

    assert len(second_calls) == episode_cache.BATCH_SIZE
    assert set(first_calls).isdisjoint(second_calls)


async def test_episode_store_schema_v2_ignores_v1_rows_and_tracks_calendar_changes(db):
    from datetime import datetime, timedelta, timezone

    assert episode_cache.ROWS == "episodes.v2"
    assert episode_cache.INDEX == "episode_versions.v2"
    target = sonarr.SonarrTarget("https://one", "a")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    air_initial = (now + timedelta(days=2)).isoformat().replace("+00:00", "Z")
    air_moved = (now + timedelta(days=4)).isoformat().replace("+00:00", "Z")
    ep_v2 = {
        "id": 101,
        "seriesId": 1,
        "seasonNumber": 1,
        "episodeNumber": 6,
        "title": "Episode 6",
        "airDate": (now + timedelta(days=2)).date().isoformat(),
        "airDateUtc": air_initial,
        "hasFile": False,
        "episodeFileId": 0,
        "monitored": True,
        "runtime": 42,
        "finaleType": "season",
    }
    key = episode_cache.Episodes.key(target, 1)
    # Stale v1 entry missing finaleType/airDate/seriesId must not be read by v2.
    db.set_cache_entry("episodes.v1", key, [EPISODE])
    db.set_cache_entry("episode_versions.v1", key, ["9001:v1", 1000.0])

    current_eps = [ep_v2]
    cal_eps = [ep_v2]
    fetch = Mock(side_effect=lambda _target, _sid: [dict(e) for e in current_eps])
    fetch_cal = Mock(side_effect=lambda _target, _start, _end: [dict(e) for e in cal_eps])

    cache = episode_cache.Episodes(db, fetch, fetch_calendar=fetch_cal)
    assert _cached(cache, target, {1: "9001:v1"}) == {}
    cache.publish({key: (target, 1, "9001:v1")})
    await cache.refresh_calendar(force=True)
    await cache.refresh()
    assert fetch.call_count == 1
    assert _cached(cache, target, {1: "9001:v1"})[1][0][0]["finaleType"] == "season"

    # Unchanged series version, but airDateUtc/hasFile changed in Sonarr's calendar window.
    updated = {
        **ep_v2,
        "airDateUtc": air_moved,
        "airDate": (now + timedelta(days=4)).date().isoformat(),
        "hasFile": True,
    }
    current_eps[:] = [updated]
    cal_eps[:] = [updated]
    await cache.refresh_calendar(force=True)
    await cache.refresh()
    assert fetch.call_count == 2
    saved_ep = _cached(cache, target, {1: "9001:v1"})[1][0][0]
    assert saved_ep["airDateUtc"] == air_moved
    assert saved_ep["hasFile"] is True

    # Isolated monitored-only flip (airDateUtc and hasFile unchanged) still marks the series dirty.
    unmonitored = {**updated, "monitored": False}
    current_eps[:] = [unmonitored]
    cal_eps[:] = [unmonitored]
    await cache.refresh_calendar(force=True)
    await cache.refresh()
    assert fetch.call_count == 3
    saved_ep = _cached(cache, target, {1: "9001:v1"})[1][0][0]
    assert saved_ep["monitored"] is False

    # Non-empty pre-outage calendar snapshot is preserved intact when Sonarr fails.
    pre_outage_cal = cache.calendar_rows(target, ["1"], episode_cache.ANY_TIME)
    assert pre_outage_cal is not None
    assert [ep["id"] for ep in pre_outage_cal.by_series["1"]] == [101]
    fetch_cal.side_effect = sonarr.SonarrError("sonarr down")
    fetch.side_effect = sonarr.SonarrError("sonarr down")
    await cache.refresh_calendar(force=True)
    await cache.refresh()
    assert cache.calendar_rows(target, ["1"], episode_cache.ANY_TIME) == pre_outage_cal
    other = sonarr.SonarrTarget("https://two", "a")
    assert cache.calendar_rows(other, ["1"], episode_cache.ANY_TIME) is None

    # Episode pushed outside the calendar window (disappears from calendar) still marks the series dirty.
    fetch_cal.side_effect = lambda _target, _start, _end: [dict(e) for e in cal_eps]
    fetch.side_effect = lambda _target, _sid: [dict(e) for e in current_eps]
    air_far = (now + timedelta(days=90)).isoformat().replace("+00:00", "Z")
    pushed = {**unmonitored, "airDateUtc": air_far, "airDate": (now + timedelta(days=90)).date().isoformat()}
    current_eps[:] = [pushed]
    cal_eps[:] = []
    await cache.refresh_calendar(force=True)
    await cache.refresh()
    assert fetch.call_count == 4
    assert _cached(cache, target, {1: "9001:v1"})[1][0][0]["airDateUtc"] == air_far


async def test_refresh_calendar_respects_cadence_for_success_and_errors(db, monkeypatch):
    clock = Mock()
    clock.time.return_value = 1000.0
    clock.monotonic.return_value = 1000.0
    monkeypatch.setattr(episode_cache, "time", clock)
    target = sonarr.SonarrTarget("https://one", "a")
    fetch_cal = Mock(return_value=[])
    cache = episode_cache.Episodes(db, Mock(return_value=[]), fetch_calendar=fetch_cal)
    key = cache.key(target, 1)
    cache.publish({key: (target, 1, "1:v1")})

    await cache.refresh_calendar()
    assert fetch_cal.call_count == 1
    clock.monotonic.return_value += episode_cache.CALENDAR_CADENCE - 1
    await cache.refresh_calendar()
    assert fetch_cal.call_count == 1

    # Past cadence: retries, and on SonarrError throttles subsequent non-force calls until cadence elapses again.
    clock.monotonic.return_value += 1
    fetch_cal.side_effect = sonarr.SonarrError("sonarr unreachable")
    await cache.refresh_calendar()
    assert fetch_cal.call_count == 2
    clock.monotonic.return_value += episode_cache.CALENDAR_CADENCE - 1
    await cache.refresh_calendar()
    assert fetch_cal.call_count == 2
    clock.monotonic.return_value += 1
    await cache.refresh_calendar()
    assert fetch_cal.call_count == 3


async def test_sync_cycle_hydrates_index_once_and_prunes_stale_orphans(db, monkeypatch):
    target = sonarr.SonarrTarget("https://one", "a")
    orphan_key = episode_cache.Episodes.key(target, 99)
    db.set_cache_entry(episode_cache.ROWS, orphan_key, [EPISODE])
    db.set_cache_entry(episode_cache.INDEX, orphan_key, ["99:v1", 1.0])

    index_reads = 0
    read_states = episode_cache._list_states

    def counting_states(conn, keys=None):
        nonlocal index_reads
        index_reads += keys is None
        return read_states(conn, keys)

    monkeypatch.setattr(episode_cache, "_list_states", counting_states)
    done = asyncio.Event()

    def fetch_ep(_target, _sid):
        done.set()
        return [EPISODE]

    cache = episode_cache.Episodes(db, fetch_ep, fetch_calendar=Mock(return_value=[]))
    key = cache.key(target, 1)
    task = asyncio.create_task(cache.sync())
    try:
        cache.publish({key: (target, 1, "1:v1")})
        await asyncio.wait_for(done.wait(), timeout=2.0)
        # Wait briefly for refresh() to finish saving and returning to ready.wait().
        await asyncio.sleep(0.05)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert index_reads == 1
    assert db.get_cache_entry(episode_cache.INDEX, orphan_key) is None
    assert db.get_cache_entry(episode_cache.ROWS, orphan_key) is None


async def test_queue_refresh_prioritizes_requested_series_clears_on_save_and_respects_backoff(db, monkeypatch):
    clock = Mock()
    clock.time.return_value = 1000.0
    clock.monotonic.return_value = 100.0
    monkeypatch.setattr(episode_cache, "time", clock)
    target = sonarr.SonarrTarget("https://one", "a")
    calls = []

    def fetch(_target, series_id):
        calls.append(int(series_id))
        return [{**EPISODE, "id": int(series_id) * 100, "hasFile": True, "episodeFileId": int(series_id) * 100 + 1}]

    cache = episode_cache.Episodes(db, fetch)
    library = {cache.key(target, sid): (target, sid, f"{sid}:v1") for sid in range(1, 15)}
    cache.publish(library, priority=[cache.key(target, 2)])
    cache.ready.clear()

    cache.queue_refresh(target, [12, 14])
    assert cache.ready.is_set()
    await cache.refresh()
    assert calls[:3] == [12, 14, 2]
    assert cache.refresh_requested == set()

    clock.monotonic.return_value += episode_cache.SYNC_SECONDS
    calls.clear()
    cache.queue_refresh(target, [12])
    await cache.refresh()
    assert calls[0] == 12
    assert cache.refresh_requested == set()

    cache.retry_after = 500.0
    cache.ready.clear()
    cache.queue_refresh(target, [14, 999])
    assert not cache.ready.is_set()
    cache.publish({cache.key(target, 14): (target, 14, "14:v1")})
    assert cache.refresh_requested == {cache.key(target, 14)}


def test_valid_rows_rejects_non_integer_episode_file_id(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    key = cache.key(target, 1)
    now = time.time()
    for bad in ("70", True, 70.5, []):
        db.set_cache_entry(episode_cache.ROWS, key, [{**EPISODE, "episodeFileId": bad}])
        db.set_cache_entry(episode_cache.INDEX, key, ["1:v1", now])
        assert _cached(cache, target, {1: "1:v1"}) == {}
    db.set_cache_entry(episode_cache.ROWS, key, [{**EPISODE, "episodeFileId": 70}])
    assert _cached(cache, target, {1: "1:v1"}) == {1: ([{**EPISODE, "episodeFileId": 70}], True)}


def _listing(rng, series_id):
    now = time.time()
    rows = []
    for n in range(rng.randint(0, 12)):
        at = rng.choice([None, now - rng.uniform(0, 90) * 86400, now + rng.uniform(0, 30) * 86400, -2.0e8 - n])
        row = {
            "id": series_id * 100 + n,
            "seriesId": series_id,
            "seasonNumber": rng.choice([0, 1, 2]),
            "episodeNumber": n,
            "title": rng.choice([None, "Title", "Café"]),
            "airDate": None,
            "airDateUtc": at and datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z"),
            "hasFile": rng.choice([True, False, None]),
            "episodeFileId": rng.choice([0, None, 7]),
            "monitored": rng.choice([True, False, None]),
            "runtime": rng.choice([42, None]),
            "finaleType": rng.choice([None, "season"]),
        }
        rows.append({**row, "still": "https://image", "file": None})
    return rows


@pytest.mark.parametrize("saved_by", ["this version", "an older version"])
def test_a_page_reads_from_the_index_what_the_whole_lists_hold(db, saved_by):
    rng = random.Random(1155)
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    lists = {str(sid): _listing(rng, sid) for sid in range(1, 40)}
    for sid, rows in lists.items():
        key = cache.key(target, sid)
        if saved_by == "this version":
            cache.save(key, rows, f"{sid}:v1")
        else:
            db.set_cache_entry(episode_cache.ROWS, key, rows)
            db.set_cache_entry(episode_cache.INDEX, key, [f"{sid}:v1", time.time()])
    revisions = {sid: f"{sid}:v1" for sid in lists}
    now = time.time()
    week = episode_cache.Airing(now - 7 * 86400, now + 7 * 86400)
    for only in (week, week._replace(gaps=True), episode_cache.ANY_TIME, episode_cache.Airing(-math.inf, now, True)):

        def shown(ep):
            at = episode_cache._iso_ts(ep["airDateUtc"])
            needs_file = ep["monitored"] is not False and not ep["hasFile"]
            return (needs_file or not only.gaps) and only.start <= (-math.inf if at is None else at) <= only.end

        expected = {
            sid: [{k: v for k, v in ep.items() if k not in ("still", "file")} for ep in rows if shown(ep)]
            for sid, rows in lists.items()
        }
        found = cache.cached_with_saved(target, revisions, only)
        assert {sid: rows for sid, (rows, _, _) in found.items()} == expected
        assert all(complete for _, complete, _ in found.values())


def test_an_indexed_list_changed_by_an_older_version_is_read_anew(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    key = cache.key(target, 1)
    aired = {**EPISODE, "airDateUtc": "2026-10-01T00:00:00Z"}
    cache.save(key, [aired], "1:v1")
    titles = lambda: [
        (ep["id"], ep["title"])
        for rows, _, _ in cache.cached_with_saved(target, {"1": "1:v1"}, episode_cache.ANY_TIME).values()
        for ep in rows
    ]
    assert titles() == [(1, None)]
    db.set_cache_entry(episode_cache.ROWS, key, [{**aired, "title": "Renamed"}])
    assert titles() == [(1, "Renamed")]
    db.set_cache_entry(episode_cache.ROWS, key, [{**aired, "seasonNumber": "one"}])
    assert cache.cached_with_saved(target, {"1": "1:v1"}, episode_cache.ANY_TIME) == {}
    db.delete_cache_entry(episode_cache.ROWS, key)
    assert cache.cached_with_saved(target, {"1": "1:v1"}, episode_cache.ANY_TIME) == {}
    with db.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM episode_rows").fetchone()[0] == 0


def test_one_unreadable_revision_hides_only_its_own_list(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    for sid in (1, 2):
        cache.save(cache.key(target, sid), [{**EPISODE, "id": sid}], f"{sid}:v1")
    with db.write() as conn:
        conn.execute(
            "UPDATE cache_entries SET payload_json = 'not json' WHERE store = ? AND key = ?",
            (episode_cache.INDEX, cache.key(target, 1)),
        )
    found = cache.cached_with_saved(target, {"1": "1:v1", "2": "2:v1"}, episode_cache.ANY_TIME)
    assert {sid: [ep["id"] for ep in rows] for sid, (rows, _, _) in found.items()} == {"2": [2]}


async def test_lists_saved_by_an_older_version_are_indexed_once_outside_requests(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    good, bad, other = (cache.key(target, sid) for sid in (1, 2, 3))
    db.set_cache_entries(episode_cache.ROWS, {good: [EPISODE], bad: [{}], other: [EPISODE]})
    db.set_cache_entries(episode_cache.INDEX, {key: [None, time.time()] for key in (good, bad, other)})
    cache.publish({good: (target, 1, None), bad: (target, 2, None)})
    await cache._hydrate_index()
    with db.read() as conn:
        assert dict(conn.execute("SELECT key, valid FROM episode_lists")) == {good: 1, bad: 0}
    writes = []
    write = db.write
    db.write = lambda **kwargs: writes.append(1) or write(**kwargs)
    await cache._hydrate_index()
    assert writes == []


async def test_an_unchanged_calendar_rewrites_no_episode(db):
    target = sonarr.SonarrTarget("https://one", "a")
    air = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    upcoming = [{**EPISODE, "id": n, "seriesId": 1, "episodeNumber": n, "airDateUtc": air} for n in (1, 2, 3)]
    cache = episode_cache.Episodes(db, Mock(), fetch_calendar=lambda *_: upcoming)
    cache.publish({cache.key(target, 1): (target, 1, "1:v1")})
    with db.write() as conn:
        conn.execute("CREATE TABLE touched (id INTEGER)")
        for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
            conn.execute(
                f"CREATE TRIGGER touched_{event} AFTER {event} ON episode_rows "
                f"BEGIN INSERT INTO touched VALUES ({row}.id); END"
            )

    async def touched():
        with db.write() as conn:
            conn.execute("DELETE FROM touched")
        await cache.refresh_calendar(force=True)
        with db.read() as conn:
            return sorted(row[0] for row in conn.execute("SELECT id FROM touched"))

    assert await touched() == [1, 2, 3]
    first = cache.calendar_rows(target, ["1"], episode_cache.ANY_TIME)
    assert await touched() == []
    second = cache.calendar_rows(target, ["1"], episode_cache.ANY_TIME)
    assert (second.by_series, second.saved > first.saved) == (first.by_series, True)
    upcoming[1] = {**upcoming[1], "title": "Named now"}
    assert await touched() == [2, 2]  # its old row out, its new one in


def test_a_calendar_saved_whole_by_an_older_version_is_still_read(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    episodes = [
        {**EPISODE, "id": n, "seriesId": n, "airDateUtc": f"2026-10-0{n}T00:00:00Z", "hasFile": False}
        for n in (1, 2, 3)
    ]
    entry = {"start": "2026-09-01T00:00:00Z", "end": "2026-11-01T00:00:00Z", "saved": 5.0, "episodes": episodes}
    db.set_cache_entry(episode_cache.CALENDAR, cache.calendar_key(target), entry)
    at = lambda value: datetime.fromisoformat(value).timestamp()
    october = episode_cache.Airing(at("2026-10-01T12:00:00+00:00"), at("2026-10-31T00:00:00+00:00"))
    found = cache.calendar_rows(target, ["1", "2"], october)
    assert (found.saved, found.covers) == (5.0, True)
    assert {sid: [ep["id"] for ep in rows] for sid, rows in found.by_series.items()} == {"2": [2]}
    later = october._replace(end=at("2026-12-01T00:00:00+00:00"))
    assert not cache.calendar_rows(target, ["1"], later).covers
    bad = {**entry, "episodes": [{**episodes[0], "airDateUtc": "soon"}]}
    db.set_cache_entry(episode_cache.CALENDAR, cache.calendar_key(target), bad)
    assert cache.calendar_rows(target, ["1"], october) is None


def test_a_page_seeks_to_its_episodes_without_scanning_the_table(db):
    db.ensure_ready()
    where, bounds = episode_cache._bounds(episode_cache.Airing(0, 1))
    with db.read() as conn:
        plan = conn.execute(
            f"EXPLAIN QUERY PLAN SELECT id FROM episode_rows WHERE store = ? AND key IN (?, ?) {where}",
            (episode_cache.ROWS, "a", "b", *bounds),
        ).fetchall()
    (step,) = (row[3] for row in plan)
    assert step.startswith("SEARCH episode_rows USING PRIMARY KEY") and "aired>? AND aired<?" in step
