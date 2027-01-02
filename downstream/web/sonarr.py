"""Sonarr v5 client, error classification, and unified library cache.

Every call takes an explicit ``SonarrTarget`` (address and API key),
disables HTTP redirects so an API key never follows a 3xx response to another host, and never
repeats an invalid API key in error messages.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, TypeVar, runtime_checkable

import requests

from downstream.web import _arr_http

T = TypeVar("T")

SONARR_API = "api/v5"  # every call: DownStream needs Sonarr 5
STATUS_TIMEOUT = 10
# A Sonarr busy importing or moving big files answers its reads late: 43 s for the series list during a batch import.
READ_TIMEOUT = 120
WRITE_TIMEOUT = 60
CONNECTION_TIMEOUT = 15
IDS_PER_REQUEST = 200  # every id sits in the URL: a few hundred would make one a web server refuses
SERIES_UI_TTL = 30.0
SERIES_LIBRARY_TTL = 3600.0
SERIES_MISS_RETRY_SECONDS = 60.0

DEFAULT_WEBHOOK_SCHEMA: tuple[dict[str, Any], ...] = (
    {
        "name": "Webhook",
        "implementation": "Webhook",
        "implementationName": "Webhook",
        "configContract": "WebhookSettings",
        "fields": [
            {"name": "url", "value": ""},
            {"name": "method", "value": 1},
            {"name": "headers", "value": []},
        ],
    },
)


class SonarrError(ValueError):
    """Base error raised by the Sonarr client for protocol or API-key header failures."""


class SonarrProtocolError(SonarrError):
    """Sonarr answered, but not with the Sonarr 5 API payload expected."""


class SonarrKeyError(SonarrError):
    """The API key holds characters no request header can carry. Its message never repeats the key."""


SONARR_ERRORS = (requests.RequestException, SonarrError)


@dataclass(frozen=True)
class SonarrTarget:
    """A snapshot of the Sonarr connection."""

    url: str
    api_key: str = field(repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "url", str(self.url or "").strip().rstrip("/"))
        object.__setattr__(self, "api_key", str(self.api_key or ""))

    @property
    def headers(self) -> dict[str, str]:
        return {"X-Api-Key": self.api_key}

    @property
    def connection_key(self) -> tuple[str, str]:
        return (self.url, self.api_key)

    @classmethod
    def from_settings(cls, settings: Mapping[str, Any]) -> SonarrTarget:
        return cls(
            url=str(settings.get("sonarr_url") or ""),
            api_key=str(settings.get("sonarr_api_key") or ""),
        )


def sonarr_answered(error: Exception) -> bool:
    """Whether Sonarr, or whatever is at its address, answered: an error status, an unreadable or non-JSON HTTP reply,
    or sonarr_status's missing /api/v5. Not a connection failure, timeout, bad URL, or invalid header before sending."""
    return _arr_http.arr_answered(error, SonarrProtocolError)


def sonarr_failure(error: Exception) -> str:
    """Distinguish a rejected key or failed request from an unreachable Sonarr."""
    return _arr_http.arr_failure(
        error,
        service="Sonarr",
        key_error=SonarrKeyError,
        protocol_error=SonarrProtocolError,
    )


def _request_raw(
    method: str,
    target: SonarrTarget,
    path: str,
    *,
    timeout: float = READ_TIMEOUT,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
    on_response: Callable[[str, str, Mapping[str, Any] | None, requests.Response], None] | None = None,
) -> requests.Response:
    try:
        response = _arr_http.request(
            method,
            f"{target.url}/{SONARR_API}/{path}",
            headers=target.headers,
            params=params,
            json=json_body,
            timeout=timeout,
            allow_redirects=False,  # a redirect to another host would carry the key there
        )
    except (requests.exceptions.InvalidHeader, UnicodeEncodeError):
        # Their messages quote the header's value, which is the key itself
        raise SonarrKeyError(
            "The Sonarr API key holds characters a request can't carry. "
            "Copy it again from Sonarr's Settings › General, then try again."
        ) from None
    if on_response is not None:
        on_response(method, path, params, response)
    if 300 <= response.status_code < 400:
        raise SonarrProtocolError(
            f"Sonarr's address redirects (HTTP {response.status_code}): enter the address it ends at in Settings › Sonarr"
        )
    return response


