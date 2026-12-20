"""Repository-root pytest setup: isolate tests from user-local downstream config."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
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
def _loader_state(reload_services, load) -> Iterator[None]:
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
    missing = object()
    packages = {}
    modules = {}
    roots = set()
    helpers = {}

    def remember(wanted):
        # Snapshot each tag just before its first swap. Other providers may have
        # been imported normally since the previous reload in this scope.
        fresh = wanted - packages.keys()
        if not fresh:
            return
        for tag in fresh:
            packages[tag] = vars(providers).get(tag, missing)
        names = fresh | {f"downstream.services.{tag}" for tag in fresh}
        prefixes = tuple(f"{name}." for name in names)
        for name, module in sys.modules.copy().items():
            if name in names or name.startswith(prefixes):
                modules[name] = module
        roots.update(names)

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
                if module is before.get(name):
                    continue
                source = getattr(module, "__file__", None)
                # Namespace packages have search locations but no source file.
                paths = (source,) if source else getattr(module, "__path__", ())
                if any(Path(location).is_relative_to(root) for location in paths):
                    if name not in helpers and name in before:
                        modules.setdefault(name, before[name])
                    helpers[name] = module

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

    if not roots:
        return
    prefixes = tuple(f"{name}." for name in roots)
    for name, module in helpers.items():
        if sys.modules.get(name) is module:
            del sys.modules[name]
        # An existing namespace can outlive an override that imported a new leaf.
        parent, _, child = name.rpartition(".")
        package = sys.modules.get(parent)
        if package is not None and vars(package).get(child) is module:
            delattr(package, child)
    for name in sys.modules.copy():
        if name in roots or name.startswith(prefixes):
            sys.modules.pop(name, None)
    sys.modules.update(modules)
    for tag, package in packages.items():
        if package is missing:
            vars(providers).pop(tag, None)
        else:
            setattr(providers, tag, package)


@pytest.fixture(scope="module", autouse=True)
def _isolate_module_reloads():
    from downstream.downloader.core import services

    # Each scope calls the real loader directly. Chaining wrappers would also
    # record a test's reload in the enclosing fixture and undo later lazy imports.
    isolate = partial(_loader_state, services.reload_services, services.import_module_by_path)
    with isolate():
        yield isolate


@pytest.fixture(scope="class", autouse=True)
def _isolate_class_reloads(_isolate_module_reloads) -> Iterator[None]:
    with _isolate_module_reloads():
        yield


@pytest.fixture(autouse=True)
def _isolate_service_reloads(_isolate_module_reloads) -> Iterator[None]:
    with _isolate_module_reloads():
        yield
