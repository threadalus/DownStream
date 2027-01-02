"""Local Sonarr episode lists for browsing only."""

import asyncio
import functools
import json
import logging
import math
import operator
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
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
INDEX_BATCH = 200
HYDRATE_BATCH = 40
NEVER_AIRED = -1e18
ROW_COLUMNS = (
    "gap, aired, pos, id, series_id, season, number, title, air_date, air_date_utc, "
    "has_file, file_id, monitored, runtime, finale"
)
LOG = logging.getLogger(__name__)


class Airing(NamedTuple):
    """The episodes a page shows, by airing timestamp. gaps: only monitored ones without a file. newer_than: lists saved
    before it come back empty, as the calendar has their newer episodes."""

    start: float
    end: float
    gaps: bool = False
    newer_than: float = 0.0


ANY_TIME = Airing(-math.inf, math.inf)


class CalendarRows(NamedTuple):
    saved: float
    covers: bool
    by_series: dict[str, list[dict]]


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


def _cal_sig(ep, aired=None):
    return (
        ep.get("seasonNumber"),
        ep.get("episodeNumber"),
        ep.get("title"),
        ep.get("airDate"),
        aired or _iso_ts(ep.get("airDateUtc")),
        ep.get("hasFile"),
        ep.get("episodeFileId"),
        ep.get("monitored"),
        ep.get("finaleType"),
    )


def _aired_index(rows):
    return {
        ep["id"]: (air_ts, _cal_sig(ep, air_ts)) for ep in rows if (air_ts := _iso_ts(ep.get("airDateUtc"))) is not None
    }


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
    if start is None or end is None or start > end:
        return False
    if type(saved) not in (float, int) or not (0 <= saved < 10**12):
        return False
    if "episodes" not in entry:
        return True
    episodes = entry["episodes"]  # an older version kept them here, not in episode_rows
    return _valid_rows(episodes) and all(type(ep.get("seriesId")) is int for ep in episodes)


def _scalar(value):
    return value if value is None or isinstance(value, (str, int, float)) else str(value)


def _row_of(ep, pos):
    """An episode as the episode_rows table keeps it, in ROW_COLUMNS order."""
    aired = _iso_ts(ep.get("airDateUtc"))
    return (
        int(not ep.get("hasFile") and ep.get("monitored") is not False),
        NEVER_AIRED if aired is None else aired,
        pos,
        ep["id"],
        ep.get("seriesId"),
        ep["seasonNumber"],
        ep["episodeNumber"],
        _scalar(ep.get("title")),
        ep.get("airDate"),
        ep.get("airDateUtc"),
        ep.get("hasFile"),
        ep.get("episodeFileId"),
        ep.get("monitored"),
        _scalar(ep.get("runtime")),
        ep.get("finaleType"),
    )


def _episode_of(row):
    _, _, _, eid, series_id, season, number, title, air_date, air_date_utc, has_file, file_id, monitored, *rest = row
    return {
        "id": eid,
        "seriesId": series_id,
        "seasonNumber": season,
        "episodeNumber": number,
        "title": title,
        "airDate": air_date,
        "airDateUtc": air_date_utc,
        "hasFile": None if has_file is None else bool(has_file),
        "episodeFileId": file_id,
        "monitored": None if monitored is None else bool(monitored),
        "runtime": rest[0],
        "finaleType": rest[1],
    }


def _shown(rows, only):
    """The chosen episodes, in the order of their list."""
    rows = [row for row in rows if row[0] >= only.gaps and only.start <= row[1] <= only.end]
    return [_episode_of(row) for row in sorted(rows, key=operator.itemgetter(2))]


def _insert_rows(conn, store, key, rows):
    conn.executemany(
        f"INSERT OR REPLACE INTO episode_rows(store, key, {ROW_COLUMNS}) VALUES ({', '.join('?' * 17)})",
        [(store, key, *row) for row in rows],
    )


def _index_calendar(conn, key, rows):
    """Write only the rows that changed: most refreshes bring back the same episodes."""
    wanted = set(rows)
    known = set(conn.execute(f"SELECT {ROW_COLUMNS} FROM episode_rows WHERE store = ? AND key = ?", (CALENDAR, key)))
    conn.executemany(
        "DELETE FROM episode_rows WHERE store = ? AND key = ? AND gap = ? AND aired = ? AND pos = ?",
        [(CALENDAR, key, *row[:3]) for row in known - wanted],
    )
    _insert_rows(conn, CALENDAR, key, wanted - known)