def _call(
    method: str,
    target: SonarrTarget,
    path: str,
    *,
    timeout: float = READ_TIMEOUT,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
    expect_json: bool = True,
    on_response: Callable[[str, str, Mapping[str, Any] | None, requests.Response], None] | None = None,
) -> Any:
    response = _request_raw(
        method,
        target,
        path,
        timeout=timeout,
        params=params,
        json_body=json_body,
        on_response=on_response,
    )
    response.raise_for_status()
    if not expect_json:
        return None
    if not response.content and method.upper() in ("POST", "PUT", "DELETE"):
        return {}
    return response.json()


def sonarr_status(url: str, key: str) -> str:
    """Sonarr's version, from /api/v5/system/status."""
    target = SonarrTarget(url=url, api_key=key)
    response = _request_raw("GET", target, "system/status", timeout=STATUS_TIMEOUT)
    if response.status_code == 404:
        raise SonarrProtocolError("Sonarr has no /api/v5 at this address: check its URL base, or update it to Sonarr 5")
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise SonarrProtocolError("Sonarr returned an unexpected JSON reply")
    return str(body.get("version", "?"))


@dataclass
class _SeriesCacheEntry:
    connection: tuple[str, str]
    fetched_at: float
    raw: list[dict[str, Any]]
    by_tvdb: dict[int, dict[str, Any]]
    ui_expired: bool = False


