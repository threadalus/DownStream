"""Connection-scoped snapshots for browsing. Mutations still use the live clients."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable

from aiohttp import web

from .artwork import Artwork
from .state_db import StateDB

LOG = logging.getLogger(__name__)
STARTUP_DELAY = 5
SYNC_SECONDS = 60


def fingerprint(connections) -> str:
    return hashlib.sha256(json.dumps(connections, sort_keys=True).encode()).hexdigest()


class Shelf:
    def __init__(
        self,
        db: StateDB,
        name: str,
        source: Callable[[], str],
        fetch: Callable[[], dict],
        artwork: Artwork,
        marker: Callable[[], int] | None = None,
    ):
        self.db = db
        self.name = name
        self.source = source
        self.fetch = fetch
        self.artwork = artwork
        self.marker = marker
        self.observed = marker() if marker else 0
        self.published = self.observed
        self.loop = asyncio.get_running_loop()
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self._saved: asyncio.Task[dict] | None = None
        self._pending_save = False
        self.current = None
        self.on_refresh: Callable[[dict], None] | None = None

    def _read_saved(self) -> dict:
        try:
            saved = self.db.get_cache_entry("catalogue.v1", self.name)
        except OSError as exc:
            LOG.warning("Could not read %s catalogue (%s)", self.name, type(exc).__name__)
            return {}
        match saved:
            case {"source": str(), "data": {"art": dict()} as data}:
                if self.name != "movies" or isinstance(data.get("movies"), list):
                    return saved
        return {}

    async def _saved_snapshot(self) -> dict:
        # Share the lookup itself so its completion cannot overwrite a later invalidation.
        if self._saved is None:
            self._saved = asyncio.create_task(asyncio.to_thread(self._read_saved))
            self._saved.add_done_callback(self._discard_failed_lookup)
        return await asyncio.shield(self._saved)

    def _discard_failed_lookup(self, lookup: asyncio.Task[dict]) -> None:
        if (lookup.cancelled() or lookup.exception() is not None) and self._saved is lookup:
            self._saved = None

    async def _publish(self, snapshot, *, published: int | None = None):
        async with self.artwork.publication_lock:
            if snapshot is not None:
                self._saved = None
            source_changed = snapshot is not None and snapshot["source"] != self.source()
            if source_changed:
                snapshot = None
            if snapshot is None and self.marker:
                self.published = self.marker()
            elif published is not None:
                self.published = published
            self.current = snapshot
            self.artwork.publish(self.name, snapshot["data"]["art"] if snapshot else {})
            if source_changed:
                raise web.HTTPServiceUnavailable(text="Library connection changed. Reload the page.")

    def _notify_refresh(self, data):
        if self.on_refresh:
            try:
                self.on_refresh(data)
            except Exception as exc:
                # A secondary cache can retry on the next sync without blocking browsing.
                LOG.warning("Could not notify %s catalogue subscriber (%s)", self.name, type(exc).__name__)

    async def read_cached(self, expected_source: str | None = None) -> dict | None:
        """Read the local catalogue even while a sync holds the lock before publication."""
        source = self.source()
        if not source or (expected_source is not None and expected_source != source):
            return None
        data = await self.read(cached_only=True)
        if data is None and self.lock.locked():
            saved = await self._saved_snapshot()
            if saved.get("source") == source:
                data = saved["data"]
        return data if self.source() == source else None

    async def read(self, *, refresh: bool = False, cached_only: bool = False) -> dict | None:
        source = self.source()
        if not source:
            await self._publish(None)
            return None
        if self.current and self.current["source"] != source:
            await self._publish(None)
        if self.current and not refresh:
            return self.current["data"]
        if cached_only and self.lock.locked():
            return None
        async with self.lock:
            if self.source() != source:
                raise web.HTTPServiceUnavailable(text="Library connection changed. Reload the page.")
            if not self.current:
                saved = await self._saved_snapshot()
                if saved.get("source") == source and self.source() == source:
                    await self._publish(saved, published=self.published - 1 if self.marker else 0)
                    self._notify_refresh(saved["data"])
            if self.current and not refresh:
                return self.current["data"]
            if cached_only:
                self._saved = None
                return None
            marker = self.marker() if self.marker else 0
            data = await asyncio.to_thread(self.fetch)
            if self.source() != source:
                raise web.HTTPServiceUnavailable(text="Library connection changed. Reload the page.")
            if data.pop("schedule_failed", False) and self.current:
                overrides = self.current["data"].get("schedule", {})
                data["schedule"] = overrides
                for row in data["series"]:
                    if str(row["tvdbId"]) in overrides:
                        saved = overrides[str(row["tvdbId"])]
                        row.update(saved if isinstance(saved, dict) else {"nextAiring": saved})
            record = {"source": source, "data": data}
            if record != self.current or self._pending_save:
                await asyncio.to_thread(self.db.set_cache_entry, "catalogue.v1", self.name, record)
                self._pending_save = False
            initial = self.current is None
            await self._publish(record, published=marker)
            self._notify_refresh(data)
            if initial and self.marker and self.marker() != marker:
                self.wake.set()
            return data

    async def set_monitored(self, source, identity, monitored=None, *, episode_version=None):
        """An episode edit clears coverage but leaves its series' monitoring flag alone."""
        async with self.lock:
            if source != self.source():
                raise web.HTTPConflict(text="Library connection changed. Reload the page.")
            if not self.current or self.current["source"] != source:
                self.wake.set()
                return
            key = "movies" if self.name == "movies" else "series"
            data = self.current["data"].copy()
            if monitored is not None:
                data[key] = [{**row, "monitored": monitored} if row["id"] == identity else row for row in data[key]]
            sid = str(identity)
            if sid in data.get("versions", {}):
                if episode_version:
                    data["versions"] = {**data["versions"], sid: episode_version}
                data["coverage"] = {**data.get("coverage", {}), sid: None}
                if "priority" in data:
                    data["priority"] = [item for item in data["priority"] if item != sid]
                    if any(row["id"] == identity and row.get("monitored") is not False for row in data[key]):
                        data["priority"].append(sid)
            record = {"source": source, "data": data}
            try:
                await asyncio.to_thread(self.db.set_cache_entry, "catalogue.v1", self.name, record)
                self._pending_save = False
            except OSError as exc:
                LOG.warning("Could not persist %s monitoring change (%s)", self.name, type(exc).__name__)
                self._pending_save = True
                self.wake.set()
            await self._publish(record)
            self._notify_refresh(data)

    async def import_marker(self, source: str | None = None):
        """source: the connection, when the caller has just read it."""
        if not self.marker:
            return 0
        saved = await self._saved_snapshot() if not self.current else {}
        if source is None:
            source = await asyncio.to_thread(self.source)
        if not source:
            return self.marker()
        if self.marker() != self.observed:
            self.wake.set()
        if self.current:
            return self.published if self.current["source"] == source else self.marker()
        # Only a saved library can miss an import that finished as the last process stopped (#268).
        return self.published - 1 if saved.get("source") == source else self.published

    async def sync(self):
        delay = STARTUP_DELAY
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), delay)
            except TimeoutError:
                pass
            self.wake.clear()
            before, self.observed = self.observed, self.marker() if self.marker else 0
            try:
                await self.read(refresh=True)
                if self.name == "tv" and len(self.artwork.sources) == 2:
                    await self.artwork.prune()
            except Exception as exc:
                # A live reader can retry the unpublished import on its next tick.
                self.observed = max(before, self.published)
                LOG.warning(
                    "Could not sync %s catalogue (%s), keeping previous snapshot", self.name, type(exc).__name__
                )
            delay = SYNC_SECONDS


SHELVES = web.AppKey("catalogue", dict)
