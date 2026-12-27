"""Block persisted identity cache for API keys the server has revoked."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from pathlib import Path


class RevokedIdentityWrites:
    """Refuse disk writes under ``_identity/<namespace>/`` for revoked API keys.

    One lock covers revocation updates, identity-cache publication, and eviction so a
    writer cannot pass a check and publish after cleanup has finished.
    """

    _lock = threading.RLock()
    _blocked_namespaces: set[str] = set()

    @classmethod
    def revoke_keys(cls, api_keys: Iterable[str]) -> None:
        from downstream.downloader.core.api.request_cache import key_namespace

        with cls._lock:
            for api_key in api_keys:
                cls._blocked_namespaces.add(key_namespace(api_key))

    @classmethod
    def admit_keys(cls, api_keys: Iterable[str]) -> None:
        from downstream.downloader.core.api.request_cache import key_namespace

        with cls._lock:
            for api_key in api_keys:
                cls._blocked_namespaces.discard(key_namespace(api_key))

    @classmethod
    def namespace_for_path(cls, path: Path) -> str | None:
        for index, part in enumerate(path.parts):
            if part == "_identity" and index + 1 < len(path.parts):
                return path.parts[index + 1]
        return None

    @classmethod
    def publish_cache_file(cls, path: Path, write: Callable[[], None]) -> None:
        """Publish a cache file, refusing identity paths for revoked API keys under ``_lock``."""
        namespace = cls.namespace_for_path(path)
        if namespace is None:
            write()
            return
        with cls._lock:
            if namespace in cls._blocked_namespaces:
                return
            write()

    @classmethod
    def while_identity_locked(cls, action: Callable[[], None]) -> None:
        """Run ``action`` with the same lock that guards identity-cache publication."""
        with cls._lock:
            action()

    @classmethod
    def clear_blocked(cls) -> None:
        """Testing only: forget every blocked identity namespace."""
        with cls._lock:
            cls._blocked_namespaces.clear()
