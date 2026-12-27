"""Pins hot-reload of services: re-import on change, drop on removal, and staged swaps for busy services."""

from __future__ import annotations

import asyncio
import errno
import importlib.util
import os
import py_compile
import shutil
import sys
import time
from pathlib import Path

import click
import pytest
import yaml

from downstream.downloader.core import services
from downstream.downloader.core.config import config

pytestmark = pytest.mark.unit


def write_service(root: Path, version: int) -> None:
    pkg = root / "FOO"
    pkg.mkdir(exist_ok=True)
    init = pkg / "__init__.py"
    init.write_text(f"class FOO:\n    VERSION = {version}\n    ALIASES = ('foo{version}',)\n")
    # the bytecode cache keys on mtime and size; same-second rewrites of equal length would reuse the stale .pyc
    os.utime(init, (time.time() + version, time.time() + version))


@pytest.fixture(autouse=True)
def isolate_registry(monkeypatch):
    monkeypatch.setattr(services, "DEFERRED_ACCOUNTS", None)
    for name in (
        "SERVICES",
        "MODULES",
        "SHADOWED",
        "ALIASES",
        "LOAD_ERRORS",
        "PENDING",
        "PENDING_SINCE",
        "LOADED_COMMITS",
    ):
        monkeypatch.setattr(services, name, getattr(services, name).copy())
    monkeypatch.setattr(services, "FOLDER_ERROR_RETRIES", set())


@pytest.fixture
def service_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "svc"
    root.mkdir()
    write_service(root, 1)
    monkeypatch.setattr(config.directories, "services", [str(root)])
    monkeypatch.setattr(services, "SERVICES", [])
    monkeypatch.setattr(services, "MODULES", {})
    monkeypatch.setattr(services, "ALIASES", {})
    monkeypatch.setattr(services, "LOAD_ERRORS", [])
    monkeypatch.setattr(services, "PENDING", set())
    assert services.reload_services(["FOO"]) == []
    assert services.MODULES["FOO"].VERSION == 1
    yield root
    services.reload_services(["FOO"])


def test_reload_picks_up_new_code_and_removal(service_dir: Path):
    write_service(service_dir, 2)
    assert services.reload_services(["FOO"]) == []
    assert services.MODULES["FOO"].VERSION == 2
    assert services.ALIASES["FOO"] == ("foo2",)
    assert services.Services.get_tag("foo2") == "FOO"

    shutil.rmtree(service_dir / "FOO")
    assert services.reload_services(["FOO"]) == []
    assert "FOO" not in services.MODULES
    assert "FOO" not in services.Services.get_tags()


def deny_stat(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if path == folder:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(folder))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)


def test_discovery_skips_an_unreadable_local_folder(service_dir, monkeypatch, caplog):
    builtin = config.directories.builtin_services
    config.directories.services = [service_dir, builtin]
    with monkeypatch.context() as patch:
        deny_stat(patch, service_dir)
        paths, _ = services.discover_services()

    assert paths and all(path.parent.parent == builtin for path in paths)
    [error] = caplog.messages
    assert service_dir.name in error and os.strerror(errno.EACCES) in error


def test_reload_preserves_services_when_folder_listing_is_denied(service_dir, monkeypatch):
    real_scandir = os.scandir

    def deny_listing(path):
        if Path(path) == service_dir:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return real_scandir(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", deny_listing)
        [failure] = services.reload_services(["FOO"])

    assert failure.startswith("FOO: ") and os.strerror(errno.EACCES) in failure
    assert services.Services.get_path("FOO") == service_dir / "FOO"
    assert services.MODULES["FOO"].VERSION == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read chmod 000 folders")
def test_discovery_skips_a_real_permission_denial(service_dir):
    from downstream.downloader.core import config as core_config_mod

    service_dir.chmod(0)
    try:
        candidate = core_config_mod.Config(directories={"services": [str(service_dir)]})
        with pytest.raises(ValueError, match="Permission denied"):
            core_config_mod.check_service_folders(candidate)
    finally:
        service_dir.chmod(0o755)


def test_reload_keeps_an_unreadable_service_ahead_of_its_fallback(service_dir, tmp_path, monkeypatch):
    other = tmp_path / "other"
    other.mkdir()
    write_service(other, 2)
    (other / "BAR").mkdir()
    (other / "BAR" / "__init__.py").write_text("class BAR: pass\n")
    config.directories.services = [service_dir, other]
    running = services.Services.load("FOO")
    monkeypatch.setattr(services, "SUMMARY_LOGGED", False)
    with monkeypatch.context() as patch:
        deny_stat(patch, service_dir)
        [failure] = services.reload_services(["FOO", "BAR"])
        assert failure.startswith("FOO: ") and os.strerror(errno.EACCES) in failure
        services.check_load_errors("FOO")
        assert services.Services.get_path("FOO") == service_dir / "FOO"
        assert services.Services.load("FOO") is running
        assert services.Services.get_tag("foo1") == "FOO"
        assert services.Services.load("BAR").__name__ == "BAR"
        shutil.rmtree(other / "BAR")
        assert services.reload_services(["BAR"]) == []

    shutil.rmtree(service_dir / "FOO")
    assert services.reload_services(["FOO"]) == []
    assert services.Services.load("FOO").VERSION == 2


def test_reload_uses_a_new_higher_priority_service_when_the_old_folder_is_unreadable(
    service_dir, tmp_path, monkeypatch
):
    preferred = tmp_path / "preferred"
    preferred.mkdir()
    config.directories.services = [preferred, service_dir]
    write_service(preferred, 2)

    with monkeypatch.context() as patch:
        deny_stat(patch, service_dir)
        assert services.reload_services(["FOO"]) == []
        assert services.Services.get_path("FOO") == preferred / "FOO"
        assert services.Services.load("FOO").VERSION == 2
        assert services.Services.get_tag("foo2") == "FOO"


def test_busy_service_is_staged_then_applied(service_dir: Path, monkeypatch: pytest.MonkeyPatch):
    write_service(service_dir, 2)
    monkeypatch.setattr(services, "repo_specs", lambda: ["example/repo"])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (service_dir, ["~FOO"]))

    repos = services.refresh_and_reload(busy={"FOO"})
    assert repos == [
        {
            "spec": "github.com/example/repo",
            "updated": True,
            "changes": ["~FOO"],
            "deferred": ["FOO"],
            "load_errors": [],
            "folder_errors": [],
        }
    ]
    assert services.MODULES["FOO"].VERSION == 1
    assert "FOO" in services.PENDING

    assert services.apply_pending(busy={"FOO"}) == []
    assert services.MODULES["FOO"].VERSION == 1

    assert services.apply_pending(busy=set()) == ["FOO"]
    assert services.MODULES["FOO"].VERSION == 2
    assert services.PENDING == set()


def test_apply_pending_does_not_report_a_folder_skip_as_applied(service_dir, monkeypatch):
    write_service(service_dir, 2)
    services.PENDING.add("FOO")
    with monkeypatch.context() as patch:
        deny_stat(patch, service_dir)
        assert services.apply_pending() == []
        assert services.MODULES["FOO"].VERSION == 1
        assert services.PENDING == {"FOO"}

    assert services.apply_pending() == ["FOO"]
    assert services.MODULES["FOO"].VERSION == 2
    assert not services.PENDING


def write_broken_service(root: Path, version: int) -> None:
    init = root / "FOO" / "__init__.py"
    init.write_text(f"raise ImportError('boom {version}')\n")
    os.utime(init, (time.time() + version, time.time() + version))


