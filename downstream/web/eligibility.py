"""Unified provider eligibility across series availability probing and movie search."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from downstream.downloader.core.engine import EngineError, SyncEngine
from downstream.web import cookies, sources, sync
from downstream.web.config_store import entries_by_id
from downstream.web.files import no_credentials

S = TypeVar("S")
R = TypeVar("R")


def display_name(
    service_info: Mapping[str, Any],
    service_name_fn: Callable[[Mapping[str, Any]], str] | None = None,
) -> str:
    explicit = service_info.get("name")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if service_name_fn is not None:
        resolved = service_name_fn(service_info)
        if isinstance(resolved, str) and resolved.strip():
            return resolved.strip()
    return str(service_info.get("tag") or "")


def has_usable_cookie(entries: Sequence[Mapping[str, Any]] | None) -> bool:
    """Whether at least one cookie entry is readable, unexpired, and contains a login or session cookie."""
    if not entries:
        return False
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        if (
            not entry.get("expired")
            and not entry.get("unreadable")
            and (entry.get("expires") is not None or bool(entry.get("session")))
        ):
            return True
    return False


def _country_codes(raw: object) -> set[str] | None:
    if not raw:
        return set()
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return None
    return {str(code).strip().upper() for code in raw if code}


def is_anonymous_service(service_info: Mapping[str, Any], country: str) -> bool:
    """Whether a service needs no sign-in and is available in ``country`` (respecting geofence and geoblock)."""
    methods = service_info.get("auth_methods")
    is_open = service_info.get("needs_auth") is False or (isinstance(methods, (list, tuple)) and len(methods) == 0)
    if not is_open:
        return False
    fence = _country_codes(service_info.get("geofence"))
    block = _country_codes(service_info.get("geoblock"))
    if fence is None or block is None:
        return False
    norm_country = str(country or "").strip().upper()
    if fence and (not norm_country or norm_country not in fence):
        return False
    if norm_country and norm_country in block:
        return False
    return True


def auth_profile_services(
    auth_profiles: Mapping[str, Sequence[object]] | Iterable[str] | None,
) -> set[str]:
    """Service tags that have at least one configured auth profile."""
    if auth_profiles is None:
        return set()
    if isinstance(auth_profiles, Mapping):
        return {
            tag.strip()
            for tag, profiles in auth_profiles.items()
            if isinstance(tag, str) and tag.strip() and bool(profiles)
        }
    return {tag.strip() for tag in auth_profiles if isinstance(tag, str) and tag.strip()}


def validated_observed_services(
    observations: Mapping[str, Mapping[str, Mapping[str, Any]]] | None,
    clears: Mapping[str, Mapping[str, str]] | None,
    *,
    all_services_key: str = "*",
) -> set[str]:
    """Service tags with a durable validated auth observation newer than the last clear."""
    if not isinstance(observations, Mapping):
        return set()
    clears_map = clears if isinstance(clears, Mapping) else {}
    tags: set[str] = set()
    for backend, observed in observations.items():
        if not isinstance(observed, Mapping):
            continue
        raw_cleared = clears_map.get(backend)
        cleared = raw_cleared if isinstance(raw_cleared, Mapping) else {}
        all_cleared = str(cleared.get(all_services_key) or "")
        for tag, seen in observed.items():
            if not isinstance(tag, str) or not tag.strip() or not isinstance(seen, Mapping):
                continue
            last_clear = max(str(cleared.get(tag) or ""), all_cleared)
            if seen.get("state") == "validated" and str(seen.get("observed_at") or "") > last_clear:
                tags.add(tag.strip())
    return tags


def worker_routed_services(config: Mapping[str, Any] | None) -> set[str]:
    """Service tags explicitly routed to a remote worker/backend in ``service_defaults``."""
    if not isinstance(config, Mapping):
        return set()
    defaults = config.get("service_defaults")
    if not isinstance(defaults, Mapping):
        return set()
    return {
        tag.strip()
        for tag, levels in defaults.items()
        if isinstance(tag, str)
        and tag.strip()
        and isinstance(levels, Mapping)
        and bool(levels.get("worker") or levels.get("backend"))
    }


def _add_tag(tags: set[str], value: object) -> None:
    if isinstance(value, str) and (stripped := value.strip()):
        tags.add(stripped)


def _add_season_page_tags(tags: set[str], raw_pages: object) -> None:
    if isinstance(raw_pages, Mapping):
        for page in raw_pages.values():
            if isinstance(page, Mapping):
                _add_tag(tags, page.get("service"))


def series_used_services(config: Mapping[str, Any] | None) -> list[str]:
    """Sorted service tags referenced by managed series via ``sources.series_sources()`` and legacy/season-page fields."""
    if not isinstance(config, Mapping):
        return []
    raw_series = config.get("series")
    if not isinstance(raw_series, Mapping):
        return []
    tags: set[str] = set()
    for show in entries_by_id(raw_series).values():
        if not isinstance(show, Mapping):
            continue
        raw_sources = show.get("sources")
        if isinstance(raw_sources, (list, tuple)) and raw_sources:
            for src in sources.series_sources(show):
                _add_tag(tags, src.get("service"))
                _add_season_page_tags(tags, src.get("season_pages"))
            for entry in raw_sources:
                if isinstance(entry, Mapping):
                    if entry.get("programmes") is True:
                        _add_tag(tags, entry.get("service"))
                    _add_season_page_tags(tags, entry.get("season_pages"))
            _add_season_page_tags(tags, show.get("season_pages"))
            continue
        materialized = sources.series_sources(show)
        for src in materialized:
            _add_tag(tags, src.get("service"))
            _add_season_page_tags(tags, src.get("season_pages"))
        _add_tag(tags, show.get("service"))
        _add_season_page_tags(tags, show.get("season_pages"))
        if not materialized and isinstance(fallback := show.get("fallback"), Mapping):
            _add_tag(tags, fallback.get("service"))
            _add_season_page_tags(tags, fallback.get("season_pages"))
    return sorted(tags)


def read_auth_profiles(engine: SyncEngine) -> dict[str, list[str]]:
    """Read configured auth profiles from ``engine``, returning empty on engine errors."""
    with contextlib.suppress(EngineError):
        raw = engine.auth.list_profiles()
        if isinstance(raw, Mapping):
            return {
                str(tag): list(profiles)
                for tag, profiles in raw.items()
                if isinstance(tag, str) and isinstance(profiles, Sequence) and not isinstance(profiles, (str, bytes))
            }
    return {}


def read_cookie_files(
    engine: SyncEngine,
    cookies_dir: str | Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """List cookie summaries from ``cookies_dir`` or ``engine.system.paths().cookies``, returning empty on errors."""
    with contextlib.suppress(EngineError, OSError):
        folder = Path(cookies_dir) if cookies_dir else engine.system.paths().cookies
        return cookies.list_all(folder)
    return {}


def eligible_services(
    all_services: Sequence[Mapping[str, Any]],
    *,
    config: Mapping[str, Any] | None = None,
    cookie_files: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    auth_profiles: Mapping[str, Sequence[object]] | Iterable[str] | None = None,
    auth_status: Mapping[str, Mapping[str, Any]] | None = None,
    validated_services: Iterable[str] = (),
    used_services: Iterable[str] | None = None,
    country: str = "",
    extra_services: Iterable[str] = (),
    include_service_defaults: bool = False,
    include_worker_routed: bool = False,
    require_explicit_search: bool = False,
    service_name_fn: Callable[[Mapping[str, Any]], str] | None = None,
    order: Literal["priority", "tag"] = "priority",
) -> list[dict[str, Any]]:
    """Select eligible providers using shared auth, cookie, geo, series-use, and worker-routing rules."""
    extra_set = {t.strip() for t in extra_services if isinstance(t, str) and t.strip()}
    raw_used = series_used_services(config) if used_services is None else used_services
    used_set = {t.strip() for t in raw_used if isinstance(t, str) and t.strip()}
    profile_set = auth_profile_services(auth_profiles)
    validated_set = {t.strip() for t in validated_services if isinstance(t, str) and t.strip()}
    worker_set = worker_routed_services(config) if include_worker_routed else set()
    defaults_map = config.get("service_defaults") if include_service_defaults and isinstance(config, Mapping) else None
    cookie_map = cookie_files or {}
    auth_map = auth_status or {}

    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in all_services:
        if not isinstance(raw, Mapping):
            continue
        raw_tag = raw.get("tag")
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            continue
        tag = raw_tag.strip()
        if tag in seen:
            continue
        seen.add(tag)

        is_extra = tag in extra_set
        is_worker = tag in worker_set
        has_search = raw.get("has_search")
        searchable = bool(has_search) if require_explicit_search else (has_search is not False)
        if not searchable and not is_extra and not is_worker:
            continue

        auth_mapping = sync.probe_authentication(tag, auth_map, config)
        needs_action = auth_mapping.get("needs_user_action") is True

        eligible = (
            is_extra
            or is_worker
            or tag in used_set
            or tag in profile_set
            or tag in validated_set
            or has_usable_cookie(cookie_map.get(tag))
            or auth_mapping.get("state") == "validated"
            or (isinstance(defaults_map, Mapping) and tag in defaults_map)
            or is_anonymous_service(raw, country)
        )
        if not eligible:
            continue

        if needs_action:
            if not is_extra:
                continue
            entry = {**dict(raw), "tag": tag, "_needs_auth": True}
        else:
            entry = {**dict(raw), "tag": tag}
        if not entry.get("name"):
            entry["name"] = display_name(raw, service_name_fn)
        selected.append(entry)

    if include_worker_routed:
        for tag in sorted(worker_set - seen):
            entry = {"tag": tag}
            entry["name"] = display_name(entry, service_name_fn)
            selected.append(entry)

    if order == "tag":
        selected.sort(key=lambda item: item["tag"])
    else:
        selected.sort(
            key=lambda item: (
                sources.priority_rank(item["tag"], show=None, config=config),
                display_name(item, service_name_fn).casefold(),
                item["tag"],
            )
        )
    return selected


@dataclass(frozen=True)
class ServiceInputs:
    """One recheck request's service discovery, with the durable login evidence movies use."""

    tv: dict[str, Any]
    validated_services: set[str]
    cookie_folder: str | None


