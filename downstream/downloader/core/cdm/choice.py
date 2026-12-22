"""Which device and DRM system a ``cdm`` config entry gives a service. Config in, answer out: nothing loads here."""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from downstream.downloader.core import plugins
from downstream.downloader.core.utils.collections import ci_get
from downstream.downloader.core.utils.tag_rules import OPS, ORDERING

log = logging.getLogger("cdm")

SYSTEMS = ("widevine", "playready")
SYSTEM_NAMES = {"wv": "widevine", "widevine": "widevine", "pr": "playready", "playready": "playready"}


def drm_system(name: Any) -> str | None:
    """``widevine`` or ``playready`` for either name or its short form in any case, or a DRM plugin id; else None."""
    if not isinstance(name, str):
        return None
    return SYSTEM_NAMES.get(name.lower()) or (name.lower() if plugins.get(name.lower()) else None)


@dataclass(frozen=True)
class CdmChoice:
    """The device an entry gives, its DRM system config keys in order, and whether it names a device for both.

    ``clients`` holds the client kinds of the entry in lower case: its keys that name a device and no DRM system,
    quality or ``default``, plus any client kinds of ``cdm.default`` when a non-system per-service entry has no
    ``default`` of its own. An entry with DRM system keys has none.
    """

    device: Any
    systems: tuple[str, ...]
    both: bool
    clients: tuple[str, ...] = ()

    @property
    def system(self) -> str | None:
        """The DRM system the entry settles by its keys alone: the only one it names."""
        return self.systems[0] if len(self.systems) == 1 else None

    @property
    def name(self) -> str | None:
        """The device as a device name; None when the entry gives none or an inline mapping."""
        return self.device if isinstance(self.device, str) and self.device else None


def service_clients(cdm: dict[str, Any], service: str, credentials: dict[str, Any]) -> tuple[str, ...]:
    """The client kinds of the ``cdm`` entry of ``service`` (including ``cdm.default`` fallback kinds when it has no
    own ``default``), without the profile names of its ``credentials`` entry."""
    profiles = ci_get(credentials, service)
    own = {str(profile).lower() for profile in profiles} if isinstance(profiles, dict) else set()
    return tuple(kind for kind in choose_cdm(cdm, service).clients if kind not in own)


def reported_client(service: Any) -> str | None:
    """``service.cdm_client`` when it is one of ``service.cdm_clients``, else None: a profile or quality key is no kind.

    A quality key, or a kind outside a non-empty ``cdm_clients``, gets one warning per service instance in its ``log``.
    """
    kind = getattr(service, "cdm_client", None)
    if not isinstance(kind, str):
        return None
    kinds = getattr(service, "cdm_clients", ())
    if kind.lower() in kinds:
        return kind.lower()
    quality, warned = is_quality_key(kind), getattr(service, "_warned_cdm_clients", frozenset[str]())
    if (kinds or quality) and kind.lower() not in warned:
        service._warned_cdm_clients = warned | {kind.lower()}
        logger = getattr(service, "log", None) or log
        why = "is a quality key in a cdm entry, not" if quality else "its cdm entry does not list as"
        logger.warning(f"{logger.name} reports CDM client {kind}, which {why} a client kind")
    return None


def is_quality_key(key: Any) -> bool:
    """True for a quality key of a ``cdm`` entry: a height, or a key that starts with ``>=``, ``<=``, ``>`` or ``<``."""
    return isinstance(key, str) and (key.startswith(ORDERING) or key.isdigit())


def quality_key(entry: dict[Any, Any], quality: int) -> str | None:
    """The quality key of a ``cdm`` entry that covers the height ``quality``; None for no match or an empty value.

    An exact height goes first, then ``>=`` and ``>`` from the highest, then ``<=`` and ``<`` from the lowest.
    Raises a ValueError when a quality key holds no whole number.
    """
    ranks: dict[str, tuple[int, int]] = {}
    for key in entry:
        if is_quality_key(key):
            sign = next((sign for sign in ORDERING if key.startswith(sign)), "")
            height = int(key[len(sign) :])
            if OPS[sign or "=="](quality, height):
                ranks[key] = (1, -height) if ">" in sign else (2, height) if sign else (0, height)
    found = min(ranks, key=ranks.__getitem__, default=None)
    return found if found and entry[found] else None