def test_apply_pending_never_reports_a_failed_reimport_as_applied(
    service_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed re-import keeps the old module serving, so the tag is not applied."""
    monkeypatch.setattr(services, "PENDING_SINCE", {})
    monkeypatch.setattr(services, "LOADED_COMMITS", {"FOO": "old-head"})
    monkeypatch.setattr(services, "head", lambda dest: "new-head")
    (service_dir / ".git").mkdir()

    write_broken_service(service_dir, 2)
    monkeypatch.setattr(services, "repo_specs", lambda: ["example/repo"])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (service_dir, ["~FOO"]))
    services.refresh_and_reload(busy={"FOO"})
    assert services.PENDING == {"FOO"}

    assert services.apply_pending(busy=set()) == []
    assert services.MODULES["FOO"].VERSION == 1
    assert services.LOAD_ERRORS and services.LOAD_ERRORS[0].startswith("FOO: ")
    # The commit must still name the code that is running, not the one that failed to import.
    assert services.LOADED_COMMITS["FOO"] == "old-head"

    write_service(service_dir, 3)
    services.PENDING.add("FOO")
    assert services.apply_pending(busy=set()) == ["FOO"]
    assert services.LOADED_COMMITS["FOO"] == "new-head"


def test_overdue_staged_service_applies_while_busy(service_dir: Path, monkeypatch: pytest.MonkeyPatch):
    write_service(service_dir, 2)
    monkeypatch.setattr(services, "repo_specs", lambda: ["example/repo"])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (service_dir, ["~FOO"]))
    monkeypatch.setattr(services, "staged_max_age", lambda: 60.0)

    services.refresh_and_reload(busy={"FOO"})
    assert services.apply_pending(busy={"FOO"}) == []
    assert services.MODULES["FOO"].VERSION == 1

    services.PENDING_SINCE["FOO"] -= 61
    assert services.apply_pending(busy={"FOO"}) == ["FOO"]
    assert services.MODULES["FOO"].VERSION == 2
    assert services.PENDING == set() and "FOO" not in services.PENDING_SINCE


def test_service_that_exits_on_import_fails_its_reload_only(service_dir: Path):
    """A service calling sys.exit at import time is a load error, not a stop of the process."""
    (service_dir / "FOO" / "__init__.py").write_text("import sys\nsys.exit(1)\n")
    os.utime(service_dir / "FOO" / "__init__.py", (time.time() + 9, time.time() + 9))
    services.reload_services(["FOO"])
    assert services.LOAD_ERRORS and services.LOAD_ERRORS[-1].startswith("FOO: failed to import - SystemExit")


def drained_restart(monkeypatch: pytest.MonkeyPatch) -> tuple[str, ...]:
    """Run Engine.system.reload() with no config file, jobs or sessions; returns the re-imported tags."""
    from downstream.downloader.core import config as config_module
    from downstream.downloader.core.api.download_manager import get_download_manager
    from downstream.downloader.core.api.session_store import get_session_store
    from downstream.downloader.core.engine import EmbeddedEngine

    monkeypatch.setattr(config_module, "get_config_path", lambda: None)
    monkeypatch.setattr(config_module, "config_load_error", None)
    monkeypatch.setattr(get_download_manager(), "list_jobs", lambda: [])
    monkeypatch.setattr(get_session_store(), "list", lambda: [])
    return asyncio.run(EmbeddedEngine().system.reload()).changed_services


def test_restart_without_config_logs_unavailable_service_folder(service_dir, monkeypatch, caplog):
    with monkeypatch.context() as patch:
        deny_stat(patch, service_dir)
        assert drained_restart(patch) == ()
    assert services.MODULES["FOO"].VERSION == 1
    assert caplog.text.count("DownStream could not read services folder") == 1
    assert os.strerror(errno.EACCES) in caplog.text


def test_restart_reimports_a_local_service_edited_in_place(service_dir: Path, monkeypatch: pytest.MonkeyPatch):
    write_service(service_dir, 2)  # same path, no repo HEAD: nothing but the edit itself changed
    # A reload's config check predicts the aliases the restart will load, not the ones running now.
    candidates = services.CandidateServiceMetadata([service_dir / "FOO" / "__init__.py"])
    assert candidates.get_tag("foo2") == "FOO"

    assert drained_restart(monkeypatch) == ("FOO",)
    assert services.MODULES["FOO"].VERSION == 2
    assert services.Services.get_tag("foo2") == "FOO"


def test_restart_retries_a_service_that_failed_to_import(service_dir: Path, monkeypatch: pytest.MonkeyPatch):
    services.MODULES.pop("FOO")
    services.ALIASES.pop("FOO")
    write_broken_service(service_dir, 2)
    assert services.ensure_loaded("FOO") is None
    write_service(service_dir, 3)
    assert services.ensure_loaded("FOO") is None  # the failure is kept until a reload

    assert drained_restart(monkeypatch) == ("FOO",)
    assert services.MODULES["FOO"].VERSION == 3
    assert services.LOAD_ERRORS == []


def test_restart_rereads_only_local_folders_and_failed_imports(
    service_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    builtin = config.directories.builtin_services
    monkeypatch.setitem(services.MODULES, "BUILTIN", object)
    monkeypatch.setitem(services.MODULES, "CLONED", object)
    services.LOAD_ERRORS.append("BROKEN: failed to import - ImportError: boom (__init__.py)")
    paths = {
        "FOO": service_dir / "FOO" / "__init__.py",
        "UNLOADED": service_dir / "UNLOADED" / "__init__.py",  # a lazy import reads the file as it is now
        "BUILTIN": Path(builtin) / "BUILTIN" / "__init__.py",
        "CLONED": tmp_path / "repos" / "repo" / "CLONED" / "__init__.py",  # a HEAD change reloads a clone
    }

    with monkeypatch.context() as m:  # undone before the fixture's teardown reload, which would clone the repo
        m.setattr(config.directories, "services", [str(service_dir), "https://example.invalid/repo.git", builtin])
        assert services.restart_reimports(paths) == {"FOO", "BROKEN"}


@pytest.mark.parametrize(
    "source",
    [
        "class FOO(:\n",  # a syntax error
        "raise ImportError('boom')\n",  # no class to read
        "class FOO:\n    ALIASES = tuple(a for a in ('foo2',))\n",  # aliases only known by running it
    ],
)
def test_reload_check_keeps_the_aliases_a_failed_reimport_keeps_running(service_dir: Path, source: str):
    """An edit whose aliases its source cannot prove may fail to import, leaving the old module and aliases live."""
    init = service_dir / "FOO" / "__init__.py"
    init.write_text(source)
    assert services.CandidateServiceMetadata([init]).get_tag("foo1") == "FOO"


def test_reload_check_reads_a_failed_service_from_its_source(service_dir: Path, tmp_path: Path):
    services.MODULES.pop("FOO")
    services.ALIASES.pop("FOO")
    write_broken_service(service_dir, 2)
    assert services.ensure_loaded("FOO") is None
    write_service(service_dir, 3)  # repaired: the restart retries it
    init = service_dir / "FOO" / "__init__.py"
    assert services.CandidateServiceMetadata([init]).get_tag("foo3") == "FOO"

    bar = tmp_path / "other" / "BAR"
    bar.mkdir(parents=True)
    (bar / "__init__.py").write_text("class BAR:\n    ALIASES = ('foo3',)\n")
    # A working service keeps an alias the failed one claims too, should the retry fail again.
    assert services.CandidateServiceMetadata([init, bar / "__init__.py"]).get_tag("foo3") == "BAR"


def test_restart_loads_a_same_size_edit_made_within_the_same_second(service_dir: Path, monkeypatch: pytest.MonkeyPatch):
    """Bytecode is checked by whole-second mtime and size, so an equal-length edit must not reuse the cached .pyc."""
    monkeypatch.setattr("sys.dont_write_bytecode", False)
    init = service_dir / "FOO" / "__init__.py"
    stamp = int(time.time())
    write_service(service_dir, 1)
    os.utime(init, (stamp, stamp))
    assert services.reload_services(["FOO"]) == []
    assert list((service_dir / "FOO" / "__pycache__").glob("*.pyc"))

    write_service(service_dir, 2)
    os.utime(init, (stamp, stamp))
    assert drained_restart(monkeypatch) == ("FOO",)
    assert services.MODULES["FOO"].VERSION == 2
    assert services.Services.get_tag("foo2") == "FOO"


def test_reload_check_refuses_server_accounts_under_an_alias_the_edit_renamed(service_dir: Path, tmp_path: Path):
    """An edit that renames a statically declared alias drops the old one, so a pool keyed on it fails validation."""
    from types import SimpleNamespace

    from downstream.downloader.core.api.auth_policy import validate_server_accounts

    cookies = tmp_path / "cookies"
    (cookies / "FOO").mkdir(parents=True)
    (cookies / "FOO" / "main.txt").write_text("# Netscape HTTP Cookie File\n")
    write_service(service_dir, 2)  # foo1 -> foo2
    init = service_dir / "FOO" / "__init__.py"

    def check(alias: str) -> dict:
        cfg = SimpleNamespace(
            serve={"server_accounts": {alias: {"main": "global"}}},
            credentials={},
            directories=SimpleNamespace(services=[service_dir], cookies=cookies, data=tmp_path / "data"),
        )
        return validate_server_accounts(cfg, candidate_services=services.CandidateServiceMetadata([init]))

    assert check("foo2") == {"foo2": {"main": "global"}}
    with pytest.raises(ValueError, match=r"server_accounts\.foo1\.main"):
        check("foo1")


@pytest.fixture
def reload_with_accounts(service_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A helper that runs the engine's full reload with the given ``serve.server_accounts``; returns the tags it changed."""
    from downstream.downloader.core import config as config_module
    from downstream.downloader.core.api.download_manager import get_download_manager
    from downstream.downloader.core.api.session_store import get_session_store
    from downstream.downloader.core.engine import EmbeddedEngine

    cfg_file = tmp_path / "downstream.yaml"
    monkeypatch.setattr(config_module, "get_config_path", lambda: cfg_file)
    monkeypatch.setattr(get_download_manager(), "list_jobs", lambda: [])
    monkeypatch.setattr(get_session_store(), "list", lambda: [])
    folders = {name: str(tmp_path / name) for name in ("cache", "cookies")}
    # Every config adds the built-in services, so a reload must find them unchanged.
    monkeypatch.setattr(config.directories, "services", [str(service_dir), config.directories.builtin_services])
    assert services.reload_services(["FOO"]) == []

    def reload(accounts: dict, *repos: str, reload_services: bool = True, drain: bool = True) -> tuple[str, ...]:
        directories = {"services": [str(service_dir), *repos], **folders}
        cfg_file.write_text(yaml.safe_dump({"directories": directories, "serve": {"server_accounts": accounts}}))
        result = asyncio.run(EmbeddedEngine().system.reload(reload_services=reload_services, drain=drain))
        reload.last_result = result
        return result.changed_services

    live_config = dict(vars(config))
    yield reload
    vars(config).clear()
    vars(config).update(live_config)


@pytest.mark.parametrize("repo", [False, True], ids=["local", "repo"])
@pytest.mark.parametrize("accounts", [{}, {"foo1": True}], ids=["no_accounts", "accounts"])
def test_unreadable_folder_rejects_config_before_apply(service_dir, reload_with_accounts, monkeypatch, repo, accounts):
    from downstream.downloader.core import service_repo
    from downstream.downloader.core.engine import EmbeddedEngine, EngineError

    spec = "https://user:madeup@example.com/x/repo.git"
    folder = service_dir / "_repos" / "example.com__x__repo" if repo else service_dir
    if repo:
        folder.mkdir(parents=True)
        (folder / "local-edit").write_text("keep")
        service_repo.write_stamp(service_repo.stamp_for(folder))
    repos = [spec] if repo else []
    running, directories = services.Services.load("FOO"), config.directories
    with monkeypatch.context() as patch:
        deny_stat(patch, folder)
        with pytest.raises(EngineError) as refused:
            reload_with_accounts(accounts, *repos)
        name = "example.com/x/repo" if repo else service_dir.name
        assert name in refused.value.message and os.strerror(errno.EACCES) in refused.value.message
        assert "try again" in refused.value.message and "madeup" not in refused.value.message
        assert config.directories is directories
        light = asyncio.run(EmbeddedEngine().system.reload(reload_services=False, drain=False))
        assert not light.applied and name in light.error and os.strerror(errno.EACCES) in light.error
        assert config.directories is directories
        assert services.Services.load("FOO") is running

    assert reload_with_accounts(accounts, *repos) == ("FOO",)
    assert config.directories is not directories
    if repo:
        assert (folder / "local-edit").read_text() == "keep"


@pytest.mark.parametrize(
    "edited",
    ["class FOO:\n    ALIASES = ('foo2',)\n", "class FOO:\n    ALIASES = ('foo1',)\nFOO.ALIASES = ('foo2',)\n"],
    ids=["literal", "set_after_the_class"],
)
def test_reload_refuses_a_boolean_account_under_an_alias_the_edit_removed(
    service_dir: Path, reload_with_accounts, edited: str
):
    from downstream.downloader.core.api import auth_policy
    from downstream.downloader.core.engine import EngineError

    assert reload_with_accounts({"foo1": True}) == ("FOO",)
    running, serve = services.MODULES["FOO"], config.serve
    assert auth_policy.server_account_spec("FOO") is True

    (service_dir / "FOO" / "__init__.py").write_text(edited)
    with pytest.raises(
        EngineError, match=r"serve\.server_accounts\.foo1: DownStream has no service with this tag or alias"
    ):
        reload_with_accounts({"foo1": True})
    assert services.MODULES["FOO"] is running and services.ALIASES["FOO"] == ("foo1",)
    assert config.serve is serve and auth_policy.server_account_spec("FOO") is True

    assert reload_with_accounts({"foo2": True}) == ("FOO",)
    assert services.ALIASES["FOO"] == ("foo2",)
    assert auth_policy.server_account_spec("FOO") is True


OLD = "class FOO:\n    ALIASES = ('old',)\n"


@pytest.mark.parametrize(
    ("source", "aliases"),
    [
        pytest.param(OLD, ("old",), id="class_body"),
        pytest.param(OLD + "FOO.ALIASES = ('new',)\n", ("new",), id="assigned"),
        pytest.param(OLD + "NAMES = ('new',)\nFOO.ALIASES: tuple = (*NAMES, 'two')\n", ("new", "two"), id="annotated"),
        pytest.param(OLD + "FOO.ALIASES = ('mid',)\nFOO.ALIASES = ('new',)\n", ("new",), id="assigned_twice"),
        pytest.param(OLD + "FOO.ALIASES = tuple(a for a in ('new',))\n", None, id="computed"),
        pytest.param(OLD + "FOO.ALIASES = OTHER.ALIASES = ('new',)\n", None, id="two_targets"),
        pytest.param(OLD + "FOO.ALIASES += ('new',)\n", None, id="augmented"),
        pytest.param(OLD + "FOO.ALIASES, X = ('new',), 1\n", None, id="unpacked"),
        pytest.param(OLD + "K = FOO\nK.ALIASES = ('new',)\n", None, id="another_name_for_the_class"),
        pytest.param(OLD + "for FOO.ALIASES in [('new',)]:\n    pass\n", None, id="for_target"),
        pytest.param(OLD + "del FOO.ALIASES\n", None, id="del"),
        pytest.param(OLD + "setattr(FOO, 'ALIASES', ('new',))\n", None, id="setattr"),
        pytest.param(OLD + "NAME = 'ALIASES'\nsetattr(FOO, NAME, ('new',))\n", None, id="setattr_by_name"),
        pytest.param(OLD + "type.__setattr__(FOO, 'ALIASES', ('new',))\n", None, id="type_setattr"),
        pytest.param(OLD + "delattr(FOO, 'ALIASES')\n", None, id="delattr"),
        pytest.param(OLD + "if True:\n    FOO.ALIASES = ('new',)\n", None, id="in_if"),
        pytest.param(OLD + "try:\n    FOO.ALIASES = ('new',)\nexcept Exception:\n    pass\n", None, id="in_try"),
        pytest.param(OLD + "def rename():\n    FOO.ALIASES = ('new',)\nrename()\n", None, id="in_function"),
        pytest.param(
            "def rename(cls):\n    cls.ALIASES = ('new',)\n    return cls\n@rename\n" + OLD, None, id="in_decorator"
        ),
        pytest.param("class FOO:\n    ALIASES = ['old']\nFOO.ALIASES.append('new')\n", None, id="list_append"),
        pytest.param("class FOO:\n    ALIASES = ['old']\nFOO.ALIASES[0] = 'new'\n", None, id="list_item"),
        pytest.param(
            "class FOO:\n    ALIASES = ['old']\ngetattr(FOO, 'ALIASES').append('new')\n", None, id="getattr_append"
        ),
        pytest.param(
            "class FOO:\n    ALIASES = {'old'}\nFOO.ALIASES.difference_update({'old'})\n",
            None,
            id="set_difference_update",
        ),
        pytest.param(
            "class FOO:\n    ALIASES = {'old'}\nFOO.ALIASES.intersection_update({'new'})\n",
            None,
            id="set_intersection_update",
        ),
        pytest.param(
            "class FOO:\n    ALIASES = {'old'}\nFOO.ALIASES.symmetric_difference_update({'new'})\n",
            None,
            id="set_symmetric_difference_update",
        ),
        pytest.param(
            OLD + "if getattr(FOO, 'ALIASES', None):\n    setattr(FOO, 'ALIASES', ('new',))\n",
            None,
            id="getattr_then_setattr",
        ),
        # tuple unpacking in the class body, and of a name the aliases use
        pytest.param(
            "class FOO:\n    ALIASES = ('old',)\n    ALIASES, X = ('new',), 1\n", None, id="unpacked_in_class_body"
        ),
        pytest.param("N = ('old',)\nN, X = ('new',), 1\nclass FOO:\n    ALIASES = N\n", None, id="unpacked_name"),
        pytest.param(
            OLD + "    d = {}\n    if d == {}:\n        d[(ALIASES := ('new',))]: int\n", None, id="typed_item"
        ),
        pytest.param(OLD + "    if True:\n        x: (ALIASES := ('new',))\n", None, id="walrus_in_a_type"),
        # other ways to rebind or change them in the class body, and a name the aliases use
        pytest.param(OLD + "    for ALIASES in [('new',)]:\n        pass\n", None, id="for_target_in_class_body"),
        pytest.param(OLD + "    X = (ALIASES := ('new',))\n", None, id="walrus_in_class_body"),
        pytest.param(OLD + "    match ('new',):\n        case ALIASES:\n            pass\n", None, id="match_capture"),
        pytest.param(OLD + "    match ['new']:\n        case [*ALIASES]:\n            pass\n", None, id="match_star"),
        pytest.param(
            OLD + "    match {'new': 1}:\n        case {**ALIASES}:\n            pass\n", None, id="match_mapping"
        ),
        pytest.param(
            OLD + "    try:\n        1 / 0\n    except ZeroDivisionError as ALIASES:\n        pass\n",
            None,
            id="except_as",
        ),
        pytest.param(OLD + "    import string as ALIASES\n", None, id="import_as"),
        pytest.param(OLD + "    async def ALIASES(self):\n        pass\n", None, id="async_def"),
        pytest.param(OLD + "    @property\n    def ALIASES(self):\n        return ('new',)\n", None, id="property"),
        pytest.param("class FOO:\n    ALIASES = ['old']\n    ALIASES.append('new')\n", None, id="append_in_class_body"),
        pytest.param("class FOO:\n    ALIASES = ['old']\n    ALIASES[0] = 'new'\n", None, id="item_in_class_body"),
        pytest.param("class FOO:\n    ALIASES = ['old']\n    del ALIASES[0]\n", None, id="del_item_in_class_body"),
        pytest.param(
            "N = ('old',)\nfor N in [('new',)]:\n    pass\nclass FOO:\n    ALIASES = N\n", None, id="for_target_name"
        ),
        pytest.param("N = ['old']\nN.append('new')\nclass FOO:\n    ALIASES = N\n", None, id="name_append"),
        pytest.param("N = ['old']\nN[0] = 'new'\nclass FOO:\n    ALIASES = N\n", None, id="name_item"),
        # a second class in the file
        pytest.param(OLD + "class BAR:\n    ALIASES = ('bar',)\nBAR.ALIASES = ('new',)\n", ("old",), id="second_class"),
        pytest.param(
            OLD + "class BAR:\n    ALIASES = ('bar',)\nFOO.ALIASES = BAR.ALIASES\n",
            None,
            id="second_class_aliases_used",
        ),
        # inherited aliases follow the base class until the service sets its own
        pytest.param(
            "class B:\n    ALIASES = ('old',)\nclass FOO(B):\n    pass\nB.ALIASES = ('new',)\n", ("new",), id="base_set"
        ),
        pytest.param(
            "class B:\n    ALIASES = ('old',)\nclass FOO(B):\n    pass\nFOO.ALIASES = ('new',)\n",
            ("new",),
            id="service_set_not_base",
        ),
        pytest.param(
            "class B:\n    ALIASES = ('b',)\nclass FOO(B):\n    ALIASES = ('old',)\nB.ALIASES = ('new',)\n",
            ("old",),
            id="base_set_service_has_own",
        ),
        pytest.param(
            "class B:\n    ALIASES = ('old',)\nclass FOO(B):\n    pass\nB.ALIASES += ('new',)\n",
            None,
            id="base_augmented",
        ),
        # neither a type on its own nor reading the aliases changes them
        pytest.param(OLD + "    ALIASES: tuple\n", ("old",), id="only_typed"),
        pytest.param("N = ('old',)\nN: tuple\nclass FOO:\n    ALIASES = N\n", ("old",), id="only_typed_name"),
        pytest.param(
            OLD
            + "    def names(self):\n        return self.ALIASES.index('old'), self.ALIASES[0], getattr(self, 'ALIASES', ())\n",
            ("old",),
            id="only_read",
        ),
    ],
)
def test_aliases_set_after_the_class_are_read_or_unknown(tmp_path: Path, source: str, aliases: tuple | None):
    """The reader returns the aliases Python would give the service, or None: never the ones that were replaced."""
    init = tmp_path / "FOO" / "__init__.py"
    init.parent.mkdir()
    init.write_text(source)
    assert services._extract_aliases_from_source(init, "FOO") == aliases

    if aliases is not None:
        namespace: dict = {}
        exec(source, namespace)  # what Python itself gives the class
        assert namespace["FOO"].ALIASES == aliases


def test_aliases_set_on_a_class_from_a_helper_module_are_unknown(tmp_path: Path):
    init = tmp_path / "FOO" / "__init__.py"
    init.parent.mkdir()
    (init.parent / "impl.py").write_text(OLD)
    init.write_text("from .impl import FOO\n")
    assert services._extract_aliases_from_source(init, "FOO") == ("old",)
    init.write_text("from .impl import FOO\nFOO.ALIASES = ('new',)\n")
    assert services._extract_aliases_from_source(init, "FOO") is None


@pytest.mark.parametrize(
    "change",
    ["FOO.ALIASES = ('NEW',)", "FOO.ALIASES += ('NEW',)", "setattr(FOO, 'ALIASES', ('NEW',))"],
)
def test_an_alias_set_after_the_class_finds_a_service_that_is_not_loaded_yet(
    service_dir: Path, monkeypatch: pytest.MonkeyPatch, change: str
):
    from downstream.downloader.core.api.auth_policy import validate_service

    (service_dir / "FOO" / "__init__.py").write_text(
        "import click\nclass FOO:\n    ALIASES = ('old',)\n    cli = click.Command('cli')\n" + change + "\n"
    )
    group = services.Services(name="dl")
    for look_up in (
        services.Services.get_tag,
        validate_service,
        lambda value: group.get_command(click.Context(group), value).name,
    ):
        services.reload_services(["FOO"])  # drops the copy the last lookup imported
        monkeypatch.setattr(services, "MODULES", {})
        monkeypatch.setattr(services, "ALIASES", {})
        assert look_up("new") == "FOO"


def test_literal_aliases_are_looked_up_without_importing_the_service(
    service_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(services, "MODULES", {})
    monkeypatch.setattr(services, "ALIASES", {})
    (service_dir / "FOO" / "__init__.py").write_text(OLD)
    assert services.Services.get_tag("new") == "new"
    assert services.MODULES == {}
    assert services.Services.get_tag("OLD") == "FOO"


def test_reload_check_never_runs_a_service_whose_aliases_it_cannot_read(service_dir: Path):
    new = service_dir / "NEW"
    new.mkdir()
    (new / "__init__.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('ran').touch()\n"
        "class NEW:\n    ALIASES = ('old',)\nif True:\n    NEW.ALIASES = ('new-alias',)\n"
    )
    inits = [service_dir / "FOO" / "__init__.py", new / "__init__.py"]
    candidates = services.CandidateServiceMetadata(inits)
    assert candidates.get_tag("old") == "old"
    assert candidates.get_tag("new-alias") == "new-alias"  # unknown: an account must use the tag
    assert candidates.get_tag("new") == "NEW"
    assert not (new / "ran").exists()


def bytecode_of(source: Path) -> Path:
    return Path(importlib.util.cache_from_source(source.resolve())).absolute()


def write_versioned_package(package: Path, version: int, stamp: int) -> list[Path]:
    """A service whose version comes from two helpers; every version has the same size and modification time."""
    tag = package.name
    sources = {
        "__init__.py": f"from .helper import A\nfrom .sub.deep import B\nclass {tag}:\n    VERSION = A, B, {version}\n",
        "helper.py": f"A = {version}\n",
        "sub/__init__.py": "",
        "sub/deep.py": f"B = {version}\n",
    }
    (package / "sub").mkdir(parents=True, exist_ok=True)
    for name, text in sources.items():
        (package / name).write_text(text)
        os.utime(package / name, (stamp, stamp))
    return [package / name for name in sources]


@pytest.mark.parametrize("linked", [False, True], ids=["folder", "linked_folder"])
@pytest.mark.parametrize("prefix", [None, "cache", "svc/FOO/cache", "svc/FOO/__pycache__", ".", "/", "relative"])
def test_reload_drops_only_the_bytecode_of_the_reloaded_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str | None, linked: bool
):
    """Bytecode is checked by whole-second mtime and size, so an equal edit loads only once the old bytecode is gone."""
    real = tmp_path / ("real" if linked else "svc")
    root, stamp = tmp_path / "svc", int(time.time())
    real.mkdir()
    if linked:
        root.symlink_to(real)
    if prefix == "relative":
        monkeypatch.chdir(tmp_path)
    elif prefix:
        prefix = str(tmp_path / prefix)  # "/" stays the root: there the bytecode lies beside the source
    monkeypatch.setattr(sys, "pycache_prefix", prefix)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(config.directories, "services", [str(root)])
    for name in ("SERVICES", "MODULES", "ALIASES", "LOAD_ERRORS", "LOADED_COMMITS"):
        monkeypatch.setattr(services, name, type(getattr(services, name))())

    tags = ("FOO", "FOOBAR")  # two services whose paths share a beginning
    try:
        sources = {tag: write_versioned_package(root / tag, 1, stamp) for tag in tags}
        assert services.reload_services(tags) == []
        outside = tmp_path / "outside.py"
        outside.write_text("")
        py_compile.compile(str(outside))
        kept = [bytecode_of(source) for source in (*sources["FOOBAR"], outside)]
        assert all(path.is_file() for path in (*kept, *map(bytecode_of, sources["FOO"])))

        for tag in tags:
            write_versioned_package(root / tag, 2, stamp)
        assert services.reload_services(["FOO"]) == []
        assert services.MODULES["FOO"].VERSION == (2, 2, 2)
        assert all(path.is_file() for path in (*kept, *sources["FOO"], *sources["FOOBAR"]))
    finally:
        shutil.rmtree(real)
        services.reload_services(tags)


def test_reload_keeps_the_bytecode_behind_a_link_out_of_the_service(service_dir: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", None)
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "lib.py").write_text("")
    compiled = Path(py_compile.compile(str(shared / "lib.py")))
    (service_dir / "FOO" / "shared").symlink_to(shared)
    assert services.reload_services(["FOO"]) == []
    assert compiled.is_file()

    # A linked bytecode folder isn't the service's own either.
    shutil.rmtree(service_dir / "FOO" / "__pycache__", ignore_errors=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (service_dir / "FOO" / "__pycache__").symlink_to(elsewhere)
    (service_dir / "FOO" / "unused.py").write_text("")  # not imported, so the reload doesn't write its bytecode again
    linked = bytecode_of(service_dir / "FOO" / "unused.py")
    linked.write_bytes(b"another service's")
    assert services.reload_services(["FOO"]) == []
    assert linked.read_bytes() == b"another service's"

    # A linked __init__.py is the service's own, but the folder it lives in isn't.
    (shared / "foo.py").write_text("class FOO:\n    VERSION = 5\n")
    (service_dir / "FOO" / "__init__.py").unlink()
    (service_dir / "FOO" / "__init__.py").symlink_to(shared / "foo.py")
    assert services.reload_services(["FOO"]) == []
    assert services.MODULES["FOO"].VERSION == 5
    assert compiled.is_file()


@pytest.mark.parametrize("linked", ["services", "services/FOO"])
def test_reload_keeps_the_bytecode_behind_a_link_below_the_relocated_cache(
    service_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: str
):
    (tmp_path / "cache").mkdir()
    (tmp_path / "prefix").symlink_to("cache")  # the prefix itself may be a link, as /tmp is on macOS
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path / "prefix"))
    helper = service_dir / "FOO" / "sub" / "unused.py"  # not imported, so the reload doesn't write its bytecode again
    helper.parent.mkdir()
    helper.write_text("")
    compiled = bytecode_of(helper)
    compiled.parent.mkdir(parents=True)
    compiled.write_bytes(b"its own")
    assert services.reload_services(["FOO"]) == []
    assert not compiled.exists()

    folder = compiled.parents[1] if linked == "services/FOO" else compiled.parents[2]
    shutil.rmtree(folder)
    (tmp_path / "elsewhere").mkdir()
    folder.symlink_to(tmp_path / "elsewhere")
    compiled.parent.mkdir(parents=True)
    compiled.write_bytes(b"another service's")
    assert services.reload_services(["FOO"]) == []
    assert compiled.read_bytes() == b"another service's"