def configured_media_services(
    all_services: Sequence[Mapping[str, Any]] | None = None,
    *,
    config: Mapping[str, Any] | None = None,
    coord: Any = None,
    shared: ServiceInputs | None = None,
    cookie_files: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    auth_profiles: Mapping[str, Sequence[object]] | Iterable[str] | None = None,
    auth_status: Mapping[str, Mapping[str, Any]] | None = None,
    validated_services: Iterable[str] | None = None,
    used_services: Iterable[str] | None = None,
    country: str | None = None,
    extra_services: Iterable[str] = (),
    include_service_defaults: bool = False,
    include_worker_routed: bool = False,
    require_explicit_search: bool = False,
    override_shared_cookie_dir: bool = False,
    service_name_fn: Callable[[Mapping[str, Any]], str] | None = None,
    order: Literal["priority", "tag"] = "priority",
) -> list[dict[str, Any]]:
    """Discover or reuse cookie/auth evidence and select configured services for movies or TV."""
    if all_services is None and shared is None and coord is None:
        raise ValueError("configured_media_services requires all_services, shared, or coord")

    with sync.on_coordinator(coord) if coord is not None else contextlib.nullcontext() as active_coord:
        settings: Mapping[str, Any] = active_coord.settings() if active_coord is not None else {}
        if country is None:
            if active_coord is not None:
                country = str(settings.get("country") or "AU").upper()
            elif shared is not None:
                country = str(shared.tv.get("country") or "")
            else:
                country = ""

        if shared is not None:
            context = shared.tv
            config = context.get("config") if config is None else config
            all_services = context["all_services"] if all_services is None else all_services
            auth_profiles = context["auth_profiles"] if auth_profiles is None else auth_profiles
            used_services = context["used_services"] if used_services is None else used_services
            validated_services = shared.validated_services if validated_services is None else validated_services
            service_name_fn = context.get("service_name_fn") if service_name_fn is None else service_name_fn
            if cookie_files is None:
                cookie_files = context["cookie_files"]
                if (
                    override_shared_cookie_dir
                    and active_coord is not None
                    and settings.get("downloader_config_dir")
                    and not settings.get("cookies_dir")
                ):
                    # The TV cookie path may be overridden by a separate downstream.yaml.
                    try:
                        folder = active_coord.engine.system.paths().cookies
                        if str(folder) != shared.cookie_folder:
                            cookie_files = read_cookie_files(active_coord.engine, folder)
                    except (EngineError, OSError):
                        cookie_files = {}
        elif active_coord is not None:
            engine = active_coord.engine
            if cookie_files is None:
                cookie_files = read_cookie_files(engine, settings.get("cookies_dir"))
            if auth_profiles is None:
                auth_profiles = read_auth_profiles(engine)
            if validated_services is None:
                validated_services = validated_observed_services(
                    sync.read_authentication_observations(),
                    sync.read_authentication_clears(),
                    all_services_key=sync.ALL_SERVICES,
                )
            if all_services is None:
                all_services = engine.catalogue.list_services().services

        return eligible_services(
            all_services or (),
            config=config,
            cookie_files=cookie_files,
            auth_profiles=auth_profiles,
            auth_status=auth_status,
            validated_services=() if validated_services is None else validated_services,
            used_services=used_services,
            country=country,
            extra_services=extra_services,
            include_service_defaults=include_service_defaults,
            include_worker_routed=include_worker_routed,
            require_explicit_search=require_explicit_search,
            service_name_fn=service_name_fn,
            order=order,
        )


