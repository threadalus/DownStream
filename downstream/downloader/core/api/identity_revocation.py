"""Block persisted identity cache for API keys the server has revoked."""

from __future__ import annotations

import threading
from collections.abc import Iterable
from pathlib import Path


class RevokedIdentityWrites:
    """Refuse disk writes under ``_identity/<namespace>/`` for revoked API keys."""

    _lock = threading.Lock()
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
    def blocks_path(cls, path: Path) -> bool:
        namespace = cls.namespace_for_path(path)
        if namespace is None:
            return False
        with cls._lock:
            return namespace in cls._blocked_namespaces

    @classmethod
    def clear_blocked(cls) -> None:
        """Testing only: forget every blocked identity namespace."""
        with cls._lock:
            cls._blocked_namespaces.clear()