def _entry_clients(entry: dict[Any, Any]) -> tuple[str, ...]:
    """Client kinds declared by ``entry``, recursing into quality tiers and ignoring DRM systems and defaults."""
    lower = {str(key).lower(): value for key, value in entry.items()}
    has_systems = any(key in SYSTEMS or plugins.get(key) for key in lower)
    found: list[str] = []
    for k, v in lower.items():
        if not v or k == "default":
            continue
        if is_quality_key(k):
            if isinstance(v, dict):
                found.extend(_entry_clients(v))
        elif not has_systems:
            found.append(k)
    return tuple(dict.fromkeys(found))


def _at_quality(entry: Any, quality: int | None) -> Any:
    if quality and isinstance(entry, dict) and (key := quality_key(entry, quality)):
        return entry[key]
    return entry


def _device_name(value: Any) -> Any:
    return None if isinstance(value, dict) else value


def _choose_entry(
    entry: Any,
    profile: str | None,
    drm: str | None,
    view: Literal["load", "licence", "stub"],
    client: str | None,
) -> CdmChoice:
    if not isinstance(entry, dict):
        return CdmChoice(entry, (), False)

    lower = {str(key).lower(): value for key, value in entry.items()}
    systems = tuple(key for key in lower if key in SYSTEMS or plugins.get(key))
    both = set(SYSTEMS) <= {key for key, value in lower.items() if value}
    clients = _entry_clients(entry)
    by_client = (
        lower.get(client.lower()) if isinstance(client, str) and not systems and not is_quality_key(client) else None
    )
    if view == "licence":
        device = (
            _device_name(lower.get(drm) if drm in systems else None)
            or _device_name(by_client)
            or _device_name(lower.get("default"))
        )
    elif view == "stub" and systems:
        device = next(filter(None, (lower[system] for system in systems)), None)
    elif view == "stub":
        device = entry.get("default") or next(iter(entry.values()), None)
    elif systems:
        device = _device_name(lower.get(drm_system(drm) or systems[0])) or _device_name(lower.get("playready"))
    else:
        device = _device_name(entry.get(profile)) or _device_name(by_client) or _device_name(entry.get("default"))
    return CdmChoice(device, systems, both, clients)


def choose_cdm(
    cdm: dict[str, Any],
    service: str,
    profile: str | None = None,
    drm: str | None = None,
    *,
    entry: Any = None,
    view: Literal["load", "licence", "stub"] = "load",
    client: str | None = None,
    quality: int | None = None,
) -> CdmChoice:
    """The choice the ``cdm`` mapping makes for ``service`` and the named ``drm`` system, else the first one it lists.

    ``licence`` and ``stub`` read no ``cdm.default`` for a service with no entry, and ``licence`` none for an entry
    that names a DRM system. ``licence`` never gives the other system's device, only the entry's ``default``.
    ``stub`` ignores ``drm``, the profile and ``client``. ``client``, the kind the service reports in ``cdm_client``,
    keys an entry with no DRM system keys after the profile.
    """
    shared = ci_get(cdm, "default")
    if entry is None:
        entry = ci_get(cdm, service) if service else None
        if not entry and view == "load":
            entry = shared
    from_default = entry is shared

    entry = _at_quality(entry, quality)
    choice = _choose_entry(entry, profile, drm, view, client)
    if not isinstance(entry, dict) or view == "stub" or choice.systems or from_default or not shared:
        return choice

    own_default = _device_name(entry.get("default") if view == "load" else ci_get(entry, "default"))
    if own_default:
        return choice

    if choice.device:
        shared_entry = shared
        with suppress(ValueError):
            shared_entry = _at_quality(shared, quality)
        extra = _entry_clients(shared_entry) if isinstance(shared_entry, dict) else ()
        return CdmChoice(choice.device, choice.systems, choice.both, tuple(dict.fromkeys((*choice.clients, *extra))))

    fallback = _choose_entry(_at_quality(shared, quality), profile, drm, view, client)
    clients = tuple(dict.fromkeys((*choice.clients, *fallback.clients)))
    return CdmChoice(fallback.device, fallback.systems, fallback.both, clients)
