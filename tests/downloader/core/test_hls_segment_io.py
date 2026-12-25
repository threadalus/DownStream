"""FFmpeg concat lists must use UTF-8 even when the OS locale cannot encode a segment path."""

from __future__ import annotations

import codecs
import subprocess
from pathlib import Path

import pytest

from downstream.downloader.core.manifests import HLS


def test_concat_list_is_written_as_utf8(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-ASCII segment path must not depend on the OS codepage."""
    save_dir = tmp_path / "Ünshackle тест" / "Subtitle_segments"
    save_dir.mkdir(parents=True)
    segments = []
    for i in range(2):
        segment = save_dir / f"{i:05}.vtt"
        segment.write_bytes(b"\x00" * 8)
        segments.append(segment)

    encodings: list[object] = []
    real_write_text = Path.write_text

    def spy_write_text(self, data, encoding=None, *args, **kwargs):
        encodings.append(encoding)
        return real_write_text(self, data, *args, encoding=encoding, **kwargs)

    seen: list[bytes] = []

    def fake_run(args, **kwargs):
        seen.append(Path(args[args.index("-i") + 1]).read_bytes())
        raise subprocess.CalledProcessError(1, args, output="", stderr="")

    monkeypatch.setattr(Path, "write_text", spy_write_text)
    monkeypatch.setattr("downstream.downloader.core.manifests.hls.binaries.FFMPEG", Path("ffmpeg"))
    monkeypatch.setattr("downstream.downloader.core.manifests.hls.subprocess.run", fake_run)

    HLS.merge_segments(segments=segments, save_path=save_dir.parent / "Subtitle.vtt")

    assert encodings, "the concat list was never written"
    assert all(e is not None and codecs.lookup(e).name == "utf-8" for e in encodings), (
        f"the concat list was written in the OS locale encoding: {encodings}"
    )
    assert seen and seen[0].decode("utf-8") == "\n".join(f"file '{s.absolute()}'" for s in segments)
