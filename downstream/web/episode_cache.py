"""Local Sonarr episode lists for browsing only."""

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from weakref import WeakValueDictionary

from aiohttp import web

from .catalogue import SYNC_SECONDS, fingerprint

ROWS = "episodes.v2"
INDEX = "episode_versions.v2"
CALENDAR = "calendar.v1"
MAX_AGE = 86400
GAP_MAX_AGE = 3 * 3600
BATCH_SIZE = 10
CALENDAR_PAST_DAYS = 16
CALENDAR_FUTURE_DAYS = 62
CALENDAR_CADENCE = SYNC_SECONDS / 2
LOG = logging.getLogger(__name__)


def _iso_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _cal_sig(ep):
    return (
        ep.get("seasonNumber"),
        ep.get("episodeNumber"),
        ep.get("title"),
        ep.get("airDate"),
        _iso_ts(ep.get("airDateUtc")),
        ep.get("hasFile"),
        ep.get("episodeFileId"),
        ep.get("monitored"),
        ep.get("finaleType"),
    )


def _aired_index(rows):
    return {ep["id"]: (air_ts, _cal_sig(ep)) for ep in rows if (air_ts := _iso_ts(ep.get("airDateUtc"))) is not None}


def _calendar_row(ep):
    series_id = ep.get("seriesId")
    if series_id is None and isinstance(ep.get("series"), dict):
        series_id = ep["series"].get("id")
    return {
        **{
            k: ep.get(k)
            for k in (
                "id",
                "seasonNumber",
                "episodeNumber",
                "title",
                "airDate",
                "airDateUtc",
                "hasFile",
                "episodeFileId",
                "monitored",
                "runtime",
                "finaleType",
            )
        },
        "seriesId": series_id,
    }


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


def _same_show(previous, revision):
    if not previous or not revision:
        return False
    if ":" in previous and ":" in revision:
        return previous.partition(":")[0] == revision.partition(":")[0]
    return _digest(previous) == _digest(revision)


def _valid_index(entry):
    return (
        isinstance(entry, list)
        and len(entry) == 2
        and (entry[0] is None or isinstance(entry[0], str))
        and type(entry[1]) in (float, int)
        and 0 <= entry[1] < 10**12
    )


def _valid_rows(rows):
    if not isinstance(rows, list):
        return False
    for ep in rows:
        if not isinstance(ep, dict) or any(type(ep.get(k)) is not int for k in ("id", "seasonNumber", "episodeNumber")):
            return False
        if ep.get("seriesId") is not None and type(ep["seriesId"]) is not int:
            return False
        if ep.get("episodeFileId") is not None and type(ep["episodeFileId"]) is not int:
            return False
        if any(ep.get(k) is not None and not isinstance(ep[k], bool) for k in ("hasFile", "monitored")):
            return False
        if any(ep.get(k) is not None and not isinstance(ep[k], str) for k in ("airDate", "finaleType")):
            return False
        file = ep.get("file")
        if file is not None and (
            not isinstance(file, dict) or (file.get("height") is not None and type(file["height"]) is not int)
        ):
            return False
        if ep.get("release") and not ep.get("airDateUtc"):
            return False
        for field in ("airDateUtc", "release"):
            if ep.get(field) is not None:
                try:
                    datetime.fromisoformat(ep[field])
                except (ValueError, TypeError):
                    return False
    return True


def _valid_calendar(entry):
    if not isinstance(entry, dict):
        return False
    start = _iso_ts(entry.get("start"))
    end = _iso_ts(entry.get("end"))
    saved = entry.get("saved")
    episodes = entry.get("episodes")
    if start is None or end is None or start > end:
        return False
    if type(saved) not in (float, int) or not (0 <= saved < 10**12):
        return False
    if not _valid_rows(episodes):
        return False
    return all(type(ep.get("seriesId")) is int for ep in episodes)


