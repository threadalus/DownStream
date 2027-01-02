from __future__ import annotations

import json
import time
from pathlib import Path

import requests


class UpdateChecker:
    """Check GitHub releases for a newer DownStream version, with rate limiting and a cache."""

    REPO_URL = "https://api.github.com/repos/threadalus/DownStream/releases/latest"
    TIMEOUT = 5
    DEFAULT_CHECK_INTERVAL = 24 * 60 * 60

    @classmethod
    def get_cache_file(cls) -> Path:
        """Get the path to the update check cache file."""
        from downstream.downloader.core.config import config

        return config.directories.cache / "update_check.json"

    @classmethod
    def load_cache_data(cls) -> dict:
        """Load cache data from file, or an empty dict if loading fails."""
        cache_file = cls.get_cache_file()

        if not cache_file.exists():
            return {}

        try:
            with open(cache_file) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}

    @staticmethod
    def is_valid_version(version: str) -> bool:
        """True if version is a dotted numeric version string."""
        if not version or not isinstance(version, str):
            return False

        try:
            parts = version.split(".")
            if len(parts) < 2:
                return False

            for part in parts:
                int(part)

            return True
        except (ValueError, AttributeError):
            return False

    @classmethod
    def fetch_latest_version(cls) -> str | None:
        """Fetch the latest version from GitHub API, or None on failure."""
        try:
            response = requests.get(cls.REPO_URL, timeout=cls.TIMEOUT)

            if response.status_code != 200:
                return None

            data = response.json()
            latest_version = data.get("tag_name", "").lstrip("v")

            return latest_version if cls.is_valid_version(latest_version) else None

        except Exception:
            return None

    @classmethod
    def should_check_for_updates(cls, check_interval: int = DEFAULT_CHECK_INTERVAL) -> bool:
        """True when enough time has passed since the last update check."""
        cache_data = cls.load_cache_data()

        if not cache_data:
            return True

        last_check = cache_data.get("last_check", 0)
        current_time = time.time()

        return (current_time - last_check) >= check_interval

    @classmethod
    def update_cache(cls, latest_version: str | None = None, current_version: str | None = None) -> None:
        """Write the current timestamp and version info to the cache file."""
        cache_file = cls.get_cache_file()

        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)

            cache_data = {
                "last_check": time.time(),
                "latest_version": latest_version,
                "current_version": current_version,
            }

            with open(cache_file, "w") as f:
                json.dump(cache_data, f, indent=2)

        # json.dump signals encode failures as TypeError/ValueError, not a json-specific class
        except (OSError, TypeError, ValueError):
            pass

    @staticmethod
    def compare_versions(current: str, latest: str) -> bool:
        """True if latest is a newer dotted version than current."""
        if not UpdateChecker.is_valid_version(current) or not UpdateChecker.is_valid_version(latest):
            return False

        try:
            current_parts = [int(x) for x in current.split(".")]
            latest_parts = [int(x) for x in latest.split(".")]

            max_length = max(len(current_parts), len(latest_parts))
            current_parts.extend([0] * (max_length - len(current_parts)))
            latest_parts.extend([0] * (max_length - len(latest_parts)))

            for current_part, latest_part in zip(current_parts, latest_parts, strict=True):
                if latest_part > current_part:
                    return True
                elif latest_part < current_part:
                    return False

            return False
        except (ValueError, AttributeError):
            return False

    @classmethod
    def get_cached_update_info(cls, current_version: str) -> str | None:
        """Return a cached newer version for current_version, or None."""
        cache_data = cls.load_cache_data()

        if not cache_data:
            return None

        cached_current = cache_data.get("current_version")
        cached_latest = cache_data.get("latest_version")

        if cached_current == current_version and cached_latest:
            if cls.compare_versions(current_version, cached_latest):
                return cached_latest

        return None

    @classmethod
    def check_for_updates_sync(cls, current_version: str, check_interval: int | None = None) -> str | None:
        """Return a newer version if one is available, using the cache when the check interval has not elapsed."""
        if not cls.is_valid_version(current_version):
            return None

        if check_interval is None:
            from downstream.downloader.core.config import config

            check_interval = config.update_check_interval * 60 * 60

        if not cls.should_check_for_updates(check_interval):
            return cls.get_cached_update_info(current_version)

        latest_version = cls.fetch_latest_version()
        cls.update_cache(latest_version, current_version)
        if latest_version and cls.compare_versions(current_version, latest_version):
            return latest_version

        return None
