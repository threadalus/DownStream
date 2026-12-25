"""Regression tests for `downstream.downloader.commands.util.crop`."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from downstream.downloader.commands import util as util_cmd


class _FakePopen:
    def __init__(self, cmd: list[str], **_kwargs: object) -> None:
        self.cmd = cmd
        self.stdout = None

    def wait(self) -> int:
        return 0


@pytest.mark.parametrize(
    ("flag", "aspect", "expected_filter"),
    [
        ("--letter", "21:9", "h264_metadata=crop_left=0:crop_top=128:crop_right=0:crop_bottom=128"),
        ("--pillar", "4:3", "h264_metadata=crop_left=240:crop_top=0:crop_right=240:crop_bottom=0"),
    ],
)
def test_crop_computes_letterbox_and_pillarbox_aspect_ratio_correctly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    aspect: str,
    expected_filter: str,
) -> None:
    video_file = tmp_path / "sample.mkv"
    video_file.write_bytes(b"")
    track = SimpleNamespace(commercial_name="AVC", width=1920, height=1080, language="en")
    captured: list[list[str]] = []

    def fake_popen(cmd: list[str], **kwargs: object) -> _FakePopen:
        captured.append(cmd)
        return _FakePopen(cmd, **kwargs)

    monkeypatch.setattr(util_cmd.binaries, "FFMPEG", Path("ffmpeg"))
    monkeypatch.setattr(util_cmd.MediaInfo, "parse", lambda _p: SimpleNamespace(video_tracks=[track]))
    monkeypatch.setattr(util_cmd.subprocess, "Popen", fake_popen)

    result = CliRunner().invoke(util_cmd.crop, [str(video_file), aspect, flag])

    assert result.exit_code == 0, result.output
    assert len(captured) == 1
    cmd = captured[0]
    assert "-bsf:v" in cmd
    assert cmd[cmd.index("-bsf:v") + 1] == expected_filter
