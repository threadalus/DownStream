"""Self-check for ``assert_fragments_decrypted``: after decryption every moof must have lost
its standard senc. A survivor means the tool silently skipped that fragment (the
tfhd.sample_description_index ceiling bug), which the moov-scoped has_encrypted_sample_entry
structurally cannot see. A leftover PIFF uuid survives a good decrypt too, because content
shipping both boxes keeps it: a decrypter detaches only the atom it consumed.
The guard never reads mdat, so stray byte runs there leave it unmoved.

Run: uv run pytest tests/tracks/test_fragment_decrypted.py
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest

from downstream.downloader.core.manifests.ism_init import PIFF_SENC_UUID
from downstream.downloader.core.tracks import track as track_module
from downstream.downloader.core.tracks.track import DecryptionCheck, assert_fragments_decrypted
from downstream.downloader.core.utilities import close_debug_logger, init_debug_logger


@pytest.fixture
def debug_log(tmp_path: Path):
    path = tmp_path / "debug.jsonl"
    init_debug_logger(log_path=path, enabled=True)
    yield path
    close_debug_logger()


def read_log_entries(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def box(fmt: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(payload)) + fmt + payload


def senc(sample_count: int = 4) -> bytes:
    return box(b"senc", b"\x00" * 4 + struct.pack(">I", sample_count) + b"\x00" * (8 * sample_count))


def piff_senc(sample_count: int = 4) -> bytes:
    body = PIFF_SENC_UUID + b"\x00" * 4 + struct.pack(">I", sample_count) + b"\x00" * (8 * sample_count)
    return box(b"uuid", body)


def moof(*children: bytes, sdi: int = 1) -> bytes:
    tfhd = box(b"tfhd", b"\x00\x00\x00\x02" + struct.pack(">II", 1, sdi))  # sample-description-index-present
    return box(b"moof", box(b"mfhd", b"\x00" * 8) + box(b"traf", tfhd + b"".join(children)))


FTYP = box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2")
MOOV = box(b"moov", box(b"mvex", box(b"trex", b"\x00" * 24)))
MDAT = box(b"mdat", b"\x00" * 64)
# a compressed payload can contain anything, including plausible-looking box runs
STRAY = box(b"mdat", struct.pack(">I", 64) + b"senc" + b"\xbe\xef" * 8 + PIFF_SENC_UUID)


def write(tmp_path: Path, name: str, *boxes: bytes) -> Path:
    f = tmp_path / name
    f.write_bytes(b"".join(boxes))
    return f


def test_all_fragments_decrypted_passes(tmp_path: Path) -> None:
    f = write(tmp_path, "clean.mp4", FTYP, MOOV, moof(), MDAT, moof(sdi=2), MDAT)
    assert assert_fragments_decrypted(f) is DecryptionCheck.CLEAN


def test_surviving_senc_raises(tmp_path: Path) -> None:
    # the real bug: fragment 1 (index 1) decrypted, the rest (index 2) silently skipped
    boxes = [FTYP, MOOV, moof(), MDAT]
    for _ in range(3):
        boxes += [moof(senc(), sdi=2), MDAT]
    f = write(tmp_path, "skipped.mp4", *boxes)
    with pytest.raises(ValueError, match=r"3/4 fragment"):
        assert_fragments_decrypted(f)


def test_leftover_piff_uuid_after_senc_removed_does_not_raise(tmp_path: Path) -> None:
    # live DASH shape: the traf shipped senc+saiz+saio plus a duplicate PIFF uuid. mp4decrypt
    # consumed senc, detached senc/saiz/saio, and left the uuid on a fully decrypted fragment.
    boxes = [FTYP, MOOV]
    for _ in range(3):
        boxes += [moof(piff_senc()), MDAT]
    f = write(tmp_path, "piff_leftover.mp4", *boxes)
    assert assert_fragments_decrypted(f) is DecryptionCheck.CLEAN


def test_stray_senc_bytes_in_mdat_ignored(tmp_path: Path) -> None:
    f = write(tmp_path, "stray.mp4", FTYP, MOOV, moof(), STRAY, moof(sdi=2), STRAY)
    assert assert_fragments_decrypted(f) is DecryptionCheck.CLEAN


def test_senc_bytes_inside_trun_payload_ignored(tmp_path: Path) -> None:
    # a trun sample entry spelling "senc" after a size-looking duration; only a byte scan bites
    trun = box(b"trun", b"\x00\x00\x03\x01" + struct.pack(">I", 2) + struct.pack(">I", 512) + b"senc")
    f = write(tmp_path, "trun.mp4", FTYP, MOOV, moof(trun), MDAT)
    assert assert_fragments_decrypted(f) is DecryptionCheck.CLEAN


def test_empty_senc_on_clear_fragment_ignored(tmp_path: Path) -> None:
    # sample_count 0 marks a fragment with no protected samples, so the guard ignores it
    f = write(tmp_path, "empty.mp4", FTYP, MOOV, moof(senc(sample_count=0)), MDAT)
    assert assert_fragments_decrypted(f) is DecryptionCheck.CLEAN


def senc_override(sample_count: int) -> bytes:
    # flags&1 => AlgorithmID(3) + IV_size(1) + KID(16) precede sample_count
    head = b"\x00\x00\x00\x01" + b"\x00\x00\x08" + b"\x08" + b"\xaa" * 16
    return box(b"senc", head + struct.pack(">I", sample_count) + b"\x00" * (8 * sample_count))


def test_override_flag_shifts_sample_count_offset(tmp_path: Path) -> None:
    clear = write(tmp_path, "ovr_clear.mp4", FTYP, MOOV, moof(senc_override(0)), MDAT)
    assert assert_fragments_decrypted(clear) is DecryptionCheck.CLEAN
    f = write(tmp_path, "ovr.mp4", FTYP, MOOV, moof(senc_override(5)), MDAT)
    with pytest.raises(ValueError, match=r"1/1 fragment"):
        assert_fragments_decrypted(f)


def test_senc_outside_traf_ignored(tmp_path: Path) -> None:
    # a decrypted moof whose only "senc" sits in a sibling box outside any traf
    f = write(tmp_path, "sibling.mp4", FTYP, MOOV, box(b"moof", box(b"mfhd", b"\x00" * 8) + senc()), MDAT)
    assert assert_fragments_decrypted(f) is DecryptionCheck.CLEAN


def test_undersized_largesize_box_does_not_desync_walk(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, debug_log: Path
) -> None:
    # size==1 reads a 16-byte header, so a largesize of 12 clears the 8-byte floor but
    # still stalls the cursor onto payload; only a header-aware floor catches it
    runt = struct.pack(">I", 1) + b"free" + struct.pack(">Q", 12)
    f = write(tmp_path, "runt.mp4", FTYP, MOOV, runt, moof(senc()), MDAT, moof(senc()), MDAT)
    with caplog.at_level("WARNING"):
        result = assert_fragments_decrypted(f)
    assert result is DecryptionCheck.UNPARSEABLE
    assert "malformed box size" in caplog.text
    events = [e for e in read_log_entries(debug_log) if e.get("operation") == "decrypt_fragments_unparseable"]
    assert len(events) == 1
    assert events[0]["level"] == "WARNING"
    assert events[0]["file"] == "runt.mp4"


def test_largesize_and_zero_size_boxes_walked(tmp_path: Path) -> None:
    frag = moof(senc())
    large = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + 64) + b"\x00" * 64
    trailing = struct.pack(">I", 0) + b"mdat" + b"\x00" * 64  # size 0 => runs to EOF
    f = write(tmp_path, "large.mp4", FTYP, MOOV, frag, large, trailing)
    with pytest.raises(ValueError, match=r"1/1 fragment"):
        assert_fragments_decrypted(f)


def test_malformed_box_size_warns_and_does_not_raise(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, debug_log: Path
) -> None:
    # failing open is deliberate, but the abort must be logged so it cannot pass as clean
    overrun = struct.pack(">I", 1 << 30) + b"free" + b"\x00" * 8
    f = write(tmp_path, "overrun.mp4", FTYP, MOOV, overrun, moof(senc()), MDAT)
    with caplog.at_level("WARNING"):
        result = assert_fragments_decrypted(f)
    assert result is DecryptionCheck.UNPARSEABLE
    assert "malformed box size" in caplog.text
    events = [e for e in read_log_entries(debug_log) if e.get("operation") == "decrypt_fragments_unparseable"]
    assert len(events) == 1
    assert events[0]["level"] == "WARNING"
    assert events[0]["file"] == "overrun.mp4"
    assert events[0]["reason"] == "malformed_box"


def test_surviving_senc_before_malformed_box_still_raises(tmp_path: Path, debug_log: Path) -> None:
    overrun = struct.pack(">I", 1 << 30) + b"free" + b"\x00" * 8
    f = write(tmp_path, "mixed.mp4", FTYP, MOOV, moof(senc()), MDAT, overrun)
    with pytest.raises(ValueError, match=r"1/1 fragment"):
        assert_fragments_decrypted(f)
    ops = [e.get("operation") for e in read_log_entries(debug_log)]
    assert "decrypt_fragments_unparseable" in ops
    assert "decrypt_fragments_still_encrypted" in ops


def test_truncated_box_header_returns_unparseable_and_logs_event(tmp_path: Path, debug_log: Path) -> None:
    truncated_large = struct.pack(">I", 1) + b"free" + b"\x00\x00"
    f = write(tmp_path, "trunc_large.mp4", FTYP, MOOV, truncated_large)
    assert assert_fragments_decrypted(f) is DecryptionCheck.UNPARSEABLE
    short_tail = write(tmp_path, "short_tail.mp4", FTYP, MOOV, b"\x00\x00\x00")
    assert assert_fragments_decrypted(short_tail) is DecryptionCheck.UNPARSEABLE
    events = [e for e in read_log_entries(debug_log) if e.get("operation") == "decrypt_fragments_unparseable"]
    assert len(events) == 2
    assert all(e["level"] == "WARNING" for e in events)


def test_missing_or_bogus_file_returns_unparseable_and_logs_event(tmp_path: Path, debug_log: Path) -> None:
    assert assert_fragments_decrypted(tmp_path / "nope.mp4") is DecryptionCheck.UNPARSEABLE
    assert assert_fragments_decrypted(write(tmp_path, "bogus.bin", b"\x00\x01\x02\x03not-an-mp4")) is (
        DecryptionCheck.UNPARSEABLE
    )
    truncated = write(tmp_path, "cut.mp4", FTYP, MOOV, moof(senc())[:20])
    assert assert_fragments_decrypted(truncated) is DecryptionCheck.UNPARSEABLE

    events = [e for e in read_log_entries(debug_log) if e.get("operation") == "decrypt_fragments_unparseable"]
    assert len(events) == 3
    assert [e["file"] for e in events] == ["nope.mp4", "bogus.bin", "cut.mp4"]
    assert all(e["level"] == "WARNING" for e in events)


def test_read_error_redacts_secrets_in_warning_and_log_event(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = write(tmp_path, "secret_read.mp4", FTYP, MOOV)
    captured: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(track_module, "log_event", lambda op, **kw: captured.append((op, kw)))
    home_dir = str(Path.home())

    def fail_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        raise OSError(
            f"failed reading {home_dir}/private/seg.mp4 "
            "https://user:supersecret@cdn.example/seg.mp4?token=mysecret "
            "Authorization: Bearer topsecret999"
        )

    monkeypatch.setattr(Path, "open", fail_open)

    with caplog.at_level("WARNING"):
        result = assert_fragments_decrypted(f)

    assert result is DecryptionCheck.UNPARSEABLE
    assert len(captured) == 1
    op, kwargs = captured[0]
    assert op == "decrypt_fragments_unparseable"
    assert kwargs["level"] == "WARNING"
    assert kwargs["file"] == "secret_read.mp4"
    assert kwargs["reason"] == "read_error"
    combined = f"{caplog.text}\n{kwargs}"
    for secret in ("supersecret", "mysecret", "topsecret999", home_dir):
        assert secret not in combined
