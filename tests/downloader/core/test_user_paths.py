import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from downstream.downloader.core.config import Config, config
from downstream.downloader.core.utils import user_paths
from downstream.migration import LEGACY_ENV_ALIASES


@pytest.mark.parametrize("xdg", ["unset", "explicit", "config-only", "data-only", "empty", "padded"])
@pytest.mark.skipif(sys.platform not in {"linux", "darwin"}, reason="Only Linux and macOS are supported")
def test_user_paths_preserve_existing_locations(tmp_path: Path, xdg: str) -> None:
    env = dict(os.environ, HOME=str(tmp_path))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "DOWNSTREAM_CONFIG_DIR", "DOWNSTREAM_DATA_DIR"):
        env.pop(name, None)
    config_root = tmp_path / ".config"
    data_root = tmp_path / ".local/share"
    if xdg == "explicit":
        config_root, data_root = tmp_path / "config", tmp_path / "data"
        env.update(XDG_CONFIG_HOME=str(config_root), XDG_DATA_HOME=str(data_root))
    elif xdg == "config-only":
        config_root = tmp_path / "config"
        env["XDG_CONFIG_HOME"] = str(config_root)
    elif xdg == "data-only":
        data_root = tmp_path / "data"
        env["XDG_DATA_HOME"] = str(data_root)
    elif xdg == "empty":
        config_root = data_root = Path()
        env.update(XDG_CONFIG_HOME="", XDG_DATA_HOME="")
    elif xdg == "padded":
        config_root, data_root = tmp_path / "config ", tmp_path / "data "
        env.update(XDG_CONFIG_HOME=str(config_root), XDG_DATA_HOME=str(data_root))
    if sys.platform == "darwin":
        config_root = data_root = tmp_path / "Library/Application Support"

    result = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "from downstream.downloader.core.config import USER_CONFIG_PATH; "
            "from downstream.downloader.core.binaries import user_binaries_dir; "
            "print(USER_CONFIG_PATH); print(user_binaries_dir)",
        ],
        env=env,
        text=True,
    )
    assert result.splitlines() == [
        str(config_root / "downstream/downstream.yaml"),
        str(data_root / "downstream/binaries"),
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="pwd is Unix-only")
def test_macos_user_dir_does_not_raise_without_home_or_passwd_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd

    from downstream.downloader.core.utils import user_paths

    monkeypatch.setattr(user_paths.sys, "platform", "darwin")
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", "/tmp/ignored-xdg")
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: (_ for _ in ()).throw(KeyError("missing uid")))

    assert user_paths._user_dir("XDG_CONFIG_HOME", "/tmp/ignored-default") == Path(
        "~/Library/Application Support/downstream"
    )


def test_tests_keep_the_downloader_out_of_the_user_folders() -> None:
    root = Path(os.environ["DOWNSTREAM_DATA_DIR"]).parent.resolve()
    assert root.name.startswith("downstream-tests-")
    assert root.is_relative_to(Path(tempfile.gettempdir()).resolve())
    real = [
        Path(user_paths._user_dir("XDG_DATA_HOME", user_paths._dirs.user_data_dir)).expanduser().resolve(),
        Path(user_paths._user_dir("XDG_CONFIG_HOME", user_paths._dirs.user_config_dir)).expanduser().resolve(),
    ]
    for directories in (Config._Directories, config.directories, Config().directories):
        for folder in (
            directories.data,
            directories.cache,
            directories.temp,
            directories.downloads,
            directories.user_configs,
        ):
            assert Path(folder).resolve().is_relative_to(root)
            assert not any(Path(folder).resolve().is_relative_to(path) for path in real)


def test_folders_exported_in_the_shell_stay_out_of_the_tests(tmp_path: Path) -> None:
    names = ("DOWNSTREAM_DATA_DIR", "DOWNSTREAM_CONFIG_DIR", "DOWNSTREAM_TEMP_DIR", "DOWNSTREAM_DOWNLOADS")
    shell = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    shell.update({alias: str(tmp_path / alias) for name in names for alias in (name, *LEGACY_ENV_ALIASES[name])})
    out = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"{__file__}::test_tests_keep_the_downloader_out_of_the_user_folders",
        ],
        env=shell,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stdout[-2000:]
    assert not any(tmp_path.iterdir())
