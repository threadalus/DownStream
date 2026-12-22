import asyncio
from unittest.mock import Mock

import pytest

from downstream.web import episode_cache, sonarr
from downstream.web.state_db import StateDB


@pytest.fixture
def db(tmp_path):
    db = StateDB(tmp_path / "state.db")
    yield db
    db.close()


async def test_cache_restarts_and_separates_sonarr_connections(db):
    client = Mock()
    client.episodes.side_effect = [[{"id": 1}], []]
    first = sonarr.SonarrTarget("https://one", "a")
    second = sonarr.SonarrTarget("https://two", "a")
    cache = episode_cache.Episodes(db, client.episodes)
    assert await asyncio.gather(cache.read(first, "3"), cache.read(first, "3")) == [[{"id": 1}]] * 2
    db.close()
    cache = episode_cache.Episodes(db, client.episodes)
    assert await cache.read(first, "3") == [{"id": 1}]
    assert await cache.read(second, "3") == []
    assert await cache.read(second, "3") == []
    assert client.episodes.call_count == 2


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
    client.episodes.return_value = [{"id": 1}]
    await cache.read(target, "1")
    await cache.read(target, "2")
    await cache.refresh()
    assert client.episodes.call_count == 2
    cache.publish(library({"1": 2, "2": 1, "3": 1}))
    client.episodes.side_effect = OSError
    await cache.refresh()
    assert sorted(call.args[1] for call in client.episodes.call_args_list[2:]) == ["1", "3"]
    assert await cache.read(target, "1") == [{"id": 1}]
    client.episodes.side_effect = None
    client.episodes.return_value = [{"id": 1}, {"id": 2}]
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
            {"seasonNumber": n, "hasFile": True, "file": {"height": h}}
            for n, h in [(0, 480), (1, 1080), (1, 720), (2, 1080)]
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
    episode = {"seasonNumber": 1, "hasFile": True, "file": {"height": 720}}
    old = episode_cache.fingerprint([9003, None, None, None, None, None, None, None])
    cache.save(key, [episode], old)
    assert await cache.tvdb_id(target, 3) is None
    revision = episode_cache.version({"tvdbId": 9003})
    cache.publish({key: (target, 3, revision)})
    await cache.refresh()
    assert cache.heights(target, 3, revision) == [720]
    assert await cache.tvdb_id(target, 3) == 9003
    assert await cache.tvdb_id(sonarr.SonarrTarget("https://two", "a"), 3) is None
    fetch.assert_not_called()


def test_poster_quality_uses_current_library_revision(db):
    from downstream.web import web

    cache = episode_cache.Episodes(db, Mock())
    target = sonarr.SonarrTarget("https://one", "a")
    cache.quality[cache.key(target, 1)] = ("rev", [720])
    snapshot = {"series": [{"tvdbId": 10, "id": 1}], "versions": {"1": "rev"}}
    assert web._poster_qualities(snapshot, target, cache)[0]["diskHeights"] == [720]
    snapshot["versions"]["1"] = "new"
    assert web._poster_qualities(snapshot, target, cache)[0]["diskHeights"] == []


async def test_backfill_refresh_limits_new_series_to_one_bounded_batch(db):
    target = sonarr.SonarrTarget("https://one", "a")
    fetch = Mock(return_value=[])
    cache = episode_cache.Episodes(db, fetch)
    cache.publish(
        {cache.key(target, series_id): (target, series_id, f"{series_id}:revision") for series_id in range(25)}
    )

    await cache.refresh()

    assert fetch.call_count == episode_cache.DAILY_BATCH


async def test_cached_rows_require_the_current_catalogue_revision(db):
    target = sonarr.SonarrTarget("https://one", "a")
    cache = episode_cache.Episodes(db, Mock())
    key = cache.key(target, 3)
    cache.save(key, [{"id": 1}], "3:old")

    assert cache.cached(target, 3, "3:old") == [{"id": 1}]
    assert cache.cached(target, 3, "3:new") is None