@pytest.mark.parametrize("prefix", [None, "cache"])
def test_reload_rereads_the_helpers_of_a_service_linked_to_a_folder_with_another_name(
    service_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str | None
):
    monkeypatch.setattr(sys, "pycache_prefix", prefix and str(tmp_path / prefix))
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    target, stamp = tmp_path / "checkout", int(time.time())
    target.mkdir()
    shutil.rmtree(service_dir / "FOO")
    (service_dir / "FOO").symlink_to(target)
    for version in (1, 2):  # the same size and modification time
        (target / "__init__.py").write_text("from .helper import V\nclass FOO:\n    VERSION = V\n")
        (target / "helper.py").write_text(f"V = {version}\n")
        os.utime(target / "helper.py", (stamp, stamp))
        assert services.reload_services(["FOO"]) == []
        assert services.MODULES["FOO"].VERSION == version
    assert "downstream.services.checkout" not in sys.modules


@pytest.mark.parametrize("force", [False, True], ids=["keep-edits", "force"])
@pytest.mark.parametrize(
    "repo_order",
    [("owner/alpha", "owner/beta"), ("owner/beta", "owner/alpha")],
    ids=["alpha-first", "beta-first"],
)
def test_refresh_does_not_retry_a_repo_that_failed_before_a_later_repo_reload(tmp_path, monkeypatch, force, repo_order):
    alpha = tmp_path / "services_repos" / "github.com__owner__alpha"
    beta = tmp_path / "services_repos" / "github.com__owner__beta"
    alpha.mkdir(parents=True)
    write_service(alpha, 42)
    (beta / "BAR").mkdir(parents=True)
    (beta / "BAR" / "__init__.py").write_text("class BAR: pass\n")
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(config, "services_repo_force", force)
    monkeypatch.setattr(config.directories, "services", list(repo_order))
    monkeypatch.setattr(services, "SERVICES", [alpha / "FOO" / "__init__.py"])
    monkeypatch.setattr(services, "MODULES", {"FOO": type("FOO", (), {"VERSION": 42})})
    monkeypatch.setattr(services, "ALIASES", {"FOO": ()})
    monkeypatch.setattr(services, "repo_specs", lambda: list(repo_order))
    refreshed = []
    alpha_checks = 0

    def refresh(spec):
        refreshed.append(spec)
        if spec == "owner/alpha":
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return beta, ["~BAR"]

    def resolve(spec, **kwargs):
        if spec == "owner/alpha":
            nonlocal alpha_checks
            alpha_checks += 1
            if alpha_checks == 1:
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            return alpha
        return beta

    monkeypatch.setattr(services, "refresh_repo", refresh)
    monkeypatch.setattr(services, "resolve_service_repo", resolve)

    repos = services.refresh_and_reload()

    assert [repo["spec"] for repo in repos] == ["github.com/" + name for name in repo_order]
    assert [repo["updated"] for repo in repos] == [name != "owner/alpha" for name in repo_order]
    results = {repo["spec"]: repo for repo in repos}
    assert results["github.com/owner/alpha"]["folder_errors"]
    assert results["github.com/owner/beta"]["folder_errors"] == []
    assert refreshed == (["owner/beta"] if repo_order[0] == "owner/beta" else list(repo_order))
    assert "VERSION = 42" in (alpha / "FOO" / "__init__.py").read_text()
    assert alpha / "FOO" / "__init__.py" in services.SERVICES


