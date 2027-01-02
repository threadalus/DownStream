"""Tests for the in-process cbcs decrypt (``downstream.downloader.core.drm.cbcs.decrypt_file``)."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

import pytest

from tests.downloader.core.test_kid_windows import A, box, full, movie
from downstream.downloader.core.drm import cbcs


def cbcs_track(path: Path) -> bytes:
    """Write a cbcs track with one protected sample entry and no fragments, and return its bytes."""
    tenc = full(b"tenc", b"\x00\x00\x01\x00" + A.bytes + b"\x10" + bytes(16), version=1)
    schm = full(b"schm", b"cbcs" + struct.pack(">I", 0x10000))
    entry = box(b"encv", bytes(78), box(b"sinf", box(b"frma", b"avc1"), schm, box(b"schi", tenc)))
    data = movie(entry) + box(b"mdat", bytes(16))
    path.write_bytes(data)
    return data


def test_decrypt_replaces_the_input(tmp_path: Path) -> None:
    path = tmp_path / "track.mp4"
    cbcs_track(path)

    cbcs.decrypt_file(path, lambda track, entry: bytes(16))

    assert b"encv" not in path.read_bytes()
    assert list(tmp_path.iterdir()) == [path]


def refuse_replace(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Path, target: Path) -> None:
        raise PermissionError(target)

    monkeypatch.setattr(Path, "replace", refuse)


def fail_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any) -> None:
        raise ValueError("bad moov")

    monkeypatch.setattr(cbcs, "strip_moov_protection", fail)


@pytest.mark.parametrize(
    ("break_step", "raises"),
    [pytest.param(fail_rewrite, ValueError, id="rewrite"), pytest.param(refuse_replace, PermissionError, id="replace")],
)
def test_a_failed_decrypt_keeps_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, break_step: Any, raises: type[BaseException]
) -> None:
    path = tmp_path / "track.mp4"
    original = cbcs_track(path)
    break_step(monkeypatch)

    with pytest.raises(raises):
        cbcs.decrypt_file(path, lambda track, entry: bytes(16))

    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def _encrypt_cbc(key: bytes, iv: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(data) + enc.finalize()


def test_decrypt_file_streams_multiple_fragments_without_full_copy(tmp_path: Path) -> None:
    """Multi-fragment, multi-sample cbcs file decrypts byte-for-byte in a single streaming pass."""
    key = bytes(range(16))
    iv = bytes(range(16, 32))
    tenc = full(b"tenc", b"\x00\x00\x01\x00" + A.bytes + b"\x10" + iv, version=1)
    schm = full(b"schm", b"cbcs" + struct.pack(">I", 0x10000))
    entry = box(b"enca", bytes(28), box(b"sinf", box(b"frma", b"mp4a"), schm, box(b"schi", tenc)))
    head = movie(entry)

    samples = [bytes((i * 17 + j) % 256 for j in range(64 + (i % 3) * 5)) for i in range(6)]
    frags = bytearray()
    for frag_idx in range(3):
        s0, s1 = samples[frag_idx * 2], samples[frag_idx * 2 + 1]
        c0 = _encrypt_cbc(key, iv, s0[: (len(s0) // 16) * 16]) + s0[(len(s0) // 16) * 16 :]
        c1 = _encrypt_cbc(key, iv, s1[: (len(s1) // 16) * 16]) + s1[(len(s1) // 16) * 16 :]
        tfhd = full(b"tfhd", struct.pack(">II", 1, 1), flags=0x020002)
        senc = full(b"senc", struct.pack(">I", 2))
        trun_stub = full(b"trun", struct.pack(">IiII", 2, 0, len(c0), len(c1)), flags=0x000201)
        moof_stub = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun_stub, senc))
        trun = full(b"trun", struct.pack(">IiII", 2, len(moof_stub) + 8, len(c0), len(c1)), flags=0x000201)
        moof = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun, senc))
        frags.extend(moof)
        frags.extend(box(b"mdat", c0 + c1))

    path = tmp_path / "multi.mp4"
    path.write_bytes(head + bytes(frags))

    cbcs.decrypt_file(path, lambda _track, _entry: key)

    out = path.read_bytes()
    assert b"enca" not in out and b"mp4a" in out
    assert b"senc" not in out
    mdats: list[bytes] = []
    with path.open("rb") as fh:
        for btype, hdr, start, size in cbcs._top_level(fh):
            if btype == b"mdat":
                fh.seek(start + hdr)
                mdats.append(fh.read(size - hdr))
    assert mdats == [samples[0] + samples[1], samples[2] + samples[3], samples[4] + samples[5]]


def test_decrypt_file_handles_pattern_subsamples_and_sample_decrypter(tmp_path: Path) -> None:
    """Pattern 1:9 subsamples and external SampleDecrypter callbacks produce exact plaintexts."""
    key = bytes(range(32, 48))
    iv = bytes(range(48, 64))
    # 1:9 pattern (crypt=1, skip=9 => 0x19)
    tenc = full(b"tenc", b"\x00\x19\x01\x00" + A.bytes + b"\x10" + iv, version=1)
    schm = full(b"schm", b"cbcs" + struct.pack(">I", 0x10000))
    entry = box(b"encv", bytes(78), box(b"sinf", box(b"frma", b"avc1"), schm, box(b"schi", tenc)))
    head = movie(entry)

    # Clear 10 bytes + 320 protected bytes (two 16-byte encrypted stripes at +0 and +160)
    plain = bytearray(bytes((i * 13 + 7) % 256 for i in range(330)))
    cipher = bytearray(plain)
    stripes = bytes(cipher[10:26]) + bytes(cipher[170:186])
    enc_stripes = _encrypt_cbc(key, iv, stripes)
    cipher[10:26] = enc_stripes[:16]
    cipher[170:186] = enc_stripes[16:32]

    tfhd = full(b"tfhd", struct.pack(">II", 1, 1), flags=0x020002)
    senc = full(b"senc", struct.pack(">IHHI", 1, 1, 10, 320), flags=0x2)
    trun_stub = full(b"trun", struct.pack(">IiI", 1, 0, len(cipher)), flags=0x000201)
    moof_stub = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun_stub, senc))
    trun = full(b"trun", struct.pack(">IiI", 1, len(moof_stub) + 8, len(cipher)), flags=0x000201)
    moof = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun, senc))

    path = tmp_path / "pattern.mp4"
    path.write_bytes(head + moof + box(b"mdat", bytes(cipher)))
    cbcs.decrypt_file(path, lambda _track, _entry: key)

    with path.open("rb") as fh:
        mdat = next(
            (fh.seek(start + hdr) and False) or fh.read(size - hdr)
            for btype, hdr, start, size in cbcs._top_level(fh)
            if btype == b"mdat"
        )
    assert mdat == bytes(plain)

    # Full-sample cbcs with SampleDecrypter callback
    tenc_full = full(b"tenc", b"\x00\x00\x01\x00" + A.bytes + b"\x10" + iv, version=1)
    entry_full = box(b"enca", bytes(28), box(b"sinf", box(b"frma", b"mp4a"), schm, box(b"schi", tenc_full)))
    sample_plain = b"P" * 48 + b"tail"
    sample_cipher = _encrypt_cbc(key, iv, b"P" * 48) + b"tail"
    senc_full = full(b"senc", struct.pack(">I", 1))
    trun_f_stub = full(b"trun", struct.pack(">IiI", 1, 0, len(sample_cipher)), flags=0x000201)
    moof_f_stub = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun_f_stub, senc_full))
    trun_f = full(b"trun", struct.pack(">IiI", 1, len(moof_f_stub) + 8, len(sample_cipher)), flags=0x000201)
    moof_f = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun_f, senc_full))
    cb_path = tmp_path / "callback.mp4"
    cb_path.write_bytes(movie(entry_full) + moof_f + box(b"mdat", sample_cipher))

    def decrypter(blocks: list[bytes]) -> list[bytes]:
        return [cbcs._aes_cbc_decrypt(key, iv, b) for b in blocks]

    cbcs.decrypt_file(cb_path, lambda _track, _entry: decrypter)
    with cb_path.open("rb") as fh:
        cb_mdat = next(
            (fh.seek(start + hdr) and False) or fh.read(size - hdr)
            for btype, hdr, start, size in cbcs._top_level(fh)
            if btype == b"mdat"
        )
    assert cb_mdat == sample_plain


def test_decrypt_file_full_range_multiple_subsample_pairs(tmp_path: Path) -> None:
    """crypt_block=0 with multiple subsample pairs resets the IV independently per subsample."""
    key = bytes(range(64, 80))
    iv = bytes(range(80, 96))
    tenc = full(b"tenc", b"\x00\x00\x01\x00" + A.bytes + b"\x10" + iv, version=1)
    schm = full(b"schm", b"cbcs" + struct.pack(">I", 0x10000))
    entry = box(b"enca", bytes(28), box(b"sinf", box(b"frma", b"mp4a"), schm, box(b"schi", tenc)))
    head = movie(entry)

    # Two subsample pairs: (clear=5, protected=37) + (clear=7, protected=35).
    # Each protected range has 32 encrypted bytes (2 blocks) + partial clear tail, with IV reset per subsample.
    clear1 = b"HDR01"
    prot1_blocks = bytes((i * 11 + 3) % 256 for i in range(32))
    prot1_tail = b"tail1"
    clear2 = b"HEADER2"
    prot2_blocks = bytes((i * 19 + 5) % 256 for i in range(32))
    prot2_tail = b"end"

    plain = clear1 + prot1_blocks + prot1_tail + clear2 + prot2_blocks + prot2_tail
    cipher = (
        clear1
        + _encrypt_cbc(key, iv, prot1_blocks)
        + prot1_tail
        + clear2
        + _encrypt_cbc(key, iv, prot2_blocks)
        + prot2_tail
    )

    tfhd = full(b"tfhd", struct.pack(">II", 1, 1), flags=0x020002)
    senc = full(
        b"senc",
        struct.pack(
            ">IHHIHI",
            1,
            2,
            len(clear1),
            len(prot1_blocks) + len(prot1_tail),
            len(clear2),
            len(prot2_blocks) + len(prot2_tail),
        ),
        flags=0x2,
    )
    trun_stub = full(b"trun", struct.pack(">IiI", 1, 0, len(cipher)), flags=0x000201)
    moof_stub = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun_stub, senc))
    trun = full(b"trun", struct.pack(">IiI", 1, len(moof_stub) + 8, len(cipher)), flags=0x000201)
    moof = box(b"moof", box(b"mfhd", bytes(8)), box(b"traf", tfhd, trun, senc))

    path = tmp_path / "full_range_subsamples.mp4"
    path.write_bytes(head + moof + box(b"mdat", cipher))
    cbcs.decrypt_file(path, lambda _track, _entry: key)

    with path.open("rb") as fh:
        mdat = next(
            (fh.seek(start + hdr) and False) or fh.read(size - hdr)
            for btype, hdr, start, size in cbcs._top_level(fh)
            if btype == b"mdat"
        )
    assert mdat == plain
