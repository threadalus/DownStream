"""Root pytest isolation so local developer configs never leak into unit tests."""

from __future__ import annotations

from pathlib import Path

import pytest

import downstream.downloader.core.config as _core_config
from downstream.downloader.core.update_checker import UpdateChecker
from downstream.migration import legacy_engine_config_path as _real_legacy_engine_config_path


def _isolated_legacy_engine_config_path(explicit_dir: Path | None = None) -> Path | None:
    if explicit_dir is None:
        return None
    return _real_legacy_engine_config_path(explicit_dir)


# Prevent developer-local user config files from leaking into unit tests
# (both at import time and on in-process reload/restart).
_core_config.POSSIBLE_CONFIG_PATHS = ()
_core_config.legacy_engine_config_path = _isolated_legacy_engine_config_path
if _core_config.config_path is not None:
    _core_config.config_path = None
    _core_config.config = _core_config.Config()


@pytest.fixture(autouse=True)
def no_update_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the release lookup of the health route and web update watcher off the network."""

    monkeypatch.setenv("DOWNSTREAM_NO_UPDATE_CHECK", "1")
    monkeypatch.setattr(UpdateChecker, "check_for_updates_sync", lambda *args, **kwargs: None)