def test_refresh_reimports_services_missing_from_the_loaded_state(tmp_path, monkeypatch):
    repo = tmp_path / "services_repos" / "github.com__owner__repo"
    repo.mkdir(parents=True)
    write_service(repo, 2)
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(config.directories, "services", ["owner/repo"])
    monkeypatch.setattr(services, "SERVICES", [])
    monkeypatch.setattr(services, "MODULES", {})
    monkeypatch.setattr(services, "ALIASES", {})
    monkeypatch.setattr(services, "LOAD_ERRORS", [])
    monkeypatch.setattr(services, "repo_specs", lambda: ["owner/repo"])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (repo, []))

    assert services.refresh_and_reload() == [
        {
            "spec": "github.com/owner/repo",
            "updated": True,
            "changes": [],
            "deferred": [],
            "load_errors": [],
            "folder_errors": [],
        }
    ]
    assert services.MODULES["FOO"].VERSION == 2


@pytest.mark.parametrize("change", [None, "cloned (new)", "~BAR"])
@pytest.mark.parametrize("failure", ["listing", "discovery"])
def test_refresh_recovers_a_repo_without_git_changes_over_a_fallback(tmp_path, monkeypatch, change, failure):
    alpha = tmp_path / "services_repos" / "github.com__owner__alpha"
    beta = tmp_path / "services_repos" / "github.com__owner__beta"
    alpha.mkdir(parents=True)
    beta.mkdir(parents=True)
    write_service(alpha, 2)
    write_service(beta, 1)
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(config.directories, "services", ["owner/beta"])
    monkeypatch.setattr(
        services, "resolve_service_repo", lambda spec, **kwargs: alpha if spec == "owner/alpha" else beta
    )
    assert services.reload_services(["FOO"]) == []
    fallback = services.MODULES["FOO"]
    assert fallback.VERSION == 1
    config.directories.services = ["owner/alpha", "owner/beta"]
    changes = [change] if change else []
    monkeypatch.setattr(
        services, "refresh_repo", lambda spec: (alpha, changes) if spec == "owner/alpha" else (beta, [])
    )
    services.clear_folder_error("owner/alpha")
    if change is None:
        services.log_folder_error_once("owner/alpha", OSError(errno.EACCES, os.strerror(errno.EACCES)))
    if change == "~BAR":
        (alpha / "BAR").mkdir()
        (alpha / "BAR" / "__init__.py").write_text("class BAR: pass\n")

    with monkeypatch.context() as patch:
        real_scandir = os.scandir

        def deny(path):
            if Path(path) == alpha:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_scandir(path)

        if failure == "listing":
            patch.setattr(os, "scandir", deny)
        else:
            deny_stat(patch, alpha)
        for _ in range(2):
            failed = services.refresh_and_reload()[0]
            assert failed["folder_errors"]
            if failure == "listing":
                assert not failed["updated"]
                assert services.MODULES["FOO"] is fallback
            else:
                assert failed["updated"]
                assert services.MODULES["FOO"].VERSION == 1
            changes.clear()

    recovered = services.refresh_and_reload()[0]
    assert recovered["updated"] and recovered["changes"] == [] and recovered["folder_errors"] == []
    preferred = services.MODULES["FOO"]
    assert preferred.VERSION == 2
    assert services.service_source_dir("FOO") == alpha
    assert services.refresh_and_reload(busy={"FOO"})[0]["deferred"] == []
    assert services.MODULES["FOO"] is preferred


