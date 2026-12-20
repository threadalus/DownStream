"""Repository-root pytest setup: isolate tests from user-local downstream config."""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest


def _isolate_downstream_services() -> None:
    """Reset user-local downstream.yaml service directories to built-in services before discovery."""
    from downstream.downloader.core.config import config as downstream_config

    downstream_config.directories.services = [downstream_config.directories.builtin_services]


# Run at import time so subdir conftests cannot trigger service_repo refreshes on user clones
# before pytest invokes pytest_configure.
_isolate_downstream_services()


def pytest_configure(config: pytest.Config) -> None:
    """Keep user-local downstream.yaml service directories out of collection."""
    del config
    _isolate_downstream_services()


@pytest.fixture(autouse=True)
def _isolate_service_reloads() -> Iterator[None]:
    """Keep real reloads local to one test, including reloads outside tests/services."""
    import downstream.services as providers
    from downstream.downloader.core import services

    packages = vars(providers).copy()
    modules = sys.modules.copy()
    registries = (
        services.SERVICES,
        services.SHADOWED,
        services.MODULES,
        services.ALIASES,
        services.LOAD_ERRORS,
        services.LOADED_COMMITS,
        services.PENDING,
        services.PENDING_SINCE,
    )
    saved = [(registry, registry.copy()) for registry in registries]
    yield

    # Collection bound classes from the old packages. Restore their helpers too, so
    # imports and patches by name reach those same objects after a reload.
    changed = {
        tag
        for tag in packages.keys() | vars(providers).keys()
        if not tag.startswith("_") and packages.get(tag) is not vars(providers).get(tag)
    }
    if not changed:
        return
    roots = changed | {f"downstream.services.{tag}" for tag in changed}
    prefixes = tuple(f"{name}." for name in roots)
    for name in sys.modules.copy():
        if name in roots or name.startswith(prefixes):
            del sys.modules[name]
    sys.modules.update({name: module for name, module in modules.items() if name in roots or name.startswith(prefixes)})
    for tag in changed:
        if tag in packages:
            setattr(providers, tag, packages[tag])
        else:
            delattr(providers, tag)
    # Other modules hold references to the loader's containers.
    for registry, before in saved:
        if isinstance(registry, list):
            registry[:] = before
        else:
            registry.clear()
            registry.update(before)
