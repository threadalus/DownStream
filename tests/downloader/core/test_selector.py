from types import SimpleNamespace

import pytest

from downstream.downloader.core.utils import selector


@pytest.mark.parametrize(
    ("unix", "windows", "expected"),
    [
        ("e", b"e", "EXPAND"),
        ("E", b"E", "EXPAND_ALL"),
        ("K", b"K", "UP"),
        ("\n", b"\r", "ENTER"),
        ("\x1b[D", b"\xe0K", "LEFT"),
        ("\x1b[B", b"\x00P", "DOWN"),
        ("\x03", b"\x1b", "CANCEL"),
        ("?", b"?", None),
    ],
)
def test_selector_keys_on_both_platforms(monkeypatch, unix, windows, expected):
    control = selector.Selector(["item"])
    monkeypatch.setattr(selector.click, "getchar", lambda: unix)
    assert control.get_input_unix() == expected

    keys = iter(windows)
    monkeypatch.setitem(selector.sys.modules, "msvcrt", SimpleNamespace(getch=lambda: bytes([next(keys)])))
    monkeypatch.setattr(selector, "sys", SimpleNamespace(platform="win32"))
    assert control.get_input_windows() == expected