def test_reload_without_config_uses_tolerant_live_path(service_dir, monkeypatch):
    from downstream.downloader.core import config as config_module

    monkeypatch.setattr(config_module, "read_reload_config", lambda path: (_ for _ in ()).throw(AssertionError(path)))

    assert drained_restart(monkeypatch) == ("FOO",)


def test_refresh_does_not_retry_a_permanently_broken_service(tmp_path, monkeypatch):
    repo = tmp_path / "services_repos" / "github.com__owner__repo"
    repo.mkdir(parents=True)
    write_service(repo, 2)
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(config.directories, "services", ["owner/repo"])
    monkeypatch.setattr(services, "SERVICES", [])
    monkeypatch.setattr(services, "MODULES", {})
    monkeypatch.setattr(services, "ALIASES", {})
    monkeypatch.setattr(services, "LOAD_ERRORS", ["FOO: failed to import - ImportError: boom"])
    monkeypatch.setattr(services, "repo_specs", lambda: ["owner/repo"])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (repo, []))

    assert services.refresh_and_reload()[0]["load_errors"] == []
    assert services.MODULES == {}
    assert services.LOAD_ERRORS == ["FOO: failed to import - ImportError: boom"]


@pytest.fixture
def live_repo(tmp_path, monkeypatch):
    repo = tmp_path / "services_repos" / "github.com__owner__repo"
    repo.mkdir(parents=True)
    write_service(repo, 1)
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(config.directories, "services", ["owner/repo"])
    monkeypatch.setattr(services, "resolve_service_repo", lambda spec, **kwargs: repo)
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (repo, []))
    assert services.reload_services(["FOO"]) == []
    return repo


