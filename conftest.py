"""Repository-root pytest setup: isolate tests from user-local downstream config."""

from __future__ import annotations

import atexit
import importlib
import os
import sys
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from downstream.migration import LEGACY_ENV_ALIASES
from tools.ci import suite_lock

_MISSING = object()
_LIST_REGISTRIES = ("SERVICES", "SHADOWED", "LOAD_ERRORS", "DIRTY_REPOS")
_DICT_REGISTRIES = ("MODULES", "ALIASES", "PENDING_SINCE", "LOADED_COMMITS")
_SET_REGISTRIES = ("PENDING", "FOLDER_ERROR_RETRIES")

# Importing the downloader binds its data and config folders, by default this user's real ones: every test process
# (each xdist worker too) gets temporary ones instead, also passed on to the processes the tests start. A temp or
# downloads folder exported in the shell would still win inside them, and a legacy alias would outlive the reset.
for _name in ("DOWNSTREAM_DATA_DIR", "DOWNSTREAM_CONFIG_DIR", "DOWNSTREAM_TEMP_DIR", "DOWNSTREAM_DOWNLOADS"):
    for _alias in (_name, *LEGACY_ENV_ALIASES[_name]):
        os.environ.pop(_alias, None)
USER_DIRS = tempfile.TemporaryDirectory(prefix="downstream-tests-")
atexit.register(USER_DIRS.cleanup)  # removed when the run ends, without the ResourceWarning of an implicit cleanup
os.environ["DOWNSTREAM_DATA_DIR"] = os.path.join(USER_DIRS.name, "data")
os.environ["DOWNSTREAM_CONFIG_DIR"] = os.path.join(USER_DIRS.name, "config")


def _isolate_downstream_services() -> None:
    """Reset user-local downstream.yaml service directories to built-in services before discovery."""
    from downstream.downloader.core.config import config as downstream_config

    downstream_config.directories.services = [downstream_config.directories.builtin_services]


# Run at import time so subdir conftests cannot trigger service_repo refreshes on user clones
# before pytest invokes pytest_configure.
_isolate_downstream_services()


def _drop_workers_for_one_file(config: pytest.Config) -> None:
    """Run one file in this process: --dist loadfile gives it to one worker, so starting workers only adds time."""
    option = config.option
    if getattr(option, "dist", None) != "loadfile" or not option.numprocesses:
        return
    files = {config.invocation_params.dir / arg.split("::", 1)[0] for arg in config.args}
    if len(files) == 1 and files.pop().is_file():
        option.numprocesses = 0  # xdist, which runs pytest_cmdline_main next, then starts no workers


@pytest.hookimpl(tryfirst=True)  # before xdist counts workers, so a queued run counts the memory free after waiting
def pytest_cmdline_main(config: pytest.Config) -> None:
    suite_lock.lock_suite(config)
    _drop_workers_for_one_file(config)


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    return suite_lock.worker_count()  # tests/web/beta sizes its browsers itself


def pytest_configure(config: pytest.Config) -> None:
    """Keep user-local downstream.yaml service directories out of collection."""
    del config
    _isolate_downstream_services()


def _matches_tag(module_name: str, tag: str) -> bool:
    return (
        module_name == tag
        or module_name.startswith(f"{tag}.")
        or module_name == f"downstream.services.{tag}"
        or module_name.startswith(f"downstream.services.{tag}.")
    )


def _module_under(module: object, root_resolved: Path, root_lexical: Path) -> bool:
    paths: list[str] = []
    module_file = getattr(module, "__file__", None)
    if isinstance(module_file, str):
        paths.append(module_file)
    module_path = getattr(module, "__path__", None)
    if module_path is not None:
        paths.extend(str(entry) for entry in module_path)
    for raw in paths:
        try:
            lexical = Path(os.path.abspath(raw))
            if lexical.is_relative_to(root_lexical) or lexical.is_relative_to(root_resolved):
                return True
            if Path(raw).resolve().is_relative_to(root_resolved):
                return True
        except OSError:
            continue
    return False