class SonarrSeriesCache:
    """Single generation-stamped Sonarr series cache shared by UI and sync callers.

    Protected by one ``RLock`` with a monotonic generation counter so an in-flight fetch started
    before an invalidation or connection change can never repopulate the cache with stale data.
    """

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._lock = threading.RLock()
        self._generation = 0
        self._entry: _SeriesCacheEntry | None = None
        self._clock = clock or time.monotonic

    def _now(self) -> float:
        return self._clock()

    def invalidate(self) -> None:
        with self._lock:
            self._generation += 1
            self._entry = None

    def expire_ui(self) -> None:
        """Force a UI refresh while preserving connection-matched order lookups."""
        with self._lock:
            self._generation += 1
            if self._entry is not None:
                self._entry.ui_expired = True

    def reconfigure(self, apply_fn: Callable[[], T], *, connection_changed: bool) -> T:
        """Apply settings and invalidate in-flight fetches under the same lock."""
        with self._lock:
            result = apply_fn()
            if connection_changed:
                self.invalidate()
            else:
                self.expire_ui()
            return result

    def update_series(
        self,
        target: SonarrTarget,
        series_data: Mapping[str, Any],
        *,
        expire_ui: bool = True,
    ) -> None:
        """Update a single series entry in place if present in cache for ``target``."""
        updated = dict(series_data)
        tvdb_id = updated.get("tvdbId")
        series_id = updated.get("id")
        with self._lock:
            if expire_ui:
                self._generation += 1
            entry = self._entry
            if entry is None or entry.connection != target.connection_key:
                return
            if expire_ui:
                entry.ui_expired = True
            if tvdb_id is not None and tvdb_id in entry.by_tvdb:
                entry.by_tvdb[tvdb_id] = updated
            if series_id is not None:
                for idx, existing in enumerate(entry.raw):
                    if existing.get("id") == series_id:
                        entry.raw[idx] = updated
                        break

    def series_list(
        self,
        target: SonarrTarget,
        fetch: Callable[[SonarrTarget], list[dict[str, Any]]],
        *,
        max_age: float = SERIES_UI_TTL,
    ) -> list[dict[str, Any]]:
        """Return cached raw series list when fresh for ``target``; otherwise fetch and store."""
        now = self._now()
        with self._lock:
            generation = self._generation
            entry = self._entry
            if (
                entry is not None
                and not entry.ui_expired
                and entry.connection == target.connection_key
                and max_age > 0
                and now - entry.fetched_at < max_age
            ):
                return list(entry.raw)
        raw = list(fetch(target))
        by_tvdb = {s["tvdbId"]: s for s in raw if s.get("tvdbId")}
        done_at = self._now()
        with self._lock:
            if generation == self._generation:
                self._entry = _SeriesCacheEntry(
                    connection=target.connection_key,
                    fetched_at=done_at,
                    raw=raw,
                    by_tvdb=by_tvdb,
                    ui_expired=False,
                )
        return list(raw)

    def series_by_tvdb(
        self,
        target: SonarrTarget,
        fetch: Callable[[SonarrTarget], list[dict[str, Any]]],
        *,
        wanted: Collection[int] = (),
        max_age: float = SERIES_LIBRARY_TTL,
        miss_retry: float = SERIES_MISS_RETRY_SECONDS,
        target_resolver: Callable[[], SonarrTarget] | None = None,
    ) -> dict[int, dict[str, Any]]:
        """Return cached ``{tvdbId: series}`` mapping, re-fetching if stale, missing wanted IDs, or retargeted."""
        wanted_set = set(wanted)
        while True:
            with self._lock:
                generation = self._generation
                active = target_resolver() if target_resolver is not None else target
                entry = self._entry
                if entry is not None and entry.connection == active.connection_key:
                    age = self._now() - entry.fetched_at
                    if age <= max_age and (age <= miss_retry or wanted_set <= set(entry.by_tvdb)):
                        return dict(entry.by_tvdb)
            raw = list(fetch(active))
            by_tvdb = {s["tvdbId"]: s for s in raw if s.get("tvdbId")}
            done_at = self._now()
            with self._lock:
                if target_resolver is not None and target_resolver().connection_key != active.connection_key:
                    # The connection changed while asking: return the new Sonarr's IDs, never the old one's.
                    continue
                if generation == self._generation:
                    self._entry = _SeriesCacheEntry(
                        connection=active.connection_key,
                        fetched_at=done_at,
                        raw=raw,
                        by_tvdb=by_tvdb,
                        ui_expired=False,
                    )
            return dict(by_tvdb)

    def cached_series(self, target: SonarrTarget) -> list[dict[str, Any]]:
        with self._lock:
            entry = self._entry
            return list(entry.raw) if entry is not None and entry.connection == target.connection_key else []

    def known_order(self, tvdb_id: int, target: SonarrTarget) -> str:
        """Return the cached episode order only for the current connection."""
        with self._lock:
            entry = self._entry
            if entry is not None and entry.connection == target.connection_key:
                serie = entry.by_tvdb.get(tvdb_id)
                if serie is not None:
                    return str(serie.get("seasonType") or "official")
        return "official"


@dataclass
class _EpisodesCacheEntry:
    connection: tuple[str, str] = field(repr=False)
    turn: int
    fetched_at: float
    episodes: list[dict[str, Any]]
    revision: str | None