@pytest.mark.parametrize("busy", [set(), {"FOO"}])
def test_refresh_does_not_reload_unchanged_tags_after_another_service_changes(live_repo, monkeypatch, busy):
    original = services.MODULES["FOO"]
    (live_repo / "BAR").mkdir()
    (live_repo / "BAR" / "__init__.py").write_text("class BAR: pass\n")
    monkeypatch.setattr(services, "head", lambda dest: "new-head")
    monkeypatch.setitem(services.LOADED_COMMITS, "FOO", "old-head")
    changes = ["~BAR"]
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (live_repo, changes))

    for _ in range(2):
        [result] = services.refresh_and_reload(busy)
        assert services.MODULES["FOO"] is original
        assert result["deferred"] == []
        assert "BAR" in services.MODULES
        changes.clear()


@pytest.mark.parametrize("removed", [False, True])
def test_refresh_retries_skipped_changes_after_folder_inspection_recovers(live_repo, monkeypatch, removed):
    if removed:
        shutil.rmtree(live_repo / "FOO")
    else:
        write_service(live_repo, 2)
    with monkeypatch.context() as patch:
        patch.setattr(services, "refresh_repo", lambda spec: (live_repo, ["-FOO" if removed else "~FOO"]))
        real_scandir = os.scandir

        def deny(path):
            if Path(path) == live_repo:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_scandir(path)

        patch.setattr(os, "scandir", deny)
        [failed] = services.refresh_and_reload()
        assert failed["folder_errors"]
        assert services.MODULES["FOO"].VERSION == 1

    [recovered] = services.refresh_and_reload()
    assert recovered["changes"] == []
    if removed:
        assert "FOO" not in services.MODULES
    else:
        assert services.MODULES["FOO"].VERSION == 2
    assert services.refresh_and_reload(busy={"FOO"})[0]["deferred"] == []


def test_refresh_reports_an_import_failure_in_a_local_fallback_under_repos(live_repo, monkeypatch):
    fallback = live_repo.parent / "old-copy"
    fallback.mkdir()
    write_service(fallback, 2)
    (fallback / "FOO" / "__init__.py").write_text("raise PermissionError(13, 'Permission denied', __file__)\n")
    monkeypatch.setattr(config.directories, "services", ["owner/repo", fallback])
    shutil.rmtree(live_repo / "FOO")
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (live_repo, ["-FOO"]))

    [result] = services.refresh_and_reload()

    assert services.failed_tags(result["load_errors"]) == {"FOO"}
    assert "old-copy" not in result["load_errors"][0]
    assert services.MODULES["FOO"].VERSION == 1


@pytest.mark.parametrize("pending", [False, True])
def test_refresh_retries_a_folder_skipped_service_without_a_git_change(live_repo, monkeypatch, pending):
    init = live_repo / "FOO" / "__init__.py"
    init.write_text("raise PermissionError(13, 'Permission denied', __file__)\n")
    (live_repo / "BAR").mkdir()
    (live_repo / "BAR" / "__init__.py").write_text("class BAR: pass\n")
    with monkeypatch.context() as patch:
        patch.setattr(services, "refresh_repo", lambda spec: (live_repo, ["~FOO", "+BAR"]))
        [failed] = services.refresh_and_reload()
    assert failed["load_errors"] == []
    assert failed["folder_errors"] and str(init) not in failed["folder_errors"][0]
    assert "BAR" in services.MODULES and services.MODULES["FOO"].VERSION == 1
    assert failed["folder_error_tags"] == ["FOO"]

    write_service(live_repo, 2)
    [recovered] = services.refresh_and_reload(busy={"FOO"} if pending else set())
    assert recovered["changes"] == []
    if pending:
        assert recovered["deferred"] == ["FOO"]
        assert services.apply_pending() == ["FOO"]
    assert services.MODULES["FOO"].VERSION == 2
    assert services.refresh_and_reload(busy={"FOO"})[0]["deferred"] == []


