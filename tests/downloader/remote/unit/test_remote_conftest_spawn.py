"""Regression test for live serve_url spawning in tests/downloader/remote/conftest.py."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_serve_url_spawns_downstream_dl_from_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    conftest_path = Path(__file__).resolve().parents[1] / "conftest.py"
    spec = importlib.util.spec_from_file_location("_remote_conftest_under_test", conftest_path)
    assert spec is not None and spec.loader is not None
    conftest_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest_mod)

    captured: dict[str, object] = {}

    class FakeProc:
        def terminate(self) -> None:
            captured["terminated"] = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            captured["killed"] = True

    def fake_popen(cmd: list[str], **kwargs: object) -> FakeProc:
        captured["cmd"] = cmd
        captured["cwd"] = kwargs.get("cwd")
        return FakeProc()

    monkeypatch.setattr(conftest_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(conftest_mod, "wait_for_health", lambda _url, _key, timeout=60: True)
    monkeypatch.setattr(conftest_mod, "free_port", lambda: 18786)

    opts = {
        "--live": True,
        "--spawn-serve": "always",
        "--server-url": "",
        "--secret-key": "",
    }
    request = SimpleNamespace(config=SimpleNamespace(getoption=lambda key: opts[key]))
    gen = conftest_mod.server_url._get_wrapped_function()(request)
    url = next(gen)
    assert url == "http://127.0.0.1:18786"
    with pytest.raises(StopIteration):
        next(gen)

    cmd = captured["cmd"]
    cwd = captured["cwd"]
    assert isinstance(cmd, list)
    assert cmd[:4] == ["uv", "run", "downstream-dl", "serve"]
    assert isinstance(cwd, Path) and (cwd / "pyproject.toml").is_file()