class SonarrEpisodesCache:
    """Each series' episodes, stamped with their connection: a series id means another series on another Sonarr.

    Fetches and clears take turns from one counter, so an answer never replaces what was cleared or fetched after it
    was asked for.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._turn = 0
        self._cleared = 0
        self._entries: dict[int, _EpisodesCacheEntry] = {}

    def clear(self, series_id: int | None = None) -> None:
        with self._lock:
            self._turn += 1
            self._cleared = self._turn
            if series_id is None:
                self._entries.clear()
            else:
                self._entries.pop(series_id, None)

    def episodes(
        self,
        target: SonarrTarget,
        series_id: int,
        fetch: Callable[[], list[dict[str, Any]]],
        *,
        max_age: float,
        target_resolver: Callable[[], SonarrTarget],
        revision: str | None = None,
    ) -> list[dict[str, Any]]:
        """``target``'s episodes of the series, fetched when none under ``max_age`` seconds old are kept."""
        with self._lock:
            entry = self._entries.get(series_id)
            if (
                entry is not None
                and entry.connection == target.connection_key
                and (revision is None or revision == entry.revision)
                and time.monotonic() - entry.fetched_at < max_age
            ):
                return entry.episodes
            self._turn += 1
            turn = self._turn
        episodes = fetch()
        configured = target_resolver().connection_key == target.connection_key
        with self._lock:
            entry = self._entries.get(series_id)
            if configured and turn > self._cleared and (entry is None or turn > entry.turn):
                self._entries[series_id] = _EpisodesCacheEntry(
                    connection=target.connection_key,
                    turn=turn,
                    fetched_at=time.monotonic(),
                    episodes=episodes,
                    revision=revision,
                )
        return episodes