@pytest.mark.parametrize(
    "code",
    [
        "from pathlib import Path\nPath(__file__).with_name('plugin-resource.json').read_text()",
        "raise PermissionError(13, 'Permission denied', '/etc/plugin-resource.json')",
        "raise ImportError('plugin failed')",
    ],
)
def test_refresh_does_not_retry_unrelated_import_failures(live_repo, monkeypatch, code):
    (live_repo / "FOO" / "__init__.py").write_text(code + "\n")
    monkeypatch.setattr(services, "head", lambda dest: "new-head")
    monkeypatch.setitem(services.LOADED_COMMITS, "FOO", "old-head")
    with monkeypatch.context() as patch:
        patch.setattr(services, "refresh_repo", lambda spec: (live_repo, ["~FOO"]))
        [result] = services.refresh_and_reload()
    assert result["folder_errors"] == []
    assert result["load_errors"][0].startswith("FOO: ")
    assert services.MODULES["FOO"].VERSION == 1
    assert services.refresh_and_reload()[0]["load_errors"] == []


def test_refresh_reports_an_earlier_repo_that_fails_during_later_discovery(live_repo, monkeypatch):
    other = live_repo.parent / "github.com__owner__other"
    (other / "BAR").mkdir(parents=True)
    (other / "BAR" / "__init__.py").write_text("class BAR: pass\n")
    config.directories.services = ["owner/repo", "owner/other"]

    def refresh(spec):
        if spec == "owner/repo":
            return live_repo, []
        deny_stat(monkeypatch, live_repo)
        return other, ["+BAR"]

    monkeypatch.setattr(services, "refresh_repo", refresh)
    monkeypatch.setattr(
        services, "resolve_service_repo", lambda spec, **kw: other if spec == "owner/other" else live_repo
    )
    first, second = services.refresh_and_reload()
    assert first["folder_errors"] and second["folder_errors"] == []
    assert services.MODULES["FOO"].VERSION == 1 and "BAR" in services.MODULES


def test_reload_rechecks_service_folders_after_staging_before_apply(service_dir, reload_with_accounts, monkeypatch):
    from downstream.downloader.core import config as core_config_mod
    from downstream.downloader.core.engine import EngineError

    calls = 0

    def check(candidate):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise ValueError("DownStream could not read services folder: Input/output error")

    monkeypatch.setattr(core_config_mod, "check_service_folders", check, raising=False)

    with pytest.raises(EngineError, match="Input/output error"):
        reload_with_accounts({"foo1": True})

    assert calls == 2


def test_reload_checks_service_folders_at_the_apply_boundary(service_dir, reload_with_accounts, monkeypatch):
    from downstream.downloader.core import config as core_config_mod
    from downstream.downloader.core import services as services_mod
    from downstream.downloader.core.engine import EngineError

    discovered = False
    original_metadata = services_mod.CandidateServiceMetadata.for_server_accounts

    def discover_metadata(*args, **kwargs):
        nonlocal discovered
        discovered = True
        return original_metadata(*args, **kwargs)

    def check(candidate):
        if discovered:
            raise ValueError("DownStream could not read services folder: Input/output error")

    monkeypatch.setattr(services_mod.CandidateServiceMetadata, "for_server_accounts", discover_metadata)
    monkeypatch.setattr(core_config_mod, "check_service_folders", check, raising=False)

    with pytest.raises(EngineError, match="Input/output error"):
        reload_with_accounts({"foo1": True})


def test_reload_rechecks_service_folders_after_promotion_before_apply(service_dir, reload_with_accounts, monkeypatch):
    from downstream.downloader.core import config as core_config_mod
    from downstream.downloader.core.engine import EngineError

    calls = 0

    def check(candidate):
        nonlocal calls
        calls += 1
        if calls > 2:
            raise ValueError("DownStream could not read services folder: Input/output error")

    monkeypatch.setattr(core_config_mod, "check_service_folders", check, raising=False)

    with pytest.raises(EngineError, match="Input/output error"):
        reload_with_accounts({"foo1": True})

    assert calls == 3


def test_check_service_folders_ignores_missing_paths_and_plain_files(tmp_path):
    from downstream.downloader.core import config as core_config_mod

    file = tmp_path / "file"
    file.touch()
    candidate = core_config_mod.Config(directories={"services": [str(tmp_path / "missing"), str(file)]})
    core_config_mod.check_service_folders(candidate)


def test_check_service_folders_rejects_a_repo_that_cannot_be_listed(tmp_path, monkeypatch):
    from downstream.downloader.core import config as core_config_mod

    repo = tmp_path / "services_repos" / "github.com__owner__repo"
    repo.mkdir(parents=True)
    candidate = core_config_mod.Config(directories={"services": ["owner/repo"], "data": tmp_path})
    candidate.directories.data = tmp_path
    real_scandir = os.scandir

    def deny_listing(path):
        if Path(path) == repo:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
        return real_scandir(path)

    monkeypatch.setattr(core_config_mod, "clone_stat", lambda dest, spec, **kwargs: os.stat(dest))
    monkeypatch.setattr(core_config_mod.os, "scandir", deny_listing)

    with pytest.raises(ValueError, match=r"service repo github.com/owner/repo: Permission denied"):
        core_config_mod.check_service_folders(candidate)


def test_light_reload_rechecks_service_folders_at_the_apply_boundary(service_dir, reload_with_accounts, monkeypatch):
    from downstream.downloader.core import config as core_config_mod

    calls = 0

    def check(candidate):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise ValueError("DownStream could not read services folder: Input/output error")

    monkeypatch.setattr(core_config_mod, "check_service_folders", check, raising=False)

    assert reload_with_accounts({}, reload_services=False, drain=False) == ()
    assert calls == 2
    assert reload_with_accounts.last_result.applied is False
    assert "Input/output error" in reload_with_accounts.last_result.error


@pytest.mark.parametrize("busy", [False, True])
def test_unrelated_discovery_keeps_preferred_service_recovery(tmp_path, monkeypatch, busy):
    from downstream.downloader.core import service_repo

    specs = ["owner/first", "owner/preferred", "owner/fallback"]
    roots = {spec: tmp_path / "services_repos" / service_repo.parse_spec(spec)[2] for spec in specs}
    first, preferred, fallback = roots.values()
    for tag in ("BAR", "OTHER"):
        (first / tag).mkdir(parents=True)
        (first / tag / "__init__.py").write_text(f"class {tag}: pass\n")
    for root, version in ((preferred, 2), (fallback, 1)):
        root.mkdir()
        write_service(root, version)
    monkeypatch.setattr(config.directories, "services", specs)
    monkeypatch.setattr(config.directories, "data", tmp_path)
    monkeypatch.setattr(service_repo, "_FOLDER_ERROR_LOGS", {})
    monkeypatch.setattr(services, "resolve_service_repo", lambda spec, **kw: roots[spec])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (roots[spec], ["~BAR"] if roots[spec] == first else []))
    with monkeypatch.context() as startup:
        startup.setattr(services, "_STARTUP_DISCOVERY", True)
        deny_stat(startup, preferred)
        assert services.reload_services(["FOO", "OTHER"]) == []
    assert services.service_source_dir("FOO") == fallback
    assert services.MODULES["FOO"].VERSION == 1
    other = services.MODULES["OTHER"]
    _, result, _ = services.refresh_and_reload({"FOO"} if busy else set())
    assert result["changes"] == []
    if busy:
        assert result["deferred"] == ["FOO"]
        assert services.MODULES["FOO"].VERSION == 1
        assert services.apply_pending() == ["FOO"]
    assert services.service_source_dir("FOO") == preferred
    assert services.MODULES["FOO"].VERSION == 2
    assert services.MODULES["OTHER"] is other
    assert services.refresh_and_reload({"FOO"})[1]["deferred"] == []


