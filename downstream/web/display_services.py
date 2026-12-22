"""Shared display-service registry and helpers for movies and TV series."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DisplayService:
    tag: str
    name: str
    adapter: str
    catalog: str


DEFAULT_CATALOGS = {"ATVP": "subscription"}
CATALOG_DISPLAY_SERVICES = {
    ("ATVP", "itunes"): DisplayService(tag="ITUNES", name="iTunes", adapter="ATVP", catalog="itunes"),
}
DISPLAY_SERVICE_NAMES = {ds.tag: ds.name for ds in CATALOG_DISPLAY_SERVICES.values()}
_DISPLAY_SERVICE_BY_TAG = {ds.tag: ds for ds in CATALOG_DISPLAY_SERVICES.values()}
_PURCHASED_LABEL_RE = re.compile(r"\bpurchas(?:e|ed)\b", re.I)


def _adapter_of(entry: Mapping[str, Any], service: str | None = None) -> str:
    raw = service if service is not None else entry.get("service")
    return raw.strip() if isinstance(raw, str) else ""


def search_result_catalog(service: str, result: Mapping[str, Any]) -> str:
    catalog = result.get("catalog")
    if isinstance(catalog, str) and catalog.strip():
        return catalog.strip().lower()
    # Older workers only identify purchases in the label.
    if service == "ATVP":
        label = result.get("label")
        if isinstance(label, str) and _PURCHASED_LABEL_RE.search(label):
            return "itunes"
    return ""


def catalog_of(entry: Mapping[str, Any], *, service: str | None = None) -> str:
    svc = _adapter_of(entry, service)
    raw_catalog = entry.get("catalog")
    if isinstance(raw_catalog, str) and raw_catalog.strip():
        return raw_catalog.strip().lower()
    svc_opts = entry.get("service_options")
    if isinstance(svc_opts, Mapping):
        opt_catalog = svc_opts.get("--catalog")
        if isinstance(opt_catalog, str) and opt_catalog.strip():
            return opt_catalog.strip().lower()
    raw_display = entry.get("display_service")
    if isinstance(raw_display, str):
        ds = _DISPLAY_SERVICE_BY_TAG.get(raw_display.strip())
        if ds is not None and (not svc or ds.adapter == svc):
            return ds.catalog
    if svc == "ATVP":
        label = entry.get("label")
        if isinstance(label, str) and _PURCHASED_LABEL_RE.search(label):
            return "itunes"
    return DEFAULT_CATALOGS.get(svc, "")


def display_service_for(service: str, result: Mapping[str, Any]) -> DisplayService | None:
    return CATALOG_DISPLAY_SERVICES.get((service, search_result_catalog(service, result)))


def display_service_for_entry(entry: Mapping[str, Any], *, service: str | None = None) -> DisplayService | None:
    svc = _adapter_of(entry, service)
    if not svc:
        raw_display = entry.get("display_service")
        if isinstance(raw_display, str):
            return _DISPLAY_SERVICE_BY_TAG.get(raw_display.strip())
        return None
    return CATALOG_DISPLAY_SERVICES.get((svc, catalog_of(entry, service=svc)))


def display_tag(entry: Mapping[str, Any], *, service: str | None = None) -> str:
    ds = display_service_for_entry(entry, service=service)
    if ds is not None:
        return ds.tag
    raw_display = entry.get("display_service")
    if isinstance(raw_display, str) and raw_display.strip():
        return raw_display.strip()
    return _adapter_of(entry, service)


def display_services_for_adapter(adapter: str) -> tuple[DisplayService, ...]:
    return tuple(ds for ds in CATALOG_DISPLAY_SERVICES.values() if ds.adapter == adapter)


def offer_catalog(service: str, display: DisplayService | None) -> str:
    return display.catalog if display else DEFAULT_CATALOGS.get(service, "")


def catalog_service_options(service: str, catalog: str | None) -> dict[str, str]:
    if catalog is None:
        return {}
    if not isinstance(catalog, str) or (
        catalog != DEFAULT_CATALOGS.get(service) and (service, catalog) not in CATALOG_DISPLAY_SERVICES
    ):
        raise ValueError("Invalid catalog for this service")
    return {"--catalog": catalog}


def partition_search_results(
    service: str, results: Sequence[Mapping[str, Any]]
) -> list[tuple[DisplayService | None, list[dict[str, Any]]]]:
    buckets: dict[DisplayService | None, list[dict[str, Any]]] = {}
    for result in results:
        if isinstance(result, Mapping):
            buckets.setdefault(display_service_for(service, result), []).append(dict(result))
    return [(ds, buckets[ds]) for ds in (None, *display_services_for_adapter(service)) if ds in buckets]


def display_fields(
    entry: Mapping[str, Any],
    *,
    service: str | None = None,
    include_catalog: bool = False,
    include_name: bool = False,
) -> dict[str, str]:
    ds = display_service_for_entry(entry, service=service)
    fields: dict[str, str] = {}
    if ds is not None:
        fields["display_service"] = ds.tag
        if include_name:
            fields["name"] = ds.name
    if include_catalog:
        catalog = catalog_of(entry, service=service)
        if catalog:
            fields["catalog"] = catalog
    return fields


def display_key(entry: Mapping[str, Any], *, service: str | None = None) -> tuple[str, str]:
    svc = _adapter_of(entry, service)
    ds = display_service_for_entry(entry, service=svc)
    if ds is not None:
        return svc, ds.tag
    raw_display = entry.get("display_service")
    if isinstance(raw_display, str) and raw_display.strip() and raw_display.strip() != svc:
        return svc, raw_display.strip()
    return svc, ""


def display_sort_key(
    service: str,
    display_service: str | None,
    priority: Sequence[str] = (),
) -> tuple[int, str, bool]:
    svc = service.strip() if isinstance(service, str) else ""
    override = display_service.strip() if isinstance(display_service, str) else ""
    try:
        rank = priority.index(svc)
    except ValueError:
        rank = len(priority)
    return (rank, svc, bool(override and override != svc))
