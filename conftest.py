"""Repository-root pytest setup: isolate tests from user-local downstream config."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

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


@contextmanager
def _loader_state() -> Iterator[None]:
    """Keep one fixture scope's reloads local, without evicting ordinary lazy imports."""
    import downstream.services as providers
    from downstream.downloader.core import services

    registries = (
        services.SERVICES,
        services.SHADOWED,
        services.MODULES,
        services.ALIASES,
        services.LOAD_ERRORS,
        services.LOADED_COMMITS,
        services.PENDING,
        services.PENDING_SINCE,
        services.DIRTY_REPOS,
    )
    saved = [(registry, registry.copy()) for registry in registries]
    logged = services.SUMMARY_LOGGED
    reload_services = services.reload_services
    load = services.import_module_by_path
    tags: set[str] = set()
    helpers: set[str] = set()
    packages = {}
    modules = {}

    def remember(wanted):
        if wanted and not tags:
            # Only a reload or an external override needs a snapshot of the import cache.
            packages.update(vars(providers))
            modules.update(sys.modules.copy())
        tags.update(wanted)

    def reload(tags):
        wanted = tuple(tags)
        remember({tag for tag in wanted if tag and not tag.startswith("_")})
        return reload_services(wanted)

    def import_service(path, *, service=False):
        if not service or path.parent.parent == services.config.directories.builtin_services:
            return load(path, service=service)
        remember({path.parent.stem})
        # The loader temporarily adds this directory to sys.path. Only take ownership
        # of siblings imported from there while the override was executing, even on failure.
        root = path.resolve().parent.parent
        before = sys.modules.copy()
        try:
            return load(path, service=service)
        finally:
            for name, module in sys.modules.copy().items():
                if module is not before.get(name):
                    source = getattr(module, "__file__", None)
                    if source and Path(source).is_relative_to(root):
                        helpers.add(name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(services, "reload_services", reload)
        patch.setattr(services, "import_module_by_path", import_service)
        yield

    # A failed import, a missing tag or a deferred refresh can change only the registries.
    services.SUMMARY_LOGGED = logged
    for registry, before in saved:
        if isinstance(registry, list):
            registry[:] = before
        else:
            registry.clear()
            registry.update(before)

    if not tags:
        return
    roots = tags | {f"downstream.services.{tag}" for tag in tags}
    prefixes = tuple(f"{name}." for name in roots)
    for name in modules.keys() | sys.modules.copy().keys():
        if name in helpers or name in roots or name.startswith(prefixes):
            if name in modules:
                sys.modules[name] = modules[name]
            else:
                sys.modules.pop(name, None)
    for tag in tags:
        if tag in packages:
            setattr(providers, tag, packages[tag])
        else:
            vars(providers).pop(tag, None)


@pytest.fixture(scope="module", autouse=True)
def _isolate_module_reloads() -> Iterator[None]:
    with _loader_state():
        yield


@pytest.fixture(autouse=True)
def _isolate_service_reloads() -> Iterator[None]:
    with _loader_state():
        yield