class Episodes:
    def __init__(self, db, fetch, fetch_calendar=None, calendar_past_days=CALENDAR_PAST_DAYS):
        self.db = db
        self.fetch = fetch
        self.fetch_calendar = fetch_calendar
        self.calendar_past_days = calendar_past_days
        self.locks = WeakValueDictionary()
        self.library = {}
        self.quality = {}
        self._aired = {}
        self.requests = deque()
        self.failed = {}
        self.retry_after = 0
        self.priority = set()
        self.calendar_dirty = set()
        self.refresh_requested = set()
        self._calendar_target = None
        self._calendar_fetched_at = None
        self.ready = asyncio.Event()

    @staticmethod
    def key(target, series_id):
        return fingerprint([target.connection_key, str(series_id)])

    @staticmethod
    def calendar_key(target):
        return fingerprint([target.connection_key])

    def publish(self, library, *, priority=()):
        self.priority = set(priority)
        self.failed = {key: tick for key, tick in self.failed.items() if key in library}
        self.calendar_dirty &= library.keys()
        self.refresh_requested &= library.keys()
        active_cal = self.calendar_key(next(iter(library.values()))[0]) if library else None
        if active_cal != self._calendar_target:
            self._calendar_target = active_cal
            self._calendar_fetched_at = None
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
            revision = saved[0] if _valid_index(saved) else None
        tvdb = (revision or "").rpartition(":")[0]
        return int(tvdb) if tvdb.isdecimal() else None

    def save(self, key, rows, revision):
        with self.db.write() as conn:
            self.db.upsert_cache_entries_in(conn, ROWS, {key: rows})
            self.db.upsert_cache_entries_in(conn, INDEX, {key: [revision, time.time()]})
        self._aired[key] = _aired_index(rows)
        self.calendar_dirty.discard(key)
        self.refresh_requested.discard(key)

    def queue_refresh(self, target, series_ids):
        keys = {self.key(target, sid) for sid in series_ids}
        if not keys:
            return
        self.refresh_requested |= keys
        if time.monotonic() >= self.retry_after:
            self.ready.set()

    async def invalidate(self, target, series_id):
        """A monitoring change can leave the next catalogue revision unchanged."""
        key = self.key(target, series_id)

        def mark_stale():
            with self.db.write() as conn:
                entry = self.db.get_cache_entry_in(conn, INDEX, key)
                if _valid_index(entry):
                    revision, saved = entry
                    tvdb = (revision or "").rpartition(":")[0]
                    stale = f"{tvdb}:stale" if tvdb else None
                    self.db.upsert_cache_entries_in(conn, INDEX, {key: [stale, saved]})

        async with self.locks.setdefault(key, asyncio.Lock()):
            await asyncio.to_thread(mark_stale)
            self.quality.pop(key, None)
            self._aired.pop(key, None)

    def _expired(self, key, saved, now):
        return now - saved >= (GAP_MAX_AGE if key in self.priority else MAX_AGE)

    def calendar_snapshot(self, target):
        try:
            saved = self.db.get_cache_entry(CALENDAR, self.calendar_key(target))
        except OSError as exc:
            LOG.warning("Could not read cached calendar (%s)", type(exc).__name__)
            return None
        return saved if _valid_calendar(saved) else None

    def cached_with_saved(self, target, revisions):
        """Return local (rows, complete, saved) tuples by series ID, omitting unknown lists."""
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
            if not _valid_index(index.get(key)) or not _valid_rows(rows.get(key)):
                self.quality.pop(key, None)
                continue
            previous, saved = index[key]
            if _same_show(previous, revision):
                current = _digest(previous) == _digest(revision)
                result[sid] = (rows[key], current and not self._expired(key, saved, now), saved)
        return result

    def cached(self, target, revisions):
        """Return local (rows, complete) pairs by series ID, omitting unknown lists."""
        return {sid: (rows, complete) for sid, (rows, complete, _) in self.cached_with_saved(target, revisions).items()}

    async def _saved_rows(self, key, *, cached_only=False):
        def snapshot():
            with self.db.read() as conn:
                return self.db.get_cache_entry_in(conn, ROWS, key), self.db.get_cache_entry_in(conn, INDEX, key)

        rows, index = await asyncio.to_thread(snapshot)
        if not _valid_rows(rows):
            return None
        if key in self.library:
            target, series_id, revision = self.library[key]
            previous = index[0] if _valid_index(index) else None
            if ":" in (revision or "") and not _same_show(previous, revision):
                if cached_only:
                    return None
                self.queue_refresh(target, [series_id])
                return []
        return rows

    async def read(self, target, series_id, *, refresh=False, cached_only=False):
        key = self.key(target, series_id)
        if not refresh:
            saved = await self._saved_rows(key, cached_only=cached_only)
            if saved is not None:
                return saved
            if cached_only:
                self.queue_refresh(target, [series_id])
                return None
        async with self.locks.setdefault(key, asyncio.Lock()):
            if not refresh and (saved := await self._saved_rows(key)) is not None:
                return saved
            revision = self.library[key][2] if key in self.library else None
            rows = await asyncio.to_thread(self.fetch, target, series_id)
            await asyncio.to_thread(self.save, key, rows, revision)
            self.quality[key] = (revision, self.disk_heights(rows))
            self.failed.pop(key, None)
            return rows

    async def _hydrate_index(self):
        index = await asyncio.to_thread(self.db.get_cache_entries, INDEX)
        index = {key: entry for key, entry in index.items() if _valid_index(entry)}
        # Rebuild poster summaries and calendar diff index from local rows on startup, outside requests.
        cold = [key for key in self.library if key in index and (key not in self.quality or key not in self._aired)]
        for start in range(0, len(cold), 20):
            keys = cold[start : start + 20]
            batch = await asyncio.to_thread(self.db.get_cache_entries, ROWS, keys)
            for key in keys:
                rows = batch.get(key)
                if _valid_rows(rows):
                    self.quality.setdefault(key, (index[key][0], self.disk_heights(rows)))
                    self._aired[key] = _aired_index(rows)
                else:
                    index.pop(key)
        return index

    async def refresh_calendar(self, *, force=False, _index=None):
        if self.fetch_calendar is None or not self.library:
            return set()
        target = next(iter(self.library.values()))[0]
        cal_key = self.calendar_key(target)
        tick = time.monotonic()
        if (
            not force
            and self._calendar_target == cal_key
            and self._calendar_fetched_at is not None
            and tick - self._calendar_fetched_at < CALENDAR_CADENCE
        ):
            return set(self.calendar_dirty)
        index = _index if _index is not None else await self._hydrate_index()
        past = self.calendar_past_days() if callable(self.calendar_past_days) else self.calendar_past_days
        now_utc = datetime.now(timezone.utc)
        win_start = now_utc - timedelta(days=max(int(past), CALENDAR_PAST_DAYS))
        win_end = now_utc + timedelta(days=CALENDAR_FUTURE_DAYS)
        try:
            raw = await asyncio.to_thread(self.fetch_calendar, target, win_start, win_end)
        except Exception as exc:
            self._calendar_target = cal_key
            self._calendar_fetched_at = time.monotonic()
            LOG.warning("Keeping cached calendar after %s", type(exc).__name__)
            return set()
        self._calendar_target = cal_key
        self._calendar_fetched_at = time.monotonic()
        cal_rows = [
            row
            for ep in (raw or ())
            if isinstance(ep, dict) and _valid_rows([row := _calendar_row(ep)]) and type(row.get("seriesId")) is int
        ]
        entry = {
            "start": win_start.isoformat(),
            "end": win_end.isoformat(),
            "saved": time.time(),
            "episodes": cal_rows,
        }
        try:
            await asyncio.to_thread(self.db.set_cache_entry, CALENDAR, cal_key, entry)
        except OSError as exc:
            LOG.warning("Could not save cached calendar (%s)", type(exc).__name__)

        by_key = {}
        for row in cal_rows:
            key = self.key(target, row["seriesId"])
            if key in self.library:
                by_key.setdefault(key, {})[row["id"]] = _cal_sig(row)

        win_start_ts = win_start.timestamp() + 60
        win_end_ts = win_end.timestamp() - 60
        dirty = set()
        for key, incoming in by_key.items():
            if key not in index:
                dirty.add(key)
                continue
            known = self._aired.get(key)
            if known is None or any(known.get(eid, (None, None))[1] != sig for eid, sig in incoming.items()):
                dirty.add(key)
        for key in self.library:
            if key in dirty or key not in index:
                continue
            known = self._aired.get(key, {})
            incoming = by_key.get(key, {})
            if any(win_start_ts <= air_ts <= win_end_ts and eid not in incoming for eid, (air_ts, _) in known.items()):
                dirty.add(key)
        self.calendar_dirty |= dirty
        return dirty

    async def refresh(self, *, _index=None):
        index = _index if _index is not None else await self._hydrate_index()
        due = []
        now = time.time()
        for key, (_, saved) in index.items():
            if key not in self.library and now - saved > 7 * 86400:
                self.quality.pop(key, None)
                self._aired.pop(key, None)
                self.calendar_dirty.discard(key)
                self.refresh_requested.discard(key)
                await asyncio.to_thread(self.db.delete_cache_entry, ROWS, key)
                await asyncio.to_thread(self.db.delete_cache_entry, INDEX, key)
        if self.library:
            active_cal = self.calendar_key(next(iter(self.library.values()))[0])
            cal_entries = await asyncio.to_thread(self.db.get_cache_entries, CALENDAR)
            for key, cal_entry in cal_entries.items():
                if key != active_cal and (not _valid_calendar(cal_entry) or now - cal_entry["saved"] > 7 * 86400):
                    await asyncio.to_thread(self.db.delete_cache_entry, CALENDAR, key)
        for key, (_, sid, revision) in self.library.items():
            previous, saved = index.get(key, (None, 0))
            changed = _digest(revision) != _digest(previous)
            dirty = key in self.calendar_dirty
            requested = key in self.refresh_requested
            if key not in index or changed or dirty or requested or self._expired(key, saved, now):
                due.append(
                    (
                        self.failed.get(key, 0),
                        not (dirty or requested),
                        key not in self.priority,
                        not changed,
                        saved,
                        int(sid),
                        key,
                    )
                )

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
                index = await self._hydrate_index()
                await self.refresh_calendar(_index=index)
                await self.refresh(_index=index)
            except Exception as exc:
                LOG.warning("Could not refresh episode index (%s)", type(exc).__name__)


CACHE = web.AppKey("episode_cache", Episodes)
