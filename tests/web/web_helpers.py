"""Load the web app and sync against the same temporary data directory."""

import importlib
from pathlib import Path
from types import ModuleType

import pytest


def _reload_web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setenv("DOWNSTREAM_DATA", str(tmp_path))
    import downstream.web.sync
    import downstream.web.web

    importlib.reload(downstream.web.sync)
    return importlib.reload(downstream.web.web)
