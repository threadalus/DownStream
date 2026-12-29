"""In-memory Sonarr client for unit tests."""

from __future__ import annotations

import copy
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, TypeVar

from downstream.web.sonarr import (
    DEFAULT_WEBHOOK_SCHEMA,
    READ_TIMEOUT,
    SERIES_LIBRARY_TTL,
    SERIES_MISS_RETRY_SECONDS,
    SERIES_UI_TTL,
    SonarrProtocolError,
    SonarrSeriesCache,
    SonarrTarget,
)

T = TypeVar("T")


def _records(raw: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    return [copy.deepcopy(dict(item)) for item in raw or ()]


def _records_by_id(raw: Sequence[Mapping[str, Any]] | Mapping[Any, Any] | None) -> dict[int, dict[str, Any]]:
    if isinstance(raw, Mapping):
        return {int(k): copy.deepcopy(dict(v)) for k, v in raw.items()}
    return {int(item["id"]): item for item in _records(raw)}


class FakeSonarr:
    """In-memory Sonarr client using the real series cache, with injectable errors and handlers."""

    def __init__(
        self,
        *,
        version: str = "5.0.0",
        series: Sequence[Mapping[str, Any]] | None = None,
        episodes: Sequence[Mapping[str, Any]] | None = None,
        episode_files: Sequence[Mapping[str, Any]] | Mapping[Any, Any] | None = None,
        calendar: Sequence[Mapping[str, Any]] | None = None,
        root_folders: Sequence[Mapping[str, Any]] | None = None,
        quality_profiles: Mapping[Any, Any] | None = None,
        languages: Sequence[Mapping[str, Any]] | None = None,
        filesystem: Mapping[str, Mapping[str, Any]] | None = None,
        manual_import_candidates: Mapping[str, Sequence[Mapping[str, Any]]]
        | Callable[[SonarrTarget, str], list[dict[str, Any]]]
        | None = None,
        connections: Sequence[Mapping[str, Any]] | None = None,
        connection_schema: Sequence[Mapping[str, Any]] | None = None,
        clock: Callable[[], float] | None = None,
        auto_complete_imports: bool = True,
    ) -> None:
        self._cache = SonarrSeriesCache(clock=clock)
        self._version = version
        self._series = _records(series)
        self._episodes = _records(episodes)
        self._episode_files = _records_by_id(episode_files)
        self._calendar = _records(calendar) if calendar is not None else None
        self._root_folders = _records(root_folders)
        self._quality_profiles = _records_by_id(quality_profiles)
        self._languages = _records(languages)
        self._filesystem: dict[str, dict[str, Any]] = {
            str(k): copy.deepcopy(dict(v)) for k, v in (filesystem or {}).items()
        }
        self._manual_import_candidates = manual_import_candidates
        self._connections = _records(connections)
        self._connection_schema: list[dict[str, Any]] = [
            copy.deepcopy(dict(item)) for item in (connection_schema or DEFAULT_WEBHOOK_SCHEMA)
        ]
        self._commands: dict[int, dict[str, Any]] = {}
        self._next_command_id = 1
        self._next_file_id = 9000
        self._next_connection_id = 1
        self._auto_complete_imports = auto_complete_imports
        self._errors: dict[str, Exception] = {}
        self._handlers: dict[str, Callable[..., Any]] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.imports: list[tuple[list[dict[str, Any]], str]] = []

    def set_error(self, operation: str, error: Exception | None) -> None:
        if error is None:
            self._errors.pop(operation, None)
        else:
            self._errors[operation] = error

    def on_call(self, operation: str, handler: Callable[..., Any] | None) -> None:
        if handler is None:
            self._handlers.pop(operation, None)
        else:
            self._handlers[operation] = handler

    def _record_and_check(self, operation: str, target: SonarrTarget, **details: Any) -> Any:
        self.calls.append((operation, target.url, details))
        err = self._errors.get(operation)
        if err is not None:
            raise err
        return self._handlers.get(operation)

    def _attach_subresources(
        self,
        ep: dict[str, Any],
        include_subresources: str | Sequence[str] | None,
    ) -> dict[str, Any]:
        result = copy.deepcopy(ep)
        if not include_subresources:
            return result
        subs = (include_subresources,) if isinstance(include_subresources, str) else tuple(include_subresources)
        if "series" in subs and "series" not in result:
            sid = result.get("seriesId")
            serie = next((s for s in self._series if s.get("id") == sid), None)
            if serie is not None:
                result["series"] = copy.deepcopy(serie)
        if "episodeFile" in subs and "episodeFile" not in result:
            fid = result.get("episodeFileId")
            if fid and (ef := self._episode_files.get(int(fid))) is not None:
                result["episodeFile"] = copy.deepcopy(ef)
        return result

    def status(self, target: SonarrTarget) -> str:
        handler = self._record_and_check("status", target, url=target.url)
        if handler is not None:
            return str(handler(target))
        return self._version

    def _fetch_all_series(self, target: SonarrTarget) -> list[dict[str, Any]]:
        handler = self._record_and_check("series_list", target, url=target.url)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target)]
        return [copy.deepcopy(item) for item in self._series]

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
        handler = self._record_and_check("series", target, series_id=series_id)
        if handler is not None:
            return copy.deepcopy(dict(handler(target, series_id)))
        for item in self._series:
            if item.get("id") == int(series_id):
                return copy.deepcopy(item)
        return {}

    def series_lookup(self, target: SonarrTarget, *, tvdb_id: int) -> list[dict[str, Any]]:
        handler = self._record_and_check("series_lookup", target, tvdb_id=tvdb_id)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target, tvdb_id=tvdb_id)]
        return [copy.deepcopy(item) for item in self._series if item.get("tvdbId") == int(tvdb_id)]

    def update_series(
        self,
        target: SonarrTarget,
        series_id: int,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        handler = self._record_and_check("update_series", target, series_id=series_id, payload=dict(payload))
        if handler is not None:
            return copy.deepcopy(dict(handler(target, series_id, payload)))
        updated = copy.deepcopy(dict(payload))
        bucket = self._series
        for idx, item in enumerate(bucket):
            if item.get("id") == int(series_id):
                bucket[idx] = updated
                return copy.deepcopy(updated)
        bucket.append(updated)
        return copy.deepcopy(updated)

    def episodes(
        self,
        target: SonarrTarget,
        *,
        series_id: int | str | None = None,
        episode_ids: Sequence[int] | None = None,
        include_subresources: str | Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        handler = self._record_and_check(
            "episodes",
            target,
            series_id=series_id,
            episode_ids=list(episode_ids) if episode_ids is not None else None,
            include_subresources=include_subresources,
        )
        if handler is not None:
            return [
                copy.deepcopy(dict(item))
                for item in handler(
                    target,
                    series_id=series_id,
                    episode_ids=episode_ids,
                    include_subresources=include_subresources,
                )
            ]
        items = self._episodes
        if series_id is not None:
            items = [e for e in items if str(e.get("seriesId")) == str(series_id)]
        if episode_ids is not None:
            wanted = set(episode_ids)
            items = [e for e in items if e.get("id") in wanted]
        return [self._attach_subresources(e, include_subresources) for e in items]

    def episode(self, target: SonarrTarget, episode_id: int) -> dict[str, Any]:
        handler = self._record_and_check("episode", target, episode_id=episode_id)
        if handler is not None:
            return copy.deepcopy(dict(handler(target, episode_id)))
        for item in self._episodes:
            if item.get("id") == int(episode_id):
                return copy.deepcopy(item)
        return {}

    def monitor_series(self, target: SonarrTarget, series_id: int, monitored: bool) -> dict[str, Any]:
        self._record_and_check("monitor_series", target, series_id=series_id, monitored=monitored)
        for row in self._series:
            if row["id"] == series_id:
                row["monitored"] = monitored
                return copy.deepcopy(row)
        return {}

    def monitor_episode(self, target: SonarrTarget, episode_id: int, monitored: bool) -> dict[str, Any]:
        self._record_and_check("monitor_episode", target, episode_id=episode_id, monitored=monitored)
        for row in self._episodes:
            if row["id"] == episode_id:
                row["monitored"] = monitored
                return copy.deepcopy(row)
        return {}

    def episode_files(self, target: SonarrTarget, series_id: int) -> list[dict[str, Any]]:
        handler = self._record_and_check("episode_files", target, series_id=series_id)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target, series_id)]
        return [
            copy.deepcopy(ef)
            for ef in self._episode_files.values()
            if ef.get("seriesId") is None or ef.get("seriesId") == int(series_id)
        ]

    def episode_file(self, target: SonarrTarget, file_id: int) -> dict[str, Any]:
        handler = self._record_and_check("episode_file", target, file_id=file_id)
        if handler is not None:
            return copy.deepcopy(dict(handler(target, file_id)))
        ef = self._episode_files.get(int(file_id))
        return copy.deepcopy(ef) if ef is not None else {}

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
        start_s = start.isoformat() if isinstance(start, datetime) else start
        end_s = end.isoformat() if isinstance(end, datetime) else end
        handler = self._record_and_check(
            "calendar",
            target,
            start=start_s,
            end=end_s,
            include_unmonitored=include_unmonitored,
            include_subresources=include_subresources,
            timeout=timeout,
        )
        if handler is not None:
            return [
                copy.deepcopy(dict(item))
                for item in handler(
                    target,
                    start_s,
                    end_s,
                    include_unmonitored=include_unmonitored,
                    include_subresources=include_subresources,
                    timeout=timeout,
                )
            ]
        source = self._calendar if self._calendar is not None else self._episodes
        out = []
        for ep in source:
            if include_unmonitored is False and not ep.get("monitored", True):
                continue
            out.append(self._attach_subresources(ep, include_subresources))
        return out

    def root_folders(self, target: SonarrTarget) -> list[dict[str, Any]]:
        handler = self._record_and_check("root_folders", target)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target)]
        return [copy.deepcopy(item) for item in self._root_folders]

    def quality_profile(self, target: SonarrTarget, profile_id: int) -> dict[str, Any]:
        handler = self._record_and_check("quality_profile", target, profile_id=profile_id)
        if handler is not None:
            return copy.deepcopy(dict(handler(target, profile_id)))
        profile = self._quality_profiles.get(int(profile_id))
        return copy.deepcopy(profile) if profile is not None else {"id": int(profile_id), "items": []}

    def languages(self, target: SonarrTarget) -> list[dict[str, Any]]:
        handler = self._record_and_check("languages", target)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target)]
        return [copy.deepcopy(item) for item in self._languages]

    def filesystem(self, target: SonarrTarget, path: str) -> dict[str, Any]:
        handler = self._record_and_check("filesystem", target, path=path)
        if handler is not None:
            return copy.deepcopy(dict(handler(target, path)))
        return copy.deepcopy(self._filesystem.get(path, {"directories": [], "parent": None}))

    def manual_import_candidates(self, target: SonarrTarget, folder: str) -> list[dict[str, Any]]:
        handler = self._record_and_check("manual_import_candidates", target, folder=folder)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target, folder)]
        if callable(self._manual_import_candidates):
            return [copy.deepcopy(dict(item)) for item in self._manual_import_candidates(target, folder)]
        if isinstance(self._manual_import_candidates, Mapping):
            return [copy.deepcopy(dict(item)) for item in self._manual_import_candidates.get(folder, ())]
        return []

    def manual_import(
        self,
        target: SonarrTarget,
        files: Sequence[Mapping[str, Any]],
        *,
        import_mode: str = "move",
        timeout: float = READ_TIMEOUT,
    ) -> dict[str, Any]:
        file_list = [copy.deepcopy(dict(item)) for item in files]
        handler = self._record_and_check(
            "manual_import",
            target,
            files=file_list,
            import_mode=import_mode,
            timeout=timeout,
        )
        self.imports.append((file_list, import_mode))
        if handler is not None:
            return copy.deepcopy(dict(handler(target, file_list, import_mode=import_mode, timeout=timeout)))
        cmd_id = self._next_command_id
        self._next_command_id += 1
        cmd = {"id": cmd_id, "name": "ManualImport", "status": "completed"}
        self._commands[cmd_id] = cmd
        if self._auto_complete_imports:
            for item in file_list:
                file_id = self._next_file_id
                self._next_file_id += 1
                self._episode_files[file_id] = {
                    "id": file_id,
                    "seriesId": item.get("seriesId"),
                    "path": item.get("path", ""),
                    "quality": item.get("quality", {}),
                }
                wanted_ids = set(item.get("episodeIds") or ())
                for ep in self._episodes:
                    if ep.get("id") in wanted_ids:
                        ep["hasFile"] = True
                        ep["episodeFileId"] = file_id
        return copy.deepcopy(cmd)

    def command(self, target: SonarrTarget, command_id: int) -> dict[str, Any]:
        handler = self._record_and_check("command", target, command_id=command_id)
        if handler is not None:
            return copy.deepcopy(dict(handler(target, command_id)))
        cmd = self._commands.get(int(command_id))
        return copy.deepcopy(cmd) if cmd is not None else {"id": int(command_id), "status": "completed"}

    def connections(self, target: SonarrTarget) -> list[dict[str, Any]]:
        handler = self._record_and_check("connections", target)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target)]
        return [copy.deepcopy(item) for item in self._connections]

    def connection_schema(self, target: SonarrTarget) -> list[dict[str, Any]]:
        handler = self._record_and_check("connection_schema", target)
        if handler is not None:
            return [copy.deepcopy(dict(item)) for item in handler(target)]
        return copy.deepcopy(self._connection_schema)

    def create_connection(self, target: SonarrTarget, payload: Mapping[str, Any]) -> dict[str, Any]:
        handler = self._record_and_check("create_connection", target, payload=dict(payload))
        if handler is not None:
            return copy.deepcopy(dict(handler(target, payload)))
        item = copy.deepcopy(dict(payload))
        item.setdefault("id", self._next_connection_id)
        self._next_connection_id = max(self._next_connection_id + 1, int(item["id"]) + 1)
        self._connections.append(item)
        return copy.deepcopy(item)

    def update_connection(
        self,
        target: SonarrTarget,
        connection_id: int,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        handler = self._record_and_check(
            "update_connection",
            target,
            connection_id=connection_id,
            payload=dict(payload),
        )
        if handler is not None:
            return copy.deepcopy(dict(handler(target, connection_id, payload)))
        item = copy.deepcopy(dict(payload))
        item["id"] = int(connection_id)
        bucket = self._connections
        for idx, existing in enumerate(bucket):
            if existing.get("id") == int(connection_id):
                bucket[idx] = item
                return copy.deepcopy(item)
        bucket.append(item)
        return copy.deepcopy(item)

    def delete_connection(self, target: SonarrTarget, connection_id: int) -> None:
        handler = self._record_and_check("delete_connection", target, connection_id=connection_id)
        if handler is not None:
            handler(target, connection_id)
            return
        bucket = self._connections
        self._connections = [item for item in bucket if item.get("id") != int(connection_id)]

    def get(
        self,
        target: SonarrTarget,
        path: str,
        *,
        timeout: float = READ_TIMEOUT,
        **params: Any,
    ) -> Any:
        handler = self._record_and_check("get", target, path=path, timeout=timeout, params=params)
        if handler is not None:
            return handler(target, path, timeout=timeout, **params)
        if path == "system/status":
            return {"version": self.status(target)}
        if path == "series":
            if "tvdbId" in params:
                return self.series_lookup(target, tvdb_id=int(params["tvdbId"]))
            return self._fetch_all_series(target)
        if path.startswith("series/"):
            return self.series(target, int(path.split("/", 1)[1]))
        if path == "episode":
            return self.episodes(
                target,
                series_id=params.get("seriesId"),
                episode_ids=params.get("episodeIds"),
                include_subresources=params.get("includeSubresources"),
            )
        if path.startswith("episode/"):
            return self.episode(target, int(path.split("/", 1)[1]))
        if path == "episodefile":
            return self.episode_files(target, int(params["seriesId"]))
        if path.startswith("episodefile/"):
            return self.episode_file(target, int(path.split("/", 1)[1]))
        if path == "calendar":
            unmon = params.get("includeUnmonitored")
            return self.calendar(
                target,
                params.get("start", ""),
                params.get("end", ""),
                include_unmonitored=(None if unmon is None else str(unmon).lower() == "true"),
                include_subresources=params.get("includeSubresources", "series"),
                timeout=timeout,
            )
        if path == "rootfolder":
            return self.root_folders(target)
        if path.startswith("qualityprofile/"):
            return self.quality_profile(target, int(path.split("/", 1)[1]))
        if path == "language":
            return self.languages(target)
        if path == "manualimport":
            return self.manual_import_candidates(target, str(params.get("folder") or ""))
        if path.startswith("command/"):
            return self.command(target, int(path.split("/", 1)[1]))
        if path == "connection":
            return self.connections(target)
        if path == "connection/schema":
            return self.connection_schema(target)
        raise SonarrProtocolError(f"FakeSonarr does not handle GET {path}")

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
