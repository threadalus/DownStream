"""Verify that in-process service reloads stay isolated from later provider tests."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

import downstream.services as providers
from downstream.downloader.core import services
from downstream.services.DSNP import bootstrap as dsnp_bootstrap
from downstream.services.NF.playback import WebPlayback
from downstream.services.PMTP import pairing as pmtp_pairing
from downstream.services.SBS import pairing as sbs_pairing


class TestReloadBoundaryPreservesCollectedProviders:
    def test_in_process_reload_replaces_packages_and_helpers_inside_test(self) -> None:
        original_pmtp = sys.modules["downstream.services.PMTP"]
        original_sbs = sys.modules["downstream.services.SBS"]
        original_dsnp = sys.modules["downstream.services.DSNP"]
        original_nf = sys.modules["downstream.services.NF"]

        assert services.reload_services({"PMTP", "SBS", "DSNP", "NF"}) == []

        assert providers.PMTP is not original_pmtp
        assert providers.SBS is not original_sbs
        assert providers.DSNP is not original_dsnp
        assert providers.NF is not original_nf
        assert services.MODULES["PMTP"] is providers.PMTP.PMTP
        assert providers.PMTP.pairing.DevicePairing is not pmtp_pairing.DevicePairing

    @pytest.mark.parametrize(
        ("pairing_clock", "collected_module"),
        [
            ("downstream.services.PMTP.pairing", pmtp_pairing),
            ("downstream.services.SBS.pairing", sbs_pairing),
        ],
        indirect=["pairing_clock"],
        ids=["PMTP", "SBS"],
    )
    def test_pairing_clock_still_controls_collected_pairing_modules(
        self, pairing_clock: datetime, collected_module: ModuleType
    ) -> None:
        assert collected_module.datetime.now(UTC) == pairing_clock

    def test_dotted_patches_still_control_collected_dsnp_and_nf_offline(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        network_events: list[str] = []
        active = True

        def audit(event: str, _args: tuple[object, ...]) -> None:
            if active and event in ("socket.getaddrinfo", "socket.connect", "socket.sendto", "socket.gethostbyname"):
                network_events.append(event)
                raise AssertionError(f"offline provider test attempted network: {event}")

        sys.addaudithook(audit)
        try:
            from downstream.services.DSNP.auth import DsnpAuth

            seen_dsnp: list[object] = []
            monkeypatch.setattr(DsnpAuth, "authenticate", lambda self: seen_dsnp.append(self.session))
            dsnp_bootstrap.run_pairing({"session_file": str(tmp_path / "dsnp-session.json")})
            assert len(seen_dsnp) == 1

            cdm = SimpleNamespace(is_playready=True)
            with (
                patch("downstream.services.NF.playback.MslClient.handshake", return_value=SimpleNamespace()),
                patch("downstream.services.NF.playback.create_manifest_challenge") as widevine,
                patch("downstream.services.NF.playback.create_playready_manifest_challenge", return_value="pr-b64"),
            ):
                playback = WebPlayback.create(
                    session=SimpleNamespace(),  # type: ignore[arg-type]
                    cdm=cdm,
                    config={"endpoints": {"manifest": "https://nf.example.test/manifest"}, "profiles": {}},
                    netflix_id="a",
                    secure_netflix_id="b",
                    certificate=None,
                )
            widevine.assert_not_called()
            assert playback.playready_challenge == "pr-b64"
            assert network_events == []
        finally:
            active = False


@pytest.fixture(scope="class")
def later_provider() -> Iterator[list[ModuleType]]:
    saved_modules = {
        name: mod
        for name, mod in sys.modules.items()
        if name in ("HMAX", "downstream.services.HMAX") or name.startswith(("HMAX.", "downstream.services.HMAX."))
    }
    had_attr = hasattr(providers, "HMAX")
    saved_attr = getattr(providers, "HMAX", None)
    for name in list(saved_modules):
        sys.modules.pop(name, None)
    if had_attr:
        delattr(providers, "HMAX")

    imported: list[ModuleType] = []
    try:
        yield imported
        assert len(imported) == 1
        assert sys.modules.get("downstream.services.HMAX") is imported[0]
        assert getattr(providers, "HMAX", None) is imported[0]
    finally:
        for name in [
            n
            for n in sys.modules
            if n in ("HMAX", "downstream.services.HMAX") or n.startswith(("HMAX.", "downstream.services.HMAX."))
        ]:
            sys.modules.pop(name, None)
        sys.modules.update(saved_modules)
        if had_attr:
            providers.HMAX = saved_attr  # type: ignore[attr-defined]
        elif hasattr(providers, "HMAX"):
            delattr(providers, "HMAX")


class TestLazyOuterScopePreservation:
    def test_reload_preserves_outer_scope_lazy_import(self, later_provider: list[ModuleType]) -> None:
        first = importlib.import_module("downstream.services.HMAX")
        later_provider.append(first)

        assert services.reload_services({"HMAX"}) == []
        assert providers.HMAX is not first
        assert sys.modules["downstream.services.HMAX"] is not first


@pytest.fixture(scope="class")
def pending_state() -> Iterator[tuple[set[str], dict[str, float]]]:
    original_pending = services.PENDING
    original_since = services.PENDING_SINCE
    original_pending.add("MISSING764")
    original_since["MISSING764"] = 123.0
    try:
        yield original_pending, original_since
        assert services.PENDING is original_pending
        assert services.PENDING_SINCE is original_since
        assert "MISSING764" in services.PENDING
        assert services.PENDING_SINCE.get("MISSING764") == 123.0
    finally:
        original_pending.discard("MISSING764")
        original_since.pop("MISSING764", None)


@pytest.fixture(scope="class")
def fresh_helper_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("override_fresh")
    try:
        yield root
        assert "fresh_helper764" not in sys.modules
        assert "downstream.services.TEMPNEW764" not in sys.modules
        assert not hasattr(providers, "TEMPNEW764")
    finally:
        sys.modules.pop("fresh_helper764", None)
        sys.modules.pop("downstream.services.TEMPNEW764", None)
        if hasattr(providers, "TEMPNEW764"):
            delattr(providers, "TEMPNEW764")


@pytest.fixture(scope="class")
def replaced_helper_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    root = tmp_path_factory.mktemp("override_replaced")
    package = ModuleType("shared764")
    package.__path__ = [str(root / "shared764")]
    old_child = ModuleType("shared764.child")
    old_child.VALUE = 1  # type: ignore[attr-defined]
    package.child = old_child  # type: ignore[attr-defined]
    with pytest.MonkeyPatch.context() as patch_ctx:
        patch_ctx.setitem(sys.modules, "shared764", package)
        patch_ctx.setitem(sys.modules, "shared764.child", old_child)
        try:
            yield root
            assert sys.modules["shared764.child"] is old_child
            assert package.child is old_child  # type: ignore[attr-defined]
        finally:
            sys.modules.pop("downstream.services.TEMPREPL764", None)
            if hasattr(providers, "TEMPREPL764"):
                delattr(providers, "TEMPREPL764")


class TestRegistryAndOverrideHelperCleanup:
    def test_reload_restores_registries_without_provider_attribute_change(
        self, pending_state: tuple[set[str], dict[str, float]]
    ) -> None:
        del pending_state
        assert services.reload_services({"MISSING764"}) == []
        assert "MISSING764" not in services.PENDING
        assert "MISSING764" not in services.PENDING_SINCE

    def test_override_removes_newly_imported_sibling_helper(self, fresh_helper_root: Path) -> None:
        (fresh_helper_root / "fresh_helper764.py").write_text("VALUE = 1\n", encoding="utf-8")
        init = fresh_helper_root / "TEMPNEW764" / "__init__.py"
        init.parent.mkdir()
        init.write_text(
            "import fresh_helper764\nclass TEMPNEW764:\n    VALUE = fresh_helper764.VALUE\n",
            encoding="utf-8",
        )

        loaded = services.load_service(init)
        assert loaded.VALUE == 1
        assert "fresh_helper764" in sys.modules

    def test_override_restores_replaced_preexisting_sibling_helper(self, replaced_helper_root: Path) -> None:
        helper = replaced_helper_root / "shared764"
        helper.mkdir()
        (helper / "child.py").write_text("VALUE = 764\n", encoding="utf-8")
        init = replaced_helper_root / "TEMPREPL764" / "__init__.py"
        init.parent.mkdir()
        init.write_text(
            "import sys\n"
            "del sys.modules['shared764.child']\n"
            "import shared764.child\n"
            "class TEMPREPL764:\n"
            "    VALUE = shared764.child.VALUE\n",
            encoding="utf-8",
        )

        loaded = services.load_service(init)
        assert loaded.VALUE == 764
        assert sys.modules["shared764.child"].VALUE == 764


@pytest.fixture(scope="class")
def custom_binary_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    from downstream.downloader.core import binaries

    root = tmp_path_factory.mktemp("override_binary")
    try:
        yield root
        assert "CUSTOM764" not in binaries.__dict__["__binaries"]
        assert "CUSTOM764" not in binaries._registered_binaries
        assert "CUSTOM764" not in binaries.__dict__
    finally:
        binaries.__dict__["__binaries"].pop("CUSTOM764", None)
        binaries._registered_binaries.pop("CUSTOM764", None)
        binaries.__dict__.pop("CUSTOM764", None)


@pytest.fixture(scope="class")
def custom_parent_attr_root(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, object]]:
    root = tmp_path_factory.mktemp("override_parent_attr")
    package = ModuleType("parent764")
    package.__path__ = [str(root / "parent764")]
    old_child = ModuleType("parent764.child")
    sentinel = object()
    package.child = sentinel  # type: ignore[attr-defined]
    with pytest.MonkeyPatch.context() as patch_ctx:
        patch_ctx.setitem(sys.modules, "parent764", package)
        patch_ctx.setitem(sys.modules, "parent764.child", old_child)
        try:
            yield root, sentinel
            assert sys.modules["parent764.child"] is old_child
            assert package.child is sentinel  # type: ignore[attr-defined]
        finally:
            sys.modules.pop("downstream.services.TEMPPARENT764", None)
            if hasattr(providers, "TEMPPARENT764"):
                delattr(providers, "TEMPPARENT764")


@pytest.fixture(scope="class")
def symlink_and_delete_roots(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, Path, ModuleType]]:
    override_root = tmp_path_factory.mktemp("override_symlink")
    outside_root = tmp_path_factory.mktemp("outside_symlink_target")
    deleted_mod = ModuleType("deleted_helper764")
    with pytest.MonkeyPatch.context() as patch_ctx:
        patch_ctx.setitem(sys.modules, "deleted_helper764", deleted_mod)
        try:
            yield override_root, outside_root, deleted_mod
            assert "symlink_helper764" not in sys.modules
            assert sys.modules.get("deleted_helper764") is deleted_mod
        finally:
            sys.modules.pop("symlink_helper764", None)
            sys.modules.pop("downstream.services.TEMPSYM764", None)
            if hasattr(providers, "TEMPSYM764"):
                delattr(providers, "TEMPSYM764")


class TestExtendedReloadIsolation:
    def test_reload_restores_registered_custom_binaries(
        self, custom_binary_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from downstream.downloader.core import binaries
        from downstream.downloader.core.config import config

        init = custom_binary_root / "TEMPBIN764" / "__init__.py"
        init.parent.mkdir()
        init.write_text(
            "class TEMPBIN764:\n"
            "    @staticmethod\n"
            "    def get_binaries():\n"
            "        return [{'name': 'CUSTOM764', 'candidates': ('custom764-bin',), 'desc': 'temp tool'}]\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(config.directories, "services", [custom_binary_root, config.directories.builtin_services])

        assert services.reload_services({"TEMPBIN764"}) == []
        assert "CUSTOM764" in binaries._registered_binaries
        assert "CUSTOM764" in binaries.__dict__["__binaries"]
        assert getattr(binaries, "CUSTOM764", None) is None
        assert "CUSTOM764" in binaries.__dict__

    def test_override_restores_distinct_preexisting_parent_attribute(
        self, custom_parent_attr_root: tuple[Path, object]
    ) -> None:
        root, sentinel = custom_parent_attr_root
        helper = root / "parent764"
        helper.mkdir()
        (helper / "child.py").write_text("VALUE = 99\n", encoding="utf-8")
        init = root / "TEMPPARENT764" / "__init__.py"
        init.parent.mkdir()
        init.write_text(
            "import sys\n"
            "del sys.modules['parent764.child']\n"
            "import parent764.child\n"
            "class TEMPPARENT764:\n"
            "    VALUE = parent764.child.VALUE\n",
            encoding="utf-8",
        )

        loaded = services.load_service(init)
        assert loaded.VALUE == 99
        assert sys.modules["parent764"].child is not sentinel

    def test_override_cleans_symlinked_helper_and_restores_deleted_module(
        self, symlink_and_delete_roots: tuple[Path, Path, ModuleType]
    ) -> None:
        override_root, outside_root, _deleted_mod = symlink_and_delete_roots
        target = outside_root / "real_helper.py"
        target.write_text("VALUE = 42\n", encoding="utf-8")
        (override_root / "symlink_helper764.py").symlink_to(target)
        init = override_root / "TEMPSYM764" / "__init__.py"
        init.parent.mkdir()
        init.write_text(
            "import sys\n"
            "import symlink_helper764\n"
            "del sys.modules['deleted_helper764']\n"
            "class TEMPSYM764:\n"
            "    VALUE = symlink_helper764.VALUE\n",
            encoding="utf-8",
        )

        loaded = services.load_service(init)
        assert loaded.VALUE == 42
        assert "symlink_helper764" in sys.modules
        assert "deleted_helper764" not in sys.modules
