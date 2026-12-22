"""Local Sonarr episode lists for browsing only."""

import asyncio
import logging
import time
from collections import deque
from weakref import WeakValueDictionary

from aiohttp import web

from .catalogue import SYNC_SECONDS, fingerprint

ROWS = "episodes.v1"
INDEX = "episode_versions.v1"
MAX_AGE = 86400
GAP_MAX_AGE = 3 * 3600
BATCH_SIZE = 10
LOG = logging.getLogger(__name__)


def version(series):
    stats = series.get("statistics") or {}
    fields = [
        series.get("tvdbId"),
        series.get("nextAiring"),
        series.get("monitored"),
        series.get("seasonType"),
        stats.get("totalEpisodeCount"),
        stats.get("episodeCount"),
        stats.get("episodeFileCount"),
        stats.get("sizeOnDisk"),
    ]
    if "lastInfoSync" in series:
        fields.append(series["lastInfoSync"])
    digest = fingerprint(fields)
    return f"{series['tvdbId']}:{digest}" if series.get("tvdbId") else digest


def _digest(revision):
    # Older local indexes store only the digest, which already covers the TVDB ID.
    return revision.rpartition(":")[2] if revision else None


class Episodes:
    def __init__(self, db, fetch):
        self.db = db
        self.fetch = fetch
        self.locks = WeakValueDictionary()
        self.library = {}
        self.quality = {}
        self.requests = deque()
        self.failed = {}
        self.retry_after = 0
        self.priority = set()
        self.ready = asyncio.Event()

    @staticmethod
    def key(target, series_id):
        return fingerprint([target.connection_key, str(series_id)])

    def publish(self, library, *, priority=()):
        self.priority = set(priority)
        self.failed = {key: tick for key, tick in self.failed.items() if key in library}
        self.library = library
        self.ready.set()

    @staticmethod
    def disk_heights(rows):
        return sorted(
            {
                height
                for row in rows
                if (row.get("seasonNumber") or 0) > 0
                and row.get("hasFile")
                and (height := (row.get("file") or {}).get("height"))
            }
        )

    def heights(self, target, series_id, revision):
        saved = self.quality.get(self.key(target, series_id))
        return saved[1] if saved and _digest(saved[0]) == _digest(revision) else []

    async def tvdb_id(self, target, series_id):
        key = self.key(target, series_id)
        if key in self.library:
            revision = self.library[key][2]
        else:
            saved = await asyncio.to_thread(self.db.get_cache_entry, INDEX, key)
            revision = saved[0] if saved else None
        tvdb = (revision or "").rpartition(":")[0]
        return int(tvdb) if tvdb.isdecimal() else None

    def save(self, key, rows, revision):
        with self.db.write() as conn:
            self.db.upsert_cache_entries_in(conn, ROWS, {key: rows})
            self.db.upsert_cache_entries_in(conn, INDEX, {key: [revision, time.time()]})

    def _expired(self, key, saved, now):
        return now - saved >= (GAP_MAX_AGE if key in self.priority else MAX_AGE)

    def cached(self, target, revisions):
        """Return local (rows, complete) pairs by series ID, omitting unknown lists."""
        if not revisions:
            return {}
        keys = {sid: self.key(target, sid) for sid in revisions}
        try:
            with self.db.read() as conn:
                index = self.db.get_cache_entries_in(conn, INDEX, list(keys.values()))
                rows = self.db.get_cache_entries_in(conn, ROWS, list(keys.values()))
        except OSError as exc:
            LOG.warning("Could not read cached episodes (%s)", type(exc).__name__)
            return {}
        now = time.time()
        result = {}
        for sid, key in keys.items():
            revision = revisions[sid]
            previous, saved = index.get(key, (None, 0))
            current = bool(revision and _digest(previous) == _digest(revision))
            same_show = (
                previous and revision and ":" in previous and previous.partition(":")[0] == revision.partition(":")[0]
            )
            if key in rows and (current or same_show):
                result[sid] = (rows[key], current and not self._expired(key, saved, now))
        return result

    async def read(self, target, series_id, *, refresh=False):
        key = self.key(target, series_id)
        if not refresh:
            saved = await asyncio.to_thread(self.db.get_cache_entry, ROWS, key)
            if saved is not None:
                return saved
        async with self.locks.setdefault(key, asyncio.Lock()):
            if not refresh:
                saved = await asyncio.to_thread(self.db.get_cache_entry, ROWS, key)
                if saved is not None:
                    return saved
            revision = self.library[key][2] if key in self.library else None
            rows = await asyncio.to_thread(self.fetch, target, series_id)
            await asyncio.to_thread(self.save, key, rows, revision)
            self.quality[key] = (revision, self.disk_heights(rows))
            self.failed.pop(key, None)
            return rows

    async def refresh(self):
        index = await asyncio.to_thread(self.db.get_cache_entries, INDEX)
        # Rebuild poster summaries from local rows on startup, outside the Library request.
        cold = [key for key in self.library if key in index and key not in self.quality]
        for start in range(0, len(cold), 20):
            batch = await asyncio.to_thread(self.db.get_cache_entries, ROWS, cold[start : start + 20])
            for key, rows in batch.items():
                self.quality.setdefault(key, (index[key][0], self.disk_heights(rows)))
            for key in set(cold[start : start + 20]) - batch.keys():
                index.pop(key)
        due = []
        now = time.time()
        for key, (_, saved) in index.items():
            if key not in self.library and now - saved > 7 * 86400:
                self.quality.pop(key, None)
                await asyncio.to_thread(self.db.delete_cache_entry, ROWS, key)
                await asyncio.to_thread(self.db.delete_cache_entry, INDEX, key)
        for key, (_, sid, revision) in self.library.items():
            previous, saved = index.get(key, (None, 0))
            changed = _digest(revision) != _digest(previous)
            if key not in index or changed or self._expired(key, saved, now):
                due.append((self.failed.get(key, 0), key not in self.priority, not changed, saved, int(sid), key))

        failures = 0
        for *_, key in sorted(due)[:BATCH_SIZE]:
            if key not in self.library:
                continue
            tick = time.monotonic()
            while self.requests and tick - self.requests[0] >= SYNC_SECONDS:
                self.requests.popleft()
            if len(self.requests) >= BATCH_SIZE or tick < self.retry_after:
                break
            self.requests.append(tick)
            target, series_id, _ = self.library[key]
            try:
                await self.read(target, series_id, refresh=True)
            except Exception as exc:
                LOG.warning("Keeping cached episodes after %s", type(exc).__name__)
                self.failed[key] = time.monotonic()
                failures += 1
                if failures >= 2:
                    self.retry_after = time.monotonic() + SYNC_SECONDS
                    break

    async def sync(self):
        while True:
            await self.ready.wait()
            self.ready.clear()
            try:
                await self.refresh()
            except Exception as exc:
                LOG.warning("Could not refresh episode index (%s)", type(exc).__name__)


CACHE = web.AppKey("episode_cache", Episodes)
