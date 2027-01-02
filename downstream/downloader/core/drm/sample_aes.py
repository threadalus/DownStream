"""HLS METHOD=SAMPLE-AES with an identity key: Apple sample-level encryption of MPEG-TS and packed audio segments.

Apple's "MPEG-2 Stream Encryption Format for HTTP Live Streaming" encrypts samples, not whole segments, with
AES-128-CBC and the segment IV, reset at each NAL unit and each audio frame:

- H.264: a NAL unit of type 1 or 5 longer than 48 bytes keeps its first 32 bytes clear, then encrypts one 16-byte
  block of each 160 bytes (1 encrypted, 9 clear) as one CBC chain. A last block of 16 bytes or fewer stays clear.
  Emulation prevention bytes are added after encryption, so they are removed before decryption.
- ADTS AAC: the ADTS header and the next 16 bytes stay clear, then every whole 16-byte block is encrypted.
- AC-3 and E-AC-3: the first 16 bytes of the syncframe stay clear, then every whole 16-byte block is encrypted. The
  syncframes of one E-AC-3 audio frame are one CBC chain: the IV is reset only at the next audio frame.

In MPEG-TS the encrypted elementary streams carry their own stream types (0xDB, 0xCF, 0xC1, 0xC2); the decrypted
segment gets the clear stream types back so muxers read it as plain H.264, AAC, AC-3 or E-AC-3.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from pathlib import Path

from Cryptodome.Cipher import AES
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from downstream.downloader.core.drm.clearkey import SYNC_BYTE, TS_PACKET_SIZE, ClearKey
from downstream.downloader.core.utilities import log_event

VIDEO = "avc"
AUDIO = "audio"

# PMT stream_type -> (kind, clear stream_type) for the encrypted and the clear stream types
STREAM_TYPES: dict[int, tuple[str, int]] = {
    0x1B: (VIDEO, 0x1B),
    0xDB: (VIDEO, 0x1B),
    0x0F: (AUDIO, 0x0F),
    0xCF: (AUDIO, 0x0F),
    0x81: (AUDIO, 0x81),
    0xC1: (AUDIO, 0x81),
    0x87: (AUDIO, 0x87),
    0xC2: (AUDIO, 0x87),
}
CLEAR_STREAM_TYPES = {encrypted: clear for encrypted, (_, clear) in STREAM_TYPES.items()}

NAL_CLEAR_LEADER = 32
NAL_MIN_ENCRYPTED = 48
NAL_STRIPE = 160  # one encrypted 16-byte block, then 144 clear bytes
AUDIO_CLEAR_LEADER = 16

# AC-3 nominal bit rates in kbit/s, each listed for two frmsizecod values (ATSC A/52 table 5.18)
AC3_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)
AC3_SAMPLE_RATES = (48000, 44100, 32000)

Transform = Callable[[bytes], bytes]


def _make_crc32_mpeg2_table() -> tuple[int, ...]:
    table: list[int] = []
    for byte in range(256):
        crc = byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7 if crc & 0x80000000 else crc << 1) & 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


_CRC32_MPEG2_TABLE = _make_crc32_mpeg2_table()
_ZERO_IV = b"\x00" * AES.block_size
_STUFFING = b"\xff" * TS_PACKET_SIZE


def _aes_cbc_decrypt(algo: algorithms.AES, iv: bytes, data: bytes | bytearray | memoryview) -> bytes:
    decryptor = Cipher(algo, modes.CBC(iv)).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def remove_emulation_prevention(nal: bytes) -> bytes:
    """`nal` without its emulation prevention bytes: each 0x03 after two zero bytes."""
    return nal.replace(b"\x00\x00\x03", b"\x00\x00")


def nal_blocks(length: int) -> list[int]:
    """The offsets of the encrypted 16-byte blocks of an unescaped NAL unit of `length` bytes."""
    return list(range(NAL_CLEAR_LEADER, length - AES.block_size, NAL_STRIPE))


def cbc_decrypt_blocks(data: bytearray, offsets: list[int], key: bytes, iv: bytes) -> None:
    """Decrypt the 16-byte blocks at `offsets` of `data` in place, as one CBC chain from `iv`."""
    if not offsets:
        return
    mv = memoryview(data)
    chain = b"".join(mv[at : at + 16] for at in offsets)
    clear_mv = memoryview(_aes_cbc_decrypt(algorithms.AES(key), iv, chain))
    pos = 0
    for at in offsets:
        mv[at : at + 16] = clear_mv[pos : pos + 16]
        pos += 16


def decrypt_nal(nal: bytes, key: bytes, iv: bytes) -> bytes:
    """A NAL unit with its SAMPLE-AES blocks decrypted; one that is not an encrypted slice comes back as it is."""
    if len(nal) <= NAL_MIN_ENCRYPTED or nal[0] & 0x1F not in (1, 5):
        return nal
    raw = bytearray(remove_emulation_prevention(nal))
    limit = len(raw) - AES.block_size
    if limit > NAL_CLEAR_LEADER:
        mv = memoryview(raw)
        chain = b"".join(mv[at : at + 16] for at in range(NAL_CLEAR_LEADER, limit, NAL_STRIPE))
        clear_mv = memoryview(_aes_cbc_decrypt(algorithms.AES(key), iv, chain))
        pos = 0
        for at in range(NAL_CLEAR_LEADER, limit, NAL_STRIPE):
            mv[at : at + 16] = clear_mv[pos : pos + 16]
            pos += 16
    return bytes(raw)


def _decrypt_annexb(es: bytes, algo: algorithms.AES, iv: bytes) -> bytes:
    """Decrypt every slice NAL in an H.264 Annex B PES with a single batched AES-CBC call.

    Prepending ``iv`` before each NAL's ciphertext blocks resets CBC decryption per NAL
    (since ``P_0 = D_K(C_0) ^ prev_cipher = D_K(C_0) ^ iv``) without re-creating the cipher.
    """
    nals = es.split(b"\x00\x00\x01")
    if len(nals) == 1:
        return es
    parts: list[bytes | bytearray] = [nals[0]]
    pending: list[tuple[int, bytearray, int, bytes]] = []
    cipher_chunks: list[bytes | memoryview] = []
    for nal in nals[1:]:
        body = nal.rstrip(b"\x00")
        if len(body) > NAL_MIN_ENCRYPTED and body[0] & 0x1F in (1, 5):
            raw = bytearray(body.replace(b"\x00\x00\x03", b"\x00\x00"))
            limit = len(raw) - 16
            tail = nal[len(body) :]
            if limit > NAL_CLEAR_LEADER:
                mv = memoryview(raw)
                cipher_chunks.append(iv)
                for off in range(NAL_CLEAR_LEADER, limit, NAL_STRIPE):
                    cipher_chunks.append(mv[off : off + 16])
                pending.append((len(parts), raw, limit, tail))
                parts.append(raw)
            else:
                parts.append(bytes(raw) + tail if tail else bytes(raw))
        else:
            parts.append(nal)

    if pending:
        clear_mv = memoryview(_aes_cbc_decrypt(algo, _ZERO_IV, b"".join(cipher_chunks)))
        pos = 0
        for part_idx, raw, limit, tail in pending:
            pos += 16  # skip the decrypted dummy IV block
            mv = memoryview(raw)
            for off in range(NAL_CLEAR_LEADER, limit, NAL_STRIPE):
                mv[off : off + 16] = clear_mv[pos : pos + 16]
                pos += 16
            mv.release()
            parts[part_idx] = bytes(raw) + tail if tail else bytes(raw)
        clear_mv.release()
    return b"\x00\x00\x01".join(parts)


def transform_annexb(es: bytes, nal_fn: Transform) -> bytes:
    """`es`, an H.264 Annex B byte stream, with `nal_fn` applied to each NAL unit; start codes and zeros stay."""
    at = es.find(b"\x00\x00\x01")
    if at == -1:
        return es
    parts: list[bytes] = [es[: at + 3]]
    start = at + 3
    end_all = len(es)
    while True:
        nxt = es.find(b"\x00\x00\x01", start)
        end = end_all if nxt == -1 else nxt
        nal = es[start:end]
        body = nal.rstrip(b"\x00")  # trailing zeros belong to the next start code
        parts.append(nal_fn(body) if body else body)
        if len(body) < len(nal):
            parts.append(nal[len(body) :])
        if nxt == -1:
            break
        parts.append(b"\x00\x00\x01")
        start = nxt + 3
    return b"".join(parts)


def id3_end(data: bytes | bytearray | memoryview, at: int) -> int:
    """The end of the ID3v2 tag at `at`, or `at` when none starts there."""
    if len(data) < at + 10 or data[at] != 0x49 or data[at + 1] != 0x44 or data[at + 2] != 0x33:
        return at
    size = (data[at + 6] << 21) | (data[at + 7] << 14) | (data[at + 8] << 7) | data[at + 9]
    footer = 10 if data[at + 5] & 0x10 else 0
    return at + 10 + size + footer


def audio_frame(data: bytes | bytearray | memoryview, at: int) -> tuple[int, int] | None:
    """The length and the clear leader of the ADTS AAC, AC-3 or E-AC-3 frame at `at`, or None for no frame header."""
    if len(data) < at + 7:
        return None
    b0 = data[at]
    b1 = data[at + 1]
    if b0 == 0xFF and b1 & 0xF6 == 0xF0:
        header = 7 if b1 & 0x01 else 9
        length = ((data[at + 3] & 0x03) << 11) | (data[at + 4] << 3) | (data[at + 5] >> 5)
        return (length, header + AUDIO_CLEAR_LEADER) if length > header else None
    if b0 == 0x0B and b1 == 0x77:
        bsid = data[at + 5] >> 3
        if bsid <= 10:
            b4 = data[at + 4]
            fscod, frmsizecod = b4 >> 6, b4 & 0x3F
            if fscod == 3 or frmsizecod >= 2 * len(AC3_BITRATES):
                return None
            # words per 1536-sample frame = kbit/s * 96000 / rate; 44.1 kHz rounds down and pads odd codes by one
            words = AC3_BITRATES[frmsizecod >> 1] * 96000 // AC3_SAMPLE_RATES[fscod]
            if fscod == 1:
                words += frmsizecod & 1
            return words * 2, AUDIO_CLEAR_LEADER
        if bsid <= 16:
            return (((data[at + 2] & 0x07) << 8 | data[at + 3]) + 1) * 2, AUDIO_CLEAR_LEADER
    return None


def audio_frames(data: bytes | bytearray | memoryview, at: int = 0) -> Iterator[tuple[int, int, int]]:
    """The start, length and clear leader of each whole audio frame of `data` from `at`, past ID3 tags and junk."""
    n = len(data)
    while at < n:
        if (end := id3_end(data, at)) != at:
            at = end
            continue
        frame = audio_frame(data, at)
        if frame is None:
            at += 1
            continue
        length, leader = frame
        if at + length > n:
            return
        yield at, length, leader
        at += length


def eac3_syncframe(data: bytes | bytearray | memoryview, at: int) -> tuple[bool, int] | None:
    """Whether the E-AC-3 syncframe at `at` is of independent substream 0, and its audio blocks; None for no E-AC-3."""
    if len(data) < at + 6 or data[at] != 0x0B or data[at + 1] != 0x77 or not 10 < data[at + 5] >> 3 <= 16:
        return None
    b2 = data[at + 2]
    b4 = data[at + 4]
    first = b2 >> 6 != 1 and not (b2 >> 3) & 0x07
    return first, 6 if b4 >> 6 == 3 else (1, 2, 3, 6)[(b4 >> 4) & 0x03]


def audio_chains(data: bytes | bytearray | memoryview) -> list[list[int]]:
    """The offsets of the encrypted 16-byte blocks of each audio frame of `data`, each frame one CBC chain.

    An E-AC-3 audio frame is six audio blocks of independent substream 0 with the syncframes of the other substreams,
    so the next one starts at a syncframe of independent substream 0 once six blocks have passed.
    """
    chains: list[list[int]] = []
    blocks = 0
    for start, length, leader in audio_frames(data):
        offsets = [start + leader + n * AES.block_size for n in range((length - leader) // AES.block_size)]
        eac3 = eac3_syncframe(data, start)
        if eac3 and chains and not (eac3[0] and blocks >= 6):
            chains[-1] += offsets
        else:
            chains.append(offsets)
            blocks = 0
        if eac3 and eac3[0]:
            blocks += eac3[1]
    return chains


def _audio_chain_runs(data: bytes | bytearray | memoryview) -> list[list[tuple[int, int]]]:
    """Contiguous encrypted byte ranges ``(start, end)`` per audio CBC chain for zero-copy in-place CBC decrypt."""
    chains: list[list[tuple[int, int]]] = []
    blocks = 0
    for start, length, leader in audio_frames(data):
        enc_len = ((length - leader) // 16) * 16
        run = (start + leader, start + leader + enc_len) if enc_len > 0 else None
        eac3 = eac3_syncframe(data, start)
        if eac3 and chains and not (eac3[0] and blocks >= 6):
            if run is not None:
                chains[-1].append(run)
        else:
            chains.append([run] if run is not None else [])
            blocks = 0
        if eac3 and eac3[0]:
            blocks += eac3[1]
    return chains


def decrypt_audio(es: bytes, key: bytes, iv: bytes, *, _algo: algorithms.AES | None = None) -> bytes:
    """An ADTS AAC, AC-3 or E-AC-3 stream with each SAMPLE-AES audio frame decrypted, the IV reset per frame."""
    out = bytearray(es)
    mv = memoryview(out)
    chains = [runs for runs in _audio_chain_runs(mv) if runs]
    if not chains:
        mv.release()
        return bytes(out)
    # Batch every audio frame's CBC chain into a single AES-CBC call by prepending `iv`
    # before each frame's first encrypted block so CBC resets to `iv` at each frame boundary.
    cipher_chunks: list[bytes | memoryview] = []
    for runs in chains:
        cipher_chunks.append(iv)
        for start, end in runs:
            cipher_chunks.append(mv[start:end])
    clear_mv = memoryview(_aes_cbc_decrypt(_algo or algorithms.AES(key), _ZERO_IV, b"".join(cipher_chunks)))
    pos = 0
    for runs in chains:
        pos += 16  # skip the decrypted dummy IV block
        for start, end in runs:
            run_len = end - start
            mv[start:end] = clear_mv[pos : pos + run_len]
            pos += run_len
    clear_mv.release()
    mv.release()
    return bytes(out)


def payload_start(packet: bytes | bytearray | memoryview) -> int | None:
    """The offset of the payload of a TS packet, or None when it has none."""
    afc = (packet[3] >> 4) & 0x03
    if not afc & 0x01:
        return None
    start = 4 + (1 + packet[4] if afc & 0x02 else 0)
    if start > TS_PACKET_SIZE:
        raise ValueError("SAMPLE-AES: a TS adaptation field is longer than its packet")
    return start


def with_payload(packet: bytes | bytearray, chunk: bytes) -> bytearray:
    """`packet` carrying `chunk`, which is no longer than its payload, with the room left as adaptation stuffing."""
    afc = (packet[3] >> 4) & 0x03
    body = bytes(packet[5 : 5 + packet[4]]) if afc & 0x02 else b""  # flags, fields and stuffing of the old field
    room = TS_PACKET_SIZE - 4 - len(chunk)
    header = bytearray(packet[:4])
    if room == 0:
        header[3] = (header[3] & 0xCF) | 0x10
        return header + chunk
    header[3] = (header[3] & 0xCF) | 0x30
    if room == 1:
        return header + b"\x00" + chunk
    body = body or b"\x00"
    return header + bytes([room - 1]) + body + b"\xff" * (room - 1 - len(body)) + chunk


def repack(packets: list[bytearray], indexes: list[int], payload: bytes) -> None:
    """Put `payload` into the packets at `indexes` in order, each keeping one byte at least, and stuff the rest."""
    at = 0
    for n, i in enumerate(indexes):
        start = payload_start(packets[i])
        assert start is not None
        size = min(TS_PACKET_SIZE - start, len(payload) - at - (len(indexes) - n - 1))
        if size < 1:
            raise ValueError("SAMPLE-AES: a decrypted PES is too short for its TS packets")
        packets[i] = with_payload(packets[i], payload[at : at + size])
        at += size
    if at != len(payload):
        raise ValueError("SAMPLE-AES: a decrypted PES is longer than its TS packets")


def _repack_at(out: bytearray, pieces: list[tuple[int, int]], payload: bytes) -> None:
    """In-place equivalent of `repack` writing directly into the single TS buffer `out`."""
    payload_mv = memoryview(payload)
    stuffing_mv = memoryview(_STUFFING)
    total = len(payload)
    remaining = len(pieces)
    at = 0
    for off, start in pieces:
        remaining -= 1
        cap = TS_PACKET_SIZE - start
        avail = total - at - remaining
        if avail >= cap:
            # Packet payload stays full; header and adaptation field remain unchanged.
            out[off + start : off + TS_PACKET_SIZE] = payload_mv[at : at + cap]
            at += cap
            continue
        if avail < 1:
            raise ValueError("SAMPLE-AES: a decrypted PES is too short for its TS packets")
        room = TS_PACKET_SIZE - 4 - avail
        if room == 1:
            out[off + 3] = (out[off + 3] & 0xCF) | 0x30
            out[off + 4] = 0
            out[off + 5 : off + TS_PACKET_SIZE] = payload_mv[at : at + avail]
        else:
            b3 = out[off + 3]
            old_af_len = out[off + 4] if b3 & 0x20 else 0
            out[off + 3] = (b3 & 0xCF) | 0x30
            if old_af_len > 0:
                body_end = off + 5 + old_af_len
            else:
                out[off + 5] = 0
                body_end = off + 6
            out[off + 4] = room - 1
            payload_off = off + TS_PACKET_SIZE - avail
            if body_end < payload_off:
                out[body_end:payload_off] = stuffing_mv[: payload_off - body_end]
            out[payload_off : off + TS_PACKET_SIZE] = payload_mv[at : at + avail]
        at += avail
    if at != total:
        raise ValueError("SAMPLE-AES: a decrypted PES is longer than its TS packets")


def section_at(packet: bytearray | memoryview) -> int | None:
    """The offset of the PSI section that starts in `packet`, or None when none starts there."""
    start = payload_start(packet)
    if start is None or not packet[1] & 0x40:
        return None
    return start + 1 + packet[start]


def crc32_mpeg2(data: bytes | bytearray | memoryview) -> int:
    """The MPEG-2 CRC-32 of a PSI section."""
    crc = 0xFFFFFFFF
    table = _CRC32_MPEG2_TABLE
    for byte in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ table[((crc >> 24) ^ byte) & 0xFF]
    return crc


def section_end(packet: bytearray | memoryview, at: int) -> int:
    """The end of the section at `at` before its CRC.

    Raises ValueError for a section that runs past the packet: its PIDs would go unread and their samples encrypted.
    """
    end = at + 3 + (((packet[at + 1] & 0x0F) << 8) | packet[at + 2])
    if end > TS_PACKET_SIZE:
        raise ValueError("SAMPLE-AES: a PAT or PMT section spans TS packets")
    return end - 4


def pat_pmt_pids(packet: bytearray | memoryview) -> set[int]:
    """The PMT PIDs that the PAT in `packet` names."""
    at = section_at(packet)
    if at is None or packet[at] != 0x00:
        return set()
    end = section_end(packet, at)
    return {
        ((packet[i + 2] & 0x1F) << 8) | packet[i + 3]
        for i in range(at + 8, end - 3, 4)
        if packet[i] << 8 | packet[i + 1]  # program 0 names the network PID
    }


def read_pmt(packet: bytearray | memoryview, stream_types: dict[int, int]) -> dict[int, str]:
    """The video and audio PIDs of the PMT in `packet`, with each stream type in `stream_types` rewritten.

    The CRC of the section is written again when a stream type changes.
    """
    at = section_at(packet)
    if at is None or packet[at] != 0x02:
        return {}
    end = section_end(packet, at)
    kinds: dict[int, str] = {}
    i = at + 12 + (((packet[at + 10] & 0x0F) << 8) | packet[at + 11])
    changed = False
    while i + 5 <= end:
        stream_type = packet[i]
        pid = ((packet[i + 1] & 0x1F) << 8) | packet[i + 2]
        if stream_type in STREAM_TYPES:
            kinds[pid] = STREAM_TYPES[stream_type][0]
        if stream_type in stream_types:
            packet[i] = stream_types[stream_type]
            changed = True
        i += 5 + (((packet[i + 3] & 0x0F) << 8) | packet[i + 4])
    if changed:
        packet[end : end + 4] = crc32_mpeg2(packet[at:end]).to_bytes(4, "big")
    return kinds


def es_offset(payload: bytes | bytearray | memoryview) -> int:
    """The offset of the elementary stream data in a PES payload that starts with its PES header."""
    if len(payload) < 9 or payload[0] != 0 or payload[1] != 0 or payload[2] != 1:
        raise ValueError("SAMPLE-AES: a TS packet starts a PES with no PES header")
    offset = 9 + payload[8]
    if offset > len(payload):
        raise ValueError("SAMPLE-AES: a PES header runs past its first TS packet")
    return offset


def rewrite_video_pes(packets: list[bytearray], indexes: list[int], video: Transform) -> None:
    """Apply `video` to the elementary stream of the PES in the packets at `indexes`, repacking it when it shrinks."""
    starts = [payload_start(packets[i]) or 0 for i in indexes]
    payload = b"".join(bytes(packets[i][start:]) for i, start in zip(indexes, starts, strict=True))
    offset = es_offset(packets[indexes[0]][starts[0] :])
    es = payload[offset:]
    new = video(es)
    if new == es:
        return
    header = bytearray(payload[:offset])
    if pes_length := (header[4] << 8) | header[5]:
        header[4:6] = (pes_length + len(new) - len(es)).to_bytes(2, "big")
    new_payload = bytes(header) + new
    if len(new_payload) == len(payload):
        at = 0
        for i, start in zip(indexes, starts, strict=True):
            size = TS_PACKET_SIZE - start
            packets[i][start:] = new_payload[at : at + size]
            at += size
    else:
        repack(packets, indexes, new_payload)


def _rewrite_video_pes_at(out: bytearray, mv: memoryview, pieces: list[tuple[int, int]], video: Transform) -> None:
    """In-place PES rewrite over the single TS buffer `out`."""
    payload = b"".join([mv[off + start : off + TS_PACKET_SIZE] for off, start in pieces])
    first_off, first_start = pieces[0]
    offset = es_offset(mv[first_off + first_start : first_off + TS_PACKET_SIZE])
    es = payload[offset:]
    new = video(es)
    if new == es:
        return
    if len(new) == len(es):
        new_mv = memoryview(new)
        first_room = TS_PACKET_SIZE - first_start - offset
        out[first_off + first_start + offset : first_off + TS_PACKET_SIZE] = new_mv[:first_room]
        at = first_room
        for off, start in pieces[1:]:
            size = TS_PACKET_SIZE - start
            out[off + start : off + TS_PACKET_SIZE] = new_mv[at : at + size]
            at += size
        return
    header = bytearray(payload[:offset])
    if pes_length := (header[4] << 8) | header[5]:
        header[4:6] = (pes_length + len(new) - len(es)).to_bytes(2, "big")
    _repack_at(out, pieces, bytes(header) + new)


def rewrite_audio_stream(packets: list[bytearray], indexes: list[int], audio: Transform) -> None:
    """Apply `audio`, which keeps the length, to the elementary stream of one PID across its PES packets.

    Frames run on across PES boundaries, so the stream is read whole and each byte goes back where it came from.
    """
    pieces: list[tuple[int, int]] = []
    for i in indexes:
        start = payload_start(packets[i])
        assert start is not None
        if packets[i][1] & 0x40:
            start += es_offset(packets[i][start:])
        pieces.append((i, start))
    es = b"".join(bytes(packets[i][start:]) for i, start in pieces)
    new = audio(es)
    if len(new) != len(es):
        raise ValueError("SAMPLE-AES: audio decryption changed the stream length")
    at = 0
    for i, start in pieces:
        size = TS_PACKET_SIZE - start
        packets[i][start:] = new[at : at + size]
        at += size


def _rewrite_audio_stream_at(out: bytearray, mv: memoryview, pieces: list[tuple[int, int]], audio: Transform) -> None:
    """In-place audio stream rewrite over the single TS buffer `out`."""
    adjusted: list[tuple[int, int]] = []
    for off, start in pieces:
        if out[off + 1] & 0x40:
            start += es_offset(mv[off + start : off + TS_PACKET_SIZE])
        adjusted.append((off, start))
    es = b"".join([mv[off + start : off + TS_PACKET_SIZE] for off, start in adjusted])
    new = audio(es)
    if len(new) != len(es):
        raise ValueError("SAMPLE-AES: audio decryption changed the stream length")
    new_mv = memoryview(new)
    at = 0
    for off, start in adjusted:
        size = TS_PACKET_SIZE - start
        out[off + start : off + TS_PACKET_SIZE] = new_mv[at : at + size]
        at += size


def rewrite_ts(data: bytes, video: Transform, audio: Transform, stream_types: dict[int, int]) -> bytes:
    """An MPEG-TS segment with `video` applied to each H.264 PES and `audio` to each audio stream.

    Each PMT stream type in `stream_types` is rewritten. Packets of a stream before its first PES start belong to a
    PES of an earlier segment and stay as they are.
    """
    n_bytes = len(data)
    if n_bytes % TS_PACKET_SIZE:
        raise ValueError(f"SAMPLE-AES: the MPEG-TS segment length ({n_bytes}) is not a multiple of {TS_PACKET_SIZE}")
    n_packets = n_bytes // TS_PACKET_SIZE
    if data[::TS_PACKET_SIZE].count(SYNC_BYTE) != n_packets:
        for i in range(n_packets):
            if data[i * TS_PACKET_SIZE] != SYNC_BYTE:
                raise ValueError(f"SAMPLE-AES: TS packet {i} has no sync byte")

    out = bytearray(data)
    mv = memoryview(out)
    pmt_pids: set[int] = set()
    kinds: dict[int, str] = {}
    video_pes: dict[int, list[tuple[int, int]]] = {}
    audio_packets: dict[int, list[tuple[int, int]]] = {}
    video_done: list[tuple[int, list[tuple[int, int]]]] = []
    pmt_cache: dict[tuple[int, int, bytes], tuple[bytes, dict[int, str]]] = {}

    for off in range(0, n_bytes, TS_PACKET_SIZE):
        b1 = out[off + 1]
        pid = ((b1 & 0x1F) << 8) | out[off + 2]
        if pid in kinds:
            afc = (out[off + 3] >> 4) & 0x03
            if not (afc & 0x01):
                continue
            start = 4 + (1 + out[off + 4] if afc & 0x02 else 0)
            if start > TS_PACKET_SIZE:
                raise ValueError("SAMPLE-AES: a TS adaptation field is longer than its packet")
            unit_start = bool(b1 & 0x40)
            if kinds[pid] == VIDEO:
                if unit_start:
                    if pid in video_pes:
                        video_done.append((pid, video_pes[pid]))
                    video_pes[pid] = [(off, start)]
                elif pid in video_pes:
                    video_pes[pid].append((off, start))
            elif unit_start or pid in audio_packets:
                audio_packets.setdefault(pid, []).append((off, start))
        elif pid == 0:
            pmt_pids |= pat_pmt_pids(mv[off : off + TS_PACKET_SIZE])
        elif pid in pmt_pids:
            # Cache PMT payload rewrites keyed by (PUSI, AFC, payload) so repeated identical PMTs
            # avoid recomputing CRC-32 on every occurrence while keeping continuity counters intact.
            payload_key = (b1 & 0x40, out[off + 3] & 0x30, bytes(mv[off + 4 : off + TS_PACKET_SIZE]))
            cached = pmt_cache.get(payload_key)
            if cached is not None:
                rewritten, pmt_kinds = cached
                out[off + 4 : off + TS_PACKET_SIZE] = rewritten
                kinds |= pmt_kinds
            else:
                pmt_kinds = read_pmt(mv[off : off + TS_PACKET_SIZE], stream_types)
                pmt_cache[payload_key] = (bytes(mv[off + 4 : off + TS_PACKET_SIZE]), pmt_kinds)
                kinds |= pmt_kinds

    for _, pieces in video_done:
        _rewrite_video_pes_at(out, mv, pieces, video)
    for pieces in video_pes.values():
        _rewrite_video_pes_at(out, mv, pieces, video)
    for pieces in audio_packets.values():
        _rewrite_audio_stream_at(out, mv, pieces, audio)
    mv.release()
    return bytes(out)


def is_ts(data: bytes) -> bool:
    """Whether `data` looks like MPEG-TS: whole 188-byte packets that start with the sync byte."""
    return bool(data) and len(data) % TS_PACKET_SIZE == 0 and data[0] == SYNC_BYTE


def decrypt_segment(data: bytes, key: bytes, iv: bytes) -> bytes:
    """A SAMPLE-AES MPEG-TS or packed audio (ADTS AAC, AC-3, E-AC-3) segment, decrypted.

    Raises ValueError for any other format, such as fragmented MP4, rather than pass ciphertext through.
    """
    if is_ts(data):
        algo = algorithms.AES(key)
        return rewrite_ts(
            data,
            lambda es: _decrypt_annexb(es, algo, iv),
            lambda es: decrypt_audio(es, key, iv, _algo=algo),
            CLEAR_STREAM_TYPES,
        )
    at = 0
    while (end := id3_end(data, at)) != at:
        at = end
    if audio_frame(data, at) is None:
        raise ValueError("SAMPLE-AES: the segment is neither MPEG-TS nor ADTS AAC, AC-3 or E-AC-3 audio")
    return data[:at] + decrypt_audio(data[at:], key, iv)


class SampleAES(ClearKey):
    """HLS METHOD=SAMPLE-AES with an identity key: decrypts the samples of each MPEG-TS or packed audio segment."""

    @staticmethod
    def accepts(method: str) -> bool:
        return method == "SAMPLE-AES"

    def decrypt_bytes(self, data: bytes, iv: bytes | None = None, *, name: str = "") -> bytes:
        """Decrypt one SAMPLE-AES segment payload in memory, returning the clear bytes."""
        if not data:
            return data
        log_event(
            "drm_decrypt",
            level="DEBUG",
            message=f"Decrypting {name} with SAMPLE-AES",
            drm_type="SampleAES",
            file=name,
        )
        return decrypt_segment(data, self.key, self.iv if iv is None else iv)

    def decrypt(self, path: Path) -> None:
        """Decrypt the SAMPLE-AES segment at `path` in place with the key and the IV in force."""
        if not path or not path.exists():
            raise ValueError("Tried to decrypt a file that does not exist.")
        data = path.read_bytes()
        if not data:
            return
        decrypted = self.decrypt_bytes(data, name=path.name)
        decrypted_path = path.with_suffix(f".decrypted{path.suffix}")
        try:
            decrypted_path.write_bytes(decrypted)
            decrypted_path.replace(path)
        finally:
            with contextlib.suppress(OSError):
                decrypted_path.unlink(missing_ok=True)


__all__ = ("SampleAES", "decrypt_segment")