def _index_list(conn, key, rows, valid):
    """Call in the transaction that read or saved the list. A trigger has dropped the rows of its last version."""
    if valid:
        _insert_rows(conn, ROWS, key, [_row_of(ep, pos) for pos, ep in enumerate(rows)])
    conn.execute("INSERT OR REPLACE INTO episode_lists(key, valid) VALUES (?, ?)", (key, int(valid)))


def _batches(keys, size=INDEX_BATCH):
    return [keys[start : start + size] for start in range(0, len(keys), size)]


def _bounds(only):
    """The rest of the primary key after store and key, so SQLite seeks to the first episode and stops after the last."""
    return f"AND gap IN ({'1' if only.gaps else '0, 1'}) AND aired BETWEEN ? AND ?", (only.start, only.end)


def _list_states(conn, keys=None):
    """Each list's saved revision, and whether its rows are indexed (1), malformed (0) or not indexed yet (None)."""
    query = (
        "SELECT c.key, c.payload_json, l.valid FROM cache_entries c LEFT JOIN episode_lists l ON l.key = c.key "
        "WHERE c.store = ?"
    )
    if keys is None:
        found = conn.execute(query, (INDEX,)).fetchall()
    else:
        found = []
        for chunk in _batches(keys):
            found += conn.execute(f"{query} AND c.key IN ({', '.join('?' * len(chunk))})", (INDEX, *chunk))
    try:
        entries = json.loads(f"[{','.join(raw for _, raw, _ in found)}]")  # one call: a library has thousands
    except (ValueError, RecursionError):
        entries = []
    if len(entries) != len(found):
        entries = [_decoded(raw) for _, raw, _ in found]
    return {key: (entry, valid) for (key, _, valid), entry in zip(found, entries, strict=True)}


def _decoded(raw):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