@runtime_checkable
class SonarrClient(Protocol):
    """Deep client interface for all Sonarr v5 operations scoped to explicit ``SonarrTarget`` instances."""

    def status(self, target: SonarrTarget) -> str: ...

    def series_list(
        self,
        target: SonarrTarget,
        *,
        max_age: float = SERIES_UI_TTL,
    ) -> list[dict[str, Any]]: ...

    def series_by_tvdb(
        self,
        target: SonarrTarget,
        wanted: Collection[int] = (),
        *,
        max_age: float = SERIES_LIBRARY_TTL,
        miss_retry: float = SERIES_MISS_RETRY_SECONDS,
        target_resolver: Callable[[], SonarrTarget] | None = None,
    ) -> dict[int, dict[str, Any]]: ...

    def series(self, target: SonarrTarget, series_id: int) -> dict[str, Any]: ...

    def series_lookup(self, target: SonarrTarget, *, tvdb_id: int) -> list[dict[str, Any]]: ...

    def update_series(
        self,
        target: SonarrTarget,
        series_id: int,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    def episodes(
        self,
        target: SonarrTarget,
        *,
        series_id: int | str | None = None,
        episode_ids: Sequence[int] | None = None,
        include_subresources: str | Sequence[str] | None = None,
    ) -> list[dict[str, Any]]: ...

    def episode(self, target: SonarrTarget, episode_id: int) -> dict[str, Any]: ...

    def monitor_series(self, target: SonarrTarget, series_id: int, monitored: bool) -> dict[str, Any]: ...

    def monitor_episode(self, target: SonarrTarget, episode_id: int, monitored: bool) -> dict[str, Any]: ...

    def episode_files(self, target: SonarrTarget, series_id: int) -> list[dict[str, Any]]: ...

    def episode_file(self, target: SonarrTarget, file_id: int) -> dict[str, Any]: ...

    def calendar(
        self,
        target: SonarrTarget,
        start: str | datetime,
        end: str | datetime,
        *,
        include_unmonitored: bool | None = None,
        include_subresources: str = "series",
        timeout: float = READ_TIMEOUT,
    ) -> list[dict[str, Any]]: ...

    def root_folders(self, target: SonarrTarget) -> list[dict[str, Any]]: ...

    def quality_profile(self, target: SonarrTarget, profile_id: int) -> dict[str, Any]: ...

    def languages(self, target: SonarrTarget) -> list[dict[str, Any]]: ...

    def filesystem(self, target: SonarrTarget, path: str) -> dict[str, Any]: ...

    def manual_import_candidates(self, target: SonarrTarget, folder: str) -> list[dict[str, Any]]: ...

    def manual_import(
        self,
        target: SonarrTarget,
        files: Sequence[Mapping[str, Any]],
        *,
        import_mode: str = "move",
        timeout: float = READ_TIMEOUT,
    ) -> dict[str, Any]: ...

    def command(self, target: SonarrTarget, command_id: int) -> dict[str, Any]: ...

    def connections(self, target: SonarrTarget) -> list[dict[str, Any]]: ...

    def connection_schema(self, target: SonarrTarget) -> list[dict[str, Any]]: ...

    def create_connection(self, target: SonarrTarget, payload: Mapping[str, Any]) -> dict[str, Any]: ...

    def update_connection(
        self,
        target: SonarrTarget,
        connection_id: int,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    def delete_connection(self, target: SonarrTarget, connection_id: int) -> None: ...

    def get(
        self,
        target: SonarrTarget,
        path: str,
        *,
        timeout: float = READ_TIMEOUT,
        **params: Any,
    ) -> Any: ...

    def cached_series(self, target: SonarrTarget) -> list[dict[str, Any]]: ...

    def known_order(self, tvdb_id: int, target: SonarrTarget) -> str: ...

    def invalidate_series_cache(self) -> None: ...

    def expire_series_ui_cache(self) -> None: ...

    def update_cached_series(
        self,
        target: SonarrTarget,
        series_data: Mapping[str, Any],
        *,
        expire_ui: bool = True,
    ) -> None: ...

    def reconfigure(
        self,
        apply_fn: Callable[[], T],
        *,
        connection_changed: bool,
    ) -> T: ...


class HttpSonarrClient:
    """Production HTTP Sonarr v5 client with redirect/API-key protection and unified series cache."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        on_response: Callable[[str, str, Mapping[str, Any] | None, requests.Response], None] | None = None,
    ) -> None:
        self._cache = SonarrSeriesCache(clock=clock)
        self._on_response = on_response

    def status(self, target: SonarrTarget) -> str:
        response = _request_raw(
            "GET",
            target,
            "system/status",
            timeout=STATUS_TIMEOUT,
            on_response=self._on_response,
        )
        if response.status_code == 404:
            raise SonarrProtocolError(
                "Sonarr has no /api/v5 at this address: check its URL base, or update it to Sonarr 5"
            )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise SonarrProtocolError("Sonarr returned an unexpected JSON reply")
        return str(body.get("version", "?"))

    def _fetch_all_series(self, target: SonarrTarget) -> list[dict[str, Any]]:
        data = _call("GET", target, "series", timeout=READ_TIMEOUT, on_response=self._on_response)
        if not isinstance(data, list):
            raise SonarrProtocolError("Sonarr returned an unexpected series list")
        return [item for item in data if isinstance(item, dict)]

    def series_list(
        self,
        target: SonarrTarget,
        *,
        max_age: float = SERIES_UI_TTL,
    ) -> list[dict[str, Any]]:
        return self._cache.series_list(target, self._fetch_all_series, max_age=max_age)

    def series_by_tvdb(
        self,
        target: SonarrTarget,
        wanted: Collection[int] = (),
        *,
        max_age: float = SERIES_LIBRARY_TTL,
        miss_retry: float = SERIES_MISS_RETRY_SECONDS,
        target_resolver: Callable[[], SonarrTarget] | None = None,
    ) -> dict[int, dict[str, Any]]:
        return self._cache.series_by_tvdb(
            target,
            self._fetch_all_series,
            wanted=wanted,
            max_age=max_age,
            miss_retry=miss_retry,
            target_resolver=target_resolver,
        )

    def series(self, target: SonarrTarget, series_id: int) -> dict[str, Any]:
        return _call("GET", target, f"series/{int(series_id)}", on_response=self._on_response)

    def series_lookup(self, target: SonarrTarget, *, tvdb_id: int) -> list[dict[str, Any]]:
        return _call("GET", target, "series", params={"tvdbId": int(tvdb_id)}, on_response=self._on_response)

    def update_series(
        self,
        target: SonarrTarget,
        series_id: int,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        return _call(
            "PUT",
            target,
            f"series/{int(series_id)}",
            json_body=dict(payload),
            timeout=WRITE_TIMEOUT,
            on_response=self._on_response,
        )

    def episodes(
        self,
        target: SonarrTarget,
        *,
        series_id: int | str | None = None,
        episode_ids: Sequence[int] | None = None,
        include_subresources: str | Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        base_params: dict[str, Any] = {}
        if series_id is not None:
            base_params["seriesId"] = series_id
        if include_subresources is not None:
            base_params["includeSubresources"] = include_subresources
        if episode_ids is not None:
            ids = list(episode_ids)
            if not ids:
                return []
            if len(ids) > IDS_PER_REQUEST:
                out: list[dict[str, Any]] = []
                for start in range(0, len(ids), IDS_PER_REQUEST):
                    chunk = ids[start : start + IDS_PER_REQUEST]
                    out.extend(
                        _call(
                            "GET",
                            target,
                            "episode",
                            params={**base_params, "episodeIds": chunk},
                            on_response=self._on_response,
                        )
                    )
                return out
            base_params["episodeIds"] = ids
        return _call("GET", target, "episode", params=base_params, on_response=self._on_response)

    def episode(self, target: SonarrTarget, episode_id: int) -> dict[str, Any]:
        return _call("GET", target, f"episode/{int(episode_id)}", on_response=self._on_response)

    def monitor_series(self, target: SonarrTarget, series_id: int, monitored: bool) -> dict[str, Any]:
        rows = _call(
            "PUT",
            target,
            "series/editor",
            json_body={"seriesIds": [series_id], "monitored": monitored},
            timeout=WRITE_TIMEOUT,
            on_response=self._on_response,
        )
        row = _arr_http.confirmed_monitoring(rows, series_id, monitored, lambda: self.series(target, series_id))
        if row is None:
            raise SonarrProtocolError("Sonarr did not confirm the series monitoring change")
        return row

    def monitor_episode(self, target: SonarrTarget, episode_id: int, monitored: bool) -> dict[str, Any]:
        rows = _call(
            "PUT",
            target,
            "episode/monitor",
            json_body={"episodeIds": [episode_id], "monitored": monitored},
            timeout=WRITE_TIMEOUT,
            on_response=self._on_response,
        )
        row = _arr_http.confirmed_monitoring(rows, episode_id, monitored, lambda: self.episode(target, episode_id))
        if row is None:
            raise SonarrProtocolError("Sonarr did not confirm the episode monitoring change")
        return row

    def episode_files(self, target: SonarrTarget, series_id: int) -> list[dict[str, Any]]:
        return _call("GET", target, "episodefile", params={"seriesId": int(series_id)}, on_response=self._on_response)

    def episode_file(self, target: SonarrTarget, file_id: int) -> dict[str, Any]:
        return _call("GET", target, f"episodefile/{int(file_id)}", on_response=self._on_response)

    def calendar(
        self,
        target: SonarrTarget,
        start: str | datetime,
        end: str | datetime,
        *,
        include_unmonitored: bool | None = None,
        include_subresources: str = "series",
        timeout: float = READ_TIMEOUT,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "start": start.isoformat() if isinstance(start, datetime) else start,
            "end": end.isoformat() if isinstance(end, datetime) else end,
            "includeSubresources": include_subresources,
        }
        if include_unmonitored is not None:
            params["includeUnmonitored"] = "true" if include_unmonitored else "false"
        return _call("GET", target, "calendar", params=params, timeout=timeout, on_response=self._on_response)

    def root_folders(self, target: SonarrTarget) -> list[dict[str, Any]]:
        return _call("GET", target, "rootfolder", on_response=self._on_response)

    def quality_profile(self, target: SonarrTarget, profile_id: int) -> dict[str, Any]:
        return _call("GET", target, f"qualityprofile/{int(profile_id)}", on_response=self._on_response)

    def languages(self, target: SonarrTarget) -> list[dict[str, Any]]:
        return _call("GET", target, "language", on_response=self._on_response)

    def filesystem(self, target: SonarrTarget, path: str) -> dict[str, Any]:
        return _call(
            "GET",
            target,
            "filesystem",
            params={
                "path": path,
                "includeFiles": "false",
                "allowFoldersWithoutTrailingSlashes": "true",
            },
            on_response=self._on_response,
        )

    def manual_import_candidates(self, target: SonarrTarget, folder: str) -> list[dict[str, Any]]:
        return _call(
            "GET",
            target,
            "manualimport",
            params={"folder": folder, "filterExistingFiles": "false"},
            on_response=self._on_response,
        )

    def manual_import(
        self,
        target: SonarrTarget,
        files: Sequence[Mapping[str, Any]],
        *,
        import_mode: str = "move",
        timeout: float = READ_TIMEOUT,
    ) -> dict[str, Any]:
        return _call(
            "POST",
            target,
            "command",
            json_body={
                "name": "ManualImport",
                "files": [dict(item) for item in files],
                "importMode": import_mode,
            },
            timeout=timeout,
            on_response=self._on_response,
        )

    def command(self, target: SonarrTarget, command_id: int) -> dict[str, Any]:
        return _call("GET", target, f"command/{int(command_id)}", on_response=self._on_response)

    def connections(self, target: SonarrTarget) -> list[dict[str, Any]]:
        return _call("GET", target, "connection", timeout=CONNECTION_TIMEOUT, on_response=self._on_response)

    def connection_schema(self, target: SonarrTarget) -> list[dict[str, Any]]:
        return _call("GET", target, "connection/schema", timeout=CONNECTION_TIMEOUT, on_response=self._on_response)

    def create_connection(self, target: SonarrTarget, payload: Mapping[str, Any]) -> dict[str, Any]:
        return _call(
            "POST",
            target,
            "connection",
            json_body=dict(payload),
            timeout=CONNECTION_TIMEOUT,
            on_response=self._on_response,
        )

    def update_connection(
        self,
        target: SonarrTarget,
        connection_id: int,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        return _call(
            "PUT",
            target,
            f"connection/{int(connection_id)}",
            json_body=dict(payload),
            timeout=CONNECTION_TIMEOUT,
            on_response=self._on_response,
        )

    def delete_connection(self, target: SonarrTarget, connection_id: int) -> None:
        _call(
            "DELETE",
            target,
            f"connection/{int(connection_id)}",
            timeout=CONNECTION_TIMEOUT,
            expect_json=False,
            on_response=self._on_response,
        )

    def get(
        self,
        target: SonarrTarget,
        path: str,
        *,
        timeout: float = READ_TIMEOUT,
        **params: Any,
    ) -> Any:
        return _call("GET", target, path, params=params or None, timeout=timeout, on_response=self._on_response)

    def cached_series(self, target: SonarrTarget) -> list[dict[str, Any]]:
        return self._cache.cached_series(target)

    def known_order(self, tvdb_id: int, target: SonarrTarget) -> str:
        return self._cache.known_order(tvdb_id, target)

    def invalidate_series_cache(self) -> None:
        self._cache.invalidate()

    def expire_series_ui_cache(self) -> None:
        self._cache.expire_ui()

    def update_cached_series(
        self,
        target: SonarrTarget,
        series_data: Mapping[str, Any],
        *,
        expire_ui: bool = True,
    ) -> None:
        self._cache.update_series(target, series_data, expire_ui=expire_ui)

    def reconfigure(
        self,
        apply_fn: Callable[[], T],
        *,
        connection_changed: bool,
    ) -> T:
        return self._cache.reconfigure(
            apply_fn,
            connection_changed=connection_changed,
        )
