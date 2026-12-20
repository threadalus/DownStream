"""A service reload may replace classes only for the test that requested it."""

import sys
from importlib import import_module
from pathlib import Path

import pytest

import downstream.services as providers
from downstream.downloader.core import services
from downstream.downloader.core.config import config
from downstream.services.PMTP import pairing


@pytest.fixture(scope="module")
def collected_provider():
    # The module fixture outlives the function fixtures that isolate the reload.
    package = providers.PMTP
    original = package.PMTP
    registered = services.MODULES.get("PMTP")
    yield package, original
    assert providers.PMTP is package
    assert providers.PMTP.PMTP is original
    assert providers.PMTP.pairing is pairing
    assert import_module("downstream.services.PMTP") is package
    assert import_module("downstream.services.PMTP.pairing") is pairing
    assert services.MODULES.get("PMTP") is registered


def test_real_reload_replaces_the_package_and_its_helpers(collected_provider):
    package, original = collected_provider
    assert services.reload_services({"PMTP"}) == []
    assert providers.PMTP is not package
    assert providers.PMTP.PMTP is not original
    assert services.MODULES["PMTP"] is providers.PMTP.PMTP
    assert providers.PMTP.pairing.DevicePairing is not pairing.DevicePairing


@pytest.fixture(scope="class")
def loader_state():
    # Each standalone test gets an outer scope that can check function teardown.
    names = ("SERVICES", "MODULES", "ALIASES", "LOAD_ERRORS", "PENDING", "PENDING_SINCE", "DIRTY_REPOS")
    before = {}
    for name in names:
        value = getattr(services, name)
        before[name] = value, value.copy()
    logged = services.SUMMARY_LOGGED
    yield
    for name, (container, contents) in before.items():
        assert getattr(services, name) is container
        assert container == contents, name
    assert services.SUMMARY_LOGGED is logged
    assert "downstream.services.TEMP764" not in sys.modules
    assert "helper764" not in sys.modules
    assert "helper764.child" not in sys.modules


@pytest.mark.parametrize("operation", ["failed", "add_remove", "direct"])
def test_override_helpers_do_not_outlive_the_loader(loader_state, tmp_path, monkeypatch, operation):
    helper = tmp_path / "helper764"
    helper.mkdir()
    (helper / "__init__.py").touch()
    (helper / "child.py").write_text("VALUE = 764")
    init = tmp_path / "TEMP764" / "__init__.py"
    init.parent.mkdir()
    body = "raise RuntimeError('broken')" if operation == "failed" else "class TEMP764: pass"
    init.write_text(f"import helper764.child\n{body}\n")
    monkeypatch.setattr(config.directories, "services", [tmp_path])
    if operation == "direct":
        assert services.load_service(init) is providers.TEMP764.TEMP764
    elif operation == "failed":
        assert "TEMP764: failed to import" in services.reload_services({"TEMP764"})[0]
    else:
        assert services.reload_services({"TEMP764"}) == []
        assert services.MODULES["TEMP764"] is providers.TEMP764.TEMP764
        init.unlink()
        assert services.reload_services({"TEMP764"}) == []
        assert not hasattr(providers, "TEMP764")
    assert sys.modules["helper764.child"].VALUE == 764


def test_busy_refresh_without_a_package_swap(loader_state, monkeypatch):
    monkeypatch.setattr(services, "repo_specs", lambda: ["owner/repo"])
    monkeypatch.setattr(services, "refresh_repo", lambda spec: (Path("repo"), ["~TEMP764"]))
    assert services.refresh_and_reload(busy={"TEMP764"})[0]["deferred"] == ["TEMP764"]
    assert "TEMP764" in services.PENDING
    assert "TEMP764" in services.PENDING_SINCE


def test_missing_reload_preserves_loader_diagnostics(loader_state, tmp_path, monkeypatch):
    def dirty(spec, force):
        raise services.DirtyServiceRepo(tmp_path, spec)

    services.SUMMARY_LOGGED = not services.SUMMARY_LOGGED
    monkeypatch.setattr(services, "resolve_service_repo", dirty)
    monkeypatch.setattr(config.directories, "services", ["owner/repo"])
    assert services.reload_services({"TEMP764"}) == []
    assert services.SERVICES == []
    assert services.DIRTY_REPOS == ["github.com/owner/repo"]


@pytest.fixture(scope="class")
def unloaded_provider():
    name = "downstream.services.TEN"
    with pytest.MonkeyPatch.context() as patch:
        patch.delattr(providers, "TEN", raising=False)
        patch.delitem(sys.modules, name, raising=False)
        loaded = []
        yield loaded
        assert providers.TEN is loaded[0]
        assert import_module(name) is loaded[0]


def test_normal_lazy_import_survives_teardown(unloaded_provider):
    unloaded_provider.append(import_module("downstream.services.TEN"))