@functools.lru_cache(maxsize=32768)
def _list_key(connection, series_id):
    return fingerprint([connection, series_id])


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
        return _list_key(target.connection_key, str(series_id))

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
        return saved[1] if saved and (saved[0] == revision or _digest(saved[0]) == _digest(revision)) else []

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
            _index_list(conn, key, rows, _valid_rows(rows))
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

    def calendar_rows(self, target, series_ids, only):
        """The saved calendar's episodes for these series, or None without a usable calendar."""
        key = self.calendar_key(target)
        wanted = {str(sid) for sid in series_ids}
        where, bounds = _bounds(only)
        try:
            with self.db.read() as conn:
                entry = self.db.get_cache_entry_in(conn, CALENDAR, key)
                if not _valid_calendar(entry):
                    return None
                if "episodes" in entry:
                    rows = [_row_of(ep, pos) for pos, ep in enumerate(entry["episodes"])]
                else:
                    rows = conn.execute(
                        f"SELECT {ROW_COLUMNS} FROM episode_rows WHERE store = ? AND key = ? {where} "
                        "AND series_id IN (SELECT value FROM json_each(?))",
                        (CALENDAR, key, *bounds, json.dumps([int(sid) for sid in wanted if sid.isdecimal()])),
                    ).fetchall()
        except OSError as exc:
            LOG.warning("Could not read cached calendar (%s)", type(exc).__name__)
            return None
        by_series = {}
        for ep in _shown(rows, only):
            if (sid := str(ep["seriesId"])) in wanted:
                by_series.setdefault(sid, []).append(ep)
        covers = _iso_ts(entry["start"]) <= only.start and only.end <= _iso_ts(entry["end"])
        return CalendarRows(entry["saved"], covers, by_series)

    def cached_with_saved(self, target, revisions, only=None):
        """Return local (rows, complete, saved) tuples by series ID, omitting unknown lists. only: just those episodes,
        without their stills and files."""
        if not revisions:
            return {}
        keys = {self.key(target, sid): sid for sid in revisions}
        now = time.time()
        known = {}
        try:
            with self.db.read() as conn:
                states = _list_states(conn, list(keys))
                for key, sid in keys.items():
                    entry, valid = states.get(key, (None, 0))
                    if valid == 0 or not _valid_index(entry):
                        self.quality.pop(key, None)
                    elif _same_show(entry[0], revisions[sid]):
                        known[key] = entry, valid
                indexed = {key: [] for key, (_, valid) in known.items() if valid and only is not None}
                whole = self.db.get_cache_entries_in(conn, ROWS, [key for key in known if key not in indexed])
                fresh = [key for key in indexed if known[key][0][1] >= only.newer_than]
                for chunk in _batches(fresh):
                    where, bounds = _bounds(only)
                    for key, *row in conn.execute(
                        f"SELECT key, {ROW_COLUMNS} FROM episode_rows "
                        f"WHERE store = ? AND key IN ({', '.join('?' * len(chunk))}) {where}",
                        (ROWS, *chunk, *bounds),
                    ):
                        indexed[key].append(row)
        except OSError as exc:
            LOG.warning("Could not read cached episodes (%s)", type(exc).__name__)
            return {}
        result = {}
        for key, (entry, valid) in known.items():
            if key in indexed:
                rows = _shown(indexed[key], only) if indexed[key] else []
            else:
                rows = whole.get(key)
                if not valid and not _valid_rows(rows):
                    self.quality.pop(key, None)
                    continue
                if only is not None:
                    rows = _shown([_row_of(ep, pos) for pos, ep in enumerate(rows)], only)
            previous, saved = entry
            current = _digest(previous) == _digest(revisions[keys[key]])
            result[keys[key]] = rows, current and not self._expired(key, saved, now), saved
        return result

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

    def _read_index(self):
        """Every list's saved revision, and the lists that an older version saved without indexing them."""
        with self.db.read() as conn:
            states = _list_states(conn)
        index = {key: entry for key, (entry, _) in states.items() if _valid_index(entry)}
        return index, {key for key, (_, valid) in states.items() if valid is None}

    def _hydrate(self, keys, unindexed):
        """Each list's poster heights and calendar diff, None for a malformed list. Indexes the lists that are not yet."""
        fresh = unindexed.intersection(keys)
        with self.db.write() if fresh else self.db.read() as conn:
            lists = self.db.get_cache_entries_in(conn, ROWS, keys)
            good = {key for key, rows in lists.items() if _valid_rows(rows)}
            for key in fresh:
                _index_list(conn, key, lists.get(key), key in good)
        return {key: (self.disk_heights(lists[key]), _aired_index(lists[key])) if key in good else None for key in keys}

    async def _hydrate_index(self):
        index, unindexed = await asyncio.to_thread(self._read_index)
        # Rebuild poster summaries and calendar diff index from local rows on startup, outside requests.
        cold = [
            key
            for key in self.library
            if key in index and (key not in self.quality or key not in self._aired or key in unindexed)
        ]
        for keys in _batches(cold, HYDRATE_BATCH):
            for key, summary in (await asyncio.to_thread(self._hydrate, keys, unindexed)).items():
                if summary is None:
                    index.pop(key)
                else:
                    self.quality.setdefault(key, (index[key][0], summary[0]))
                    self._aired[key] = summary[1]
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
        entry = {"start": win_start.isoformat(), "end": win_end.isoformat(), "saved": time.time()}

        def save():
            # By episode ID, so an episode that enters or leaves the window moves no other row.
            rows = {row["id"]: _row_of(row, row["id"]) for row in cal_rows}
            with self.db.write() as conn:
                self.db.upsert_cache_entries_in(conn, CALENDAR, {cal_key: entry})
                _index_calendar(conn, cal_key, rows.values())

        try:
            await asyncio.to_thread(save)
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
        gone = [key for key, (_, saved) in index.items() if key not in self.library and now - saved > 7 * 86400]
        for key in gone:
            self.quality.pop(key, None)
            self._aired.pop(key, None)
            self.calendar_dirty.discard(key)
            self.refresh_requested.discard(key)
        if gone:
            await asyncio.to_thread(self.db.delete_cache_entries, {ROWS: gone, INDEX: gone})
        if self.library:
            active_cal = self.calendar_key(next(iter(self.library.values()))[0])
            cal_entries = await asyncio.to_thread(self.db.get_cache_entries, CALENDAR)
            for key, cal_entry in cal_entries.items():
                if key != active_cal and (not _valid_calendar(cal_entry) or now - cal_entry["saved"] > 7 * 86400):
                    await asyncio.to_thread(self.db.delete_cache_entry, CALENDAR, key)
        for key, (_, sid, revision) in self.library.items():
            previous, saved = index.get(key, (None, 0))
            changed = revision != previous and _digest(revision) != _digest(previous)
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