@dataclass(frozen=True)
class ServiceFanoutFailure:
    """One service's failure or timeout from ``bounded_service_fanout``."""

    service: str
    reason: str


def bounded_service_fanout(
    services: Sequence[S],
    fn: Callable[[S], R],
    *,
    deadline: float | None = None,
    max_workers: int = 8,
    slots: threading.Semaphore | None = None,
    timeout_label: str = "Timed out",
    service_name: Callable[[S], str] | None = None,
    format_error: Callable[[BaseException], str] | None = None,
    thread_name_prefix: str = "service-fanout",
) -> tuple[list[R], list[ServiceFanoutFailure]]:
    """Run ``fn`` across ``services`` in parallel under one deadline and concurrency bound."""
    if not services:
        return [], []

    def _name(item: S) -> str:
        if service_name is not None:
            return service_name(item)
        if isinstance(item, Mapping):
            return str(item.get("tag") or item.get("service") or "").strip()
        return str(item).strip()

    reason_of = format_error or (lambda err: no_credentials(err) or type(err).__name__)

    def _run(item: S) -> R:
        acquired = False
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (slots is not None and not (acquired := slots.acquire(timeout=remaining))):
                raise TimeoutError(timeout_label)
        elif slots is not None:
            acquired = slots.acquire()
        try:
            return fn(item)
        finally:
            if acquired and slots is not None:
                slots.release()

    timed_out = False
    pool = ThreadPoolExecutor(
        max_workers=min(max(1, max_workers), len(services)), thread_name_prefix=thread_name_prefix
    )
    try:
        asked = [(pool.submit(_run, item), item) for item in services]
        done, not_done = wait(
            [future for future, _ in asked],
            timeout=None if deadline is None else max(0.0, deadline - time.monotonic()),
        )
        timed_out = bool(not_done)
        for future in not_done:
            future.cancel()
    finally:
        pool.shutdown(wait=not timed_out, cancel_futures=True)

    successes: list[R] = []
    failures: list[ServiceFanoutFailure] = []
    for future, item in asked:
        tag = _name(item)
        if future not in done or future.cancelled():
            failures.append(ServiceFanoutFailure(tag, timeout_label))
        elif (error := future.exception()) is not None:
            failures.append(ServiceFanoutFailure(tag, reason_of(error)))
        else:
            successes.append(future.result())
    return successes, failures
