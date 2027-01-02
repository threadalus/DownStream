"""FFmpeg output and preview tests for crop and range."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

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


@pytest.mark.parametrize(
    ("args", "flag", "label"),
    [([], "0", "limited"), (["--full"], "1", "full")],
)
def test_range_writes_codec_specific_files_in_natural_order(tmp_path, monkeypatch, args, flag, label):
    for name in ("part10.mkv", "part2.mp4", "part3.txt"):
        (tmp_path / name).touch()
    tracks = {
        "part2": SimpleNamespace(commercial_name="AVC", language=None),
        "part10": SimpleNamespace(commercial_name="HEVC", language="en"),
    }
    monkeypatch.setattr(util_cmd.MediaInfo, "parse", lambda p: SimpleNamespace(video_tracks=[tracks[p.stem]]))
    monkeypatch.setattr(util_cmd.binaries, "FFMPEG", Path("ffmpeg"))
    popen = Mock(side_effect=_FakePopen)
    monkeypatch.setattr(util_cmd.subprocess, "Popen", popen)

    result = CliRunner().invoke(util_cmd.range_, [str(tmp_path), *args])

    assert result.exit_code == 0, result.output
    assert [call.args[0][-2:] for call in popen.call_args_list] == [
        [f"h264_metadata=video_full_range_flag={flag}", str(tmp_path / f"part2.range.{label}.h264")],
        [f"hevc_metadata=video_full_range_flag={flag}", str(tmp_path / f"part10.en.range.{label}.h265")],
    ]


@pytest.mark.parametrize("player", ["MPV", "FFPlay", None])
@pytest.mark.parametrize(("command", "args"), [(util_cmd.crop, ["21:9"]), (util_cmd.range_, ["--full"])])
def test_preview_releases_ffmpeg_pipe_even_without_a_player(tmp_path, monkeypatch, player, command, args):
    track = SimpleNamespace(commercial_name="HEVC", width=1920, height=1080)
    monkeypatch.setattr(util_cmd.MediaInfo, "parse", lambda p: SimpleNamespace(video_tracks=[track]))
    monkeypatch.setattr(util_cmd.binaries, "FFMPEG", Path("ffmpeg"))
    monkeypatch.setattr(util_cmd.binaries, "MPV", "mpv" if player == "MPV" else None)
    monkeypatch.setattr(util_cmd.binaries, "FFPlay", "ffplay" if player else None)
    ffmpeg = Mock()
    popen = Mock(side_effect=[ffmpeg, Mock()])
    monkeypatch.setattr(util_cmd.subprocess, "Popen", popen)

    result = CliRunner().invoke(command, [str(tmp_path / "video.mkv"), *args, "--preview"])

    assert popen.call_args_list[0].args[0][-3:] == ["-f", "mpegts", "-"]
    if player:
        assert result.exit_code == 0, result.output
        popen.assert_called_with((player.lower(), "-"), stdin=ffmpeg.stdout)
    else:
        assert result.exit_code == 1
        assert "MPV/FFplay executables weren't found" in result.output
    ffmpeg.stdout.close.assert_called_once_with()
    ffmpeg.wait.assert_called_once_with()