@pytest.fixture(autouse=True)
def _isolate_service_reloads() -> Iterator[None]:
    """Restore service modules, override helpers, and loader registries changed during a test."""
    import downstream.services as services_pkg
    from downstream.downloader.core import binaries, services, utilities
    from downstream.downloader.core.config import config as downstream_config

    saved_lists = {name: list(getattr(services, name)) for name in _LIST_REGISTRIES}
    saved_dicts = {name: dict(getattr(services, name)) for name in _DICT_REGISTRIES}
    saved_sets = {name: set(getattr(services, name)) for name in _SET_REGISTRIES}
    saved_summary_logged = services.SUMMARY_LOGGED
    saved_services_dirs = list(downstream_config.directories.services)
    binaries_map: dict[str, Any] = binaries.__dict__["__binaries"]
    registered_binaries: dict[str, Any] = binaries._registered_binaries
    saved_binaries = dict(binaries_map)
    saved_registered_binaries = dict(registered_binaries)

    reloaded_tags: set[str] = set()
    saved_modules: dict[str, Any] = {}
    saved_service_attrs: dict[str, Any] = {}
    saved_parent_attrs: dict[tuple[ModuleType, str], Any] = {}

    def snapshot_tag(tag: str) -> None:
        if not tag or tag.startswith("_"):
            return
        with services.RELOAD_LOCK:
            if tag in reloaded_tags:
                return
            reloaded_tags.add(tag)
            for name, mod in list(sys.modules.items()):
                if _matches_tag(name, tag):
                    saved_modules.setdefault(name, mod)
            if tag not in saved_service_attrs:
                saved_service_attrs[tag] = getattr(services_pkg, tag, _MISSING)

    orig_reload = services.reload_services
    orig_services_import = services.import_module_by_path
    orig_utilities_import = utilities.import_module_by_path
    package_dir = downstream_config.directories.package_dir.resolve()

    def wrapped_reload(tags: Iterable[str], *args: Any, **kwargs: Any) -> list[str]:
        tag_list = list(tags)
        with services.RELOAD_LOCK:
            for tag in tag_list:
                snapshot_tag(tag)
            return orig_reload(tag_list, *args, **kwargs)

    def wrap_import(orig: Any) -> Any:
        def wrapped(path: Path, *, service: bool = False) -> ModuleType:
            override_root_resolved: Path | None = None
            override_root_lexical: Path | None = None
            before_modules: dict[str, Any] | None = None
            before_module_dicts: dict[int, dict[str, Any]] | None = None
            if isinstance(path, Path) and path.exists():
                resolved = path.resolve()
                if service and resolved.name == "__init__.py" and not resolved.is_relative_to(package_dir):
                    snapshot_tag(path.parent.stem)
                    override_root_resolved = resolved.parent.parent
                    override_root_lexical = Path(os.path.abspath(path)).parent.parent
                    before_modules = dict(sys.modules)
                    before_module_dicts = {
                        id(mod): dict(mod.__dict__) for mod in before_modules.values() if isinstance(mod, ModuleType)
                    }
            try:
                return orig(path, service=service)
            finally:
                if (
                    override_root_resolved is not None
                    and override_root_lexical is not None
                    and before_modules is not None
                    and before_module_dicts is not None
                ):

                    def record_parent_attr(module_name: str) -> None:
                        if "." not in module_name:
                            return
                        parent_name, attr = module_name.rsplit(".", 1)
                        parent = before_modules.get(parent_name) or sys.modules.get(parent_name)
                        if isinstance(parent, ModuleType):
                            key = (parent, attr)
                            if key not in saved_parent_attrs:
                                prior_dict = before_module_dicts.get(id(parent))
                                saved_parent_attrs[key] = (
                                    prior_dict.get(attr, _MISSING) if prior_dict is not None else _MISSING
                                )

                    for name, mod in list(sys.modules.items()):
                        if before_modules.get(name) is mod:
                            continue
                        if not _module_under(mod, override_root_resolved, override_root_lexical):
                            continue
                        saved_modules.setdefault(name, before_modules.get(name, _MISSING))
                        record_parent_attr(name)

                    for name, old_mod in before_modules.items():
                        if name not in sys.modules:
                            saved_modules.setdefault(name, old_mod)
                            record_parent_attr(name)

        return wrapped

    services.reload_services = wrapped_reload
    services.import_module_by_path = wrap_import(orig_services_import)
    utilities.import_module_by_path = wrap_import(orig_utilities_import)
    try:
        yield
    finally:
        services.reload_services = orig_reload
        services.import_module_by_path = orig_services_import
        utilities.import_module_by_path = orig_utilities_import

        if reloaded_tags:
            for name in list(sys.modules):
                if name not in saved_modules and any(_matches_tag(name, tag) for tag in reloaded_tags):
                    sys.modules.pop(name, None)

        for name, mod in saved_modules.items():
            if mod is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

        for tag, attr in saved_service_attrs.items():
            if attr is _MISSING:
                if hasattr(services_pkg, tag):
                    delattr(services_pkg, tag)
            else:
                setattr(services_pkg, tag, attr)

        for (parent, attr), val in saved_parent_attrs.items():
            if val is _MISSING:
                if hasattr(parent, attr):
                    delattr(parent, attr)
            else:
                setattr(parent, attr, val)

        if reloaded_tags or saved_modules:
            importlib.invalidate_caches()

        for name, values in saved_lists.items():
            getattr(services, name)[:] = values
        for name, values in saved_dicts.items():
            container = getattr(services, name)
            container.clear()
            container.update(values)
        for name, values in saved_sets.items():
            container = getattr(services, name)
            container.clear()
            container.update(values)
        added_binaries = (set(binaries_map) | set(registered_binaries)) - (
            set(saved_binaries) | set(saved_registered_binaries)
        )
        binaries_map.clear()
        binaries_map.update(saved_binaries)
        registered_binaries.clear()
        registered_binaries.update(saved_registered_binaries)
        for bin_name in added_binaries:
            binaries.__dict__.pop(bin_name, None)
        services.SUMMARY_LOGGED = saved_summary_logged
        downstream_config.directories.services = saved_services_dirs