@pytest.mark.parametrize("via", ["discovery", "refresh", "reload", "replaced"])
def test_recovery_rechecks_only_deferred_accounts(service_dir, tmp_path, monkeypatch, caplog, via):
    from downstream.downloader.core import service_repo
    from downstream.downloader.core.api.auth_policy import server_account_spec, validate_server_accounts

    root = tmp_path / "unreadable"
    (root / "BACK").mkdir(parents=True)
    alias = "'RETURNED'.lower()" if via != "discovery" else "'returned'"
    (root / "BACK" / "__init__.py").write_text(
        "from pathlib import Path\n"
        "with Path(__file__).with_name('imports').open('a') as f: f.write('loaded\\n')\n"
        f"class BACK: ALIASES = ({alias},)\n"
    )
    monkeypatch.setattr(config.directories, "services", [service_dir, root])
    monkeypatch.setattr(config, "serve", {"server_accounts": {"FOO": True, "returned": True, "BACC": True}})
    monkeypatch.setattr(config, "credentials", {"BACC": "private-login:secret-value"})
    monkeypatch.setattr(service_repo, "_FOLDER_ERROR_LOGS", {})
    with monkeypatch.context() as startup:
        startup.setattr(services, "_STARTUP_DISCOVERY", True)
        deny_stat(startup, root)
        services.discover_services()
        accounts = validate_server_accounts()
        assert accounts == {"FOO": True, "returned": True, "BACC": True}
        services.discover_services()
        assert "BACC" not in caplog.text
    if via == "replaced":
        config.serve = {"server_accounts": {"FOO": True}}
        services.discover_services()
        assert "BACC" not in caplog.text and accounts["BACC"] is True
        return
    if via == "refresh":
        services.refresh_and_reload()
    elif via == "reload":
        assert services.reload_services(["BACK"]) == []
    else:
        services.discover_services()
    assert "serve.server_accounts.BACC" in caplog.text and "no service" in caplog.text
    assert "private-login" not in caplog.text and "secret-value" not in caplog.text
    assert accounts == {"FOO": True, "returned": True}
    assert server_account_spec("BACC") is None
    assert server_account_spec("BACK") is True
    assert (root / "BACK" / "imports").read_text() == "loaded\n"
    caplog.clear()
    assert services.reload_services(["BACK"]) == []
    assert server_account_spec("BACK") is True and server_account_spec("FOO") is True
    assert "BACC" not in caplog.text


def test_recovery_keeps_an_account_named_by_an_alias_only_the_preferred_copy_has(
    service_dir, tmp_path, monkeypatch, caplog
):
    from downstream.downloader.core import service_repo
    from downstream.downloader.core.api.auth_policy import server_account_spec, validate_server_accounts

    preferred = tmp_path / "preferred"
    preferred.mkdir()
    write_service(preferred, 2)
    accounts = {"foo2": True, "foo3": True}
    monkeypatch.setattr(config.directories, "services", [preferred, service_dir])
    monkeypatch.setattr(config, "serve", {"server_accounts": accounts})
    monkeypatch.setattr(service_repo, "_FOLDER_ERROR_LOGS", {})
    with monkeypatch.context() as startup:
        startup.setattr(services, "_STARTUP_DISCOVERY", True)
        deny_stat(startup, preferred)
        assert services.reload_services(["FOO"]) == []
        assert services.MODULES["FOO"].VERSION == 1
        validate_server_accounts()
    services.discover_services()
    assert accounts == {"foo2": True} and "server_accounts.foo3" in caplog.text
    assert services.reload_services(["FOO"]) == []
    assert services.MODULES["FOO"].VERSION == 2 and server_account_spec("FOO") is True


def test_reload_leaves_builtin_bytecode_alone(service_dir, monkeypatch):
    monkeypatch.setattr(config.directories, "builtin_services", service_dir)
    source = service_dir / "FOO" / "unused.py"
    source.write_text("VALUE = 1\n")
    compiled = Path(py_compile.compile(str(source), doraise=True))
    assert services.reload_services(["FOO"]) == []
    assert compiled.is_file()


@pytest.fixture
def incomplete_accounts(service_dir, tmp_path, monkeypatch):
    from downstream.downloader.core import service_repo

    root = tmp_path / "returning"
    (root / "BACK").mkdir(parents=True)
    (root / "BACK" / "__init__.py").write_text("class BACK: pass\n")
    accounts = {"BACK": True, "TYPO": True, "FOO": True}
    monkeypatch.setattr(config.directories, "services", [service_dir, root])
    monkeypatch.setattr(config, "serve", {"server_accounts": accounts})
    monkeypatch.setattr(service_repo, "_FOLDER_ERROR_LOGS", {})
    with monkeypatch.context() as startup:
        startup.setattr(services, "_STARTUP_DISCOVERY", True)
        deny_stat(startup, root)
        services.discover_services()
    return root, accounts


def test_rechecking_accounts_waits_for_the_last_unreadable_folder(incomplete_accounts, monkeypatch):
    from downstream.downloader.core.api.auth_policy import validate_server_accounts

    root, accounts = incomplete_accounts
    validate_server_accounts()
    with monkeypatch.context() as patch:
        deny_stat(patch, root)
        services.reload_services(["FOO"])
        assert accounts == {"BACK": True, "TYPO": True, "FOO": True}
    services.reload_services(["BACK"])
    assert accounts == {"BACK": True, "FOO": True}
    accounts["TYPO"] = True
    with pytest.raises(ValueError, match="server_accounts.TYPO"):
        validate_server_accounts()


def test_validation_accepts_a_service_that_recovers_while_it_runs(incomplete_accounts, monkeypatch):
    from downstream.downloader.core.api.auth_policy import validate_server_accounts

    _, accounts = incomplete_accounts
    del accounts["TYPO"]
    check = services.has_account_service

    def recover_after_check(*args):
        found = check(*args)
        monkeypatch.setattr(services, "has_account_service", check)
        services.reload_services(["BACK"])
        return found

    monkeypatch.setattr(services, "has_account_service", recover_after_check)
    assert validate_server_accounts() == {"BACK": True, "FOO": True}


def test_new_accounts_take_over_the_deferral_from_the_ones_they_replace(incomplete_accounts, monkeypatch):
    from downstream.downloader.core.api.auth_policy import validate_server_accounts

    root, accounts = incomplete_accounts
    validate_server_accounts()
    replacement = dict(accounts)
    monkeypatch.setattr(config, "serve", {"server_accounts": replacement})
    with monkeypatch.context() as patch:
        deny_stat(patch, root)
        validate_server_accounts()
    services.discover_services()
    assert replacement == {"BACK": True, "FOO": True}
    assert accounts["TYPO"] is True


@pytest.mark.parametrize("read", ["validation", "lookup"])
def test_account_read_can_finish_during_recovery(incomplete_accounts, monkeypatch, read):
    from downstream.downloader.core.api.auth_policy import server_account_spec, validate_server_accounts

    _, accounts = incomplete_accounts
    validate_server_accounts()
    get_tag = services.Services.get_tag

    def recover(value):
        if value == ("FOO" if read == "validation" else "BACK"):
            monkeypatch.setattr(services.Services, "get_tag", get_tag)
            services.discover_services()
        return get_tag(value)

    monkeypatch.setattr(services.Services, "get_tag", recover)
    if read == "validation":
        assert validate_server_accounts() is accounts
    else:
        assert server_account_spec("FOO") is True
    assert accounts == {"BACK": True, "FOO": True}


def test_non_strict_startup_keeps_account_deferrals_on_later_error(incomplete_accounts, caplog):
    from downstream.downloader.core.server_runtime import ServerRuntime, ServerRuntimeOptions

    _, accounts = incomplete_accounts
    accounts["BAD"] = False
    runtime = ServerRuntime(ServerRuntimeOptions(), strict_startup=False, sync_live_config=False)
    assert "server_accounts.BAD" in caplog.text
    assert runtime.server_accounts["TYPO"] is True
    services.discover_services()
    assert runtime.server_accounts == {"BACK": True, "FOO": True, "BAD": False}


@pytest.mark.parametrize("readable", [False, True])
def test_account_recheck_does_not_fetch_again_under_the_reload_lock(incomplete_accounts, monkeypatch, caplog, readable):
    from downstream.downloader.core.api.auth_policy import validate_server_accounts

    _, accounts = incomplete_accounts
    validate_server_accounts()
    repo = services.repos_base() / "github.com__owner__empty"
    repo.mkdir(parents=True)
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (repo, []))

    def resolve(*args, **kwargs):
        pytest.fail("a deferred account check must not trigger a second fetch")

    with monkeypatch.context() as patch:
        patch.setattr(config.directories, "services", [*config.directories.services, "owner/empty"])
        patch.setattr(services, "resolve_service_repo", resolve)
        if not readable:
            deny_stat(patch, repo)
        [result] = services.refresh_and_reload()
    if readable:
        assert accounts == {"BACK": True, "FOO": True}
    else:
        assert accounts == {"BACK": True, "TYPO": True, "FOO": True}
        assert result["folder_errors"] and repo.name not in caplog.text
