# QA Report — Issue #921 (v1)

- **PR:** #941 (`issue-921-fix-track-byte-range-and-decryption-status`)
- **Reviewed head:** `59edf5b406e22cb4a42098283d099712c99af7d9`
- **Verdict:** ❌ Fail (bounced QA → Ready, `loop:rebuild-1`)
- **Visual checks:** n/a — backend downloader track logic with no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.

## Acceptance Criteria Ledger

| AC | Status | Unit / Verification Proof |
|---|---|---|
| AC1: `Track.get_init_segment` accepts multi-digit byte ranges (`20-100`) and sends `Range: bytes=20-100` | ✅ Pass | `tests/downloader/tracks/test_track_init_segment.py:44-53` (`0-0`, `9-10`, `20-100`, `100-1000`, `512-2047` — 5/5 passed on `59edf5b40`) |
| AC2: `Track.get_init_segment` rejects reversed ranges (`100-20`) and malformed strings with `ValueError` | ✅ Pass | `tests/downloader/tracks/test_track_init_segment.py:57-88` (4 reversed + 9 malformed cases including `""` and `"20-100\n"` — 13/13 passed on `59edf5b40`) |
| AC3: `assert_fragments_decrypted` returns `DecryptionCheck.CLEAN` for clean fragments and raises `ValueError` on surviving `senc` boxes | ❌ Fail | Malformed or overrunning nested box inside `moof`/`traf` before a surviving `senc` stops `iter_boxes` silently in `moof_still_encrypted` (`downstream/downloader/core/tracks/track.py:273-286, 379`) and returns `DecryptionCheck.CLEAN`. |
| AC4: `assert_fragments_decrypted` returns `DecryptionCheck.UNPARSEABLE` and emits redacted `decrypt_fragments_unparseable` warning via `log_event` on malformed MP4 boxes or read errors without aborting | ❌ Fail | Zero-byte files (`b""`) and malformed/overrunning/truncated nested boxes inside `moof`/`traf` return `DecryptionCheck.CLEAN` with no `decrypt_fragments_unparseable` event (`downstream/downloader/core/tracks/track.py:273-286, 348-386`). |
| AC5: `tests/downloader/tracks/test_fragment_decrypted.py` and public `Track.get_init_segment` byte-range tests pass | ❌ Pending | Existing 33/33 tests pass (`0.58s`), `check_local.py` and `test_error_redaction_guard.py` (14/14) pass; pending rebuild + regression tests for the two High gaps below. |

## High Findings (Blocking — Needs App Code Fix)

### 1. Zero-byte files pass as `DecryptionCheck.CLEAN`

- **Location:** `downstream/downloader/core/tracks/track.py:348-386, 406`
- **Witness:** `empty.mp4` containing `b""` (0 bytes).
- **Expected:** Return `DecryptionCheck.UNPARSEABLE` and emit a structured `decrypt_fragments_unparseable` warning via `log_event` (matching missing, 3-byte, and bogus files).
- **Actual:** `file_size == 0` skips both `while start + 8 <= file_size` and `if not unparseable and start < file_size`, leaving `unparseable = False` and returning `DecryptionCheck.CLEAN` with zero warnings.
- **Rung / target file:** Unit test in `tests/downloader/tracks/test_fragment_decrypted.py`, fix in `downstream/downloader/core/tracks/track.py`.

### 2. Malformed, overrunning, or truncated nested boxes inside `moof` / `traf` pass as `DecryptionCheck.CLEAN`

- **Location:** `downstream/downloader/core/tracks/track.py:273-286, 379`
- **Witnesses (all verified returning `DecryptionCheck.CLEAN` with 0 warnings on `59edf5b40`):**
  - `corrupt_moof`: `box(b"moof", struct.pack(">I", 4) + b"free" + box(b"traf", tfhd + senc()))`
  - `overrun_moof`: `box(b"moof", struct.pack(">I", 1 << 20) + b"free" + b"\x00" * 4 + box(b"traf", tfhd + senc()))`
  - `corrupt_traf`: `box(b"moof", box(b"mfhd", b"\x00" * 8) + box(b"traf", struct.pack(">I", 4) + b"free" + senc()))`
  - `trunc_moof`: `box(b"moof", box(b"mfhd", b"\x00" * 8) + b"\x00\x00\x00\x00")`
- **Expected:** Return `DecryptionCheck.UNPARSEABLE` and emit a structured `decrypt_fragments_unparseable` warning via `log_event` when any child box inside `moof` or `traf` has `size < header`, `offset + size > end`, truncated `size == 1` largesize, or trailing `< 8` bytes (`offset < end`). Keep raising `ValueError` if any surviving `senc` box was found in the same or another fragment.
- **Actual:** `moof_still_encrypted` delegates to `iter_boxes`, which stops silently on bad child sizes (`downstream/downloader/core/manifests/ism_init.py:316-319`), returning `False`; `assert_fragments_decrypted` treats the fragment as verified and returns `DecryptionCheck.CLEAN`.
- **Rung / target file:** Unit tests in `tests/downloader/tracks/test_fragment_decrypted.py`, fix in `downstream/downloader/core/tracks/track.py`.

## What Fixed Looks Like

1. Treat `file_size == 0` in `assert_fragments_decrypted` as unparseable (`fail_open_box("empty file", 0, "empty_file")`), emitting `decrypt_fragments_unparseable` and returning `DecryptionCheck.UNPARSEABLE`.
2. Validate nested box bounds while walking `moof` and `traf` children (checking `size >= header`, `offset + size <= end`, `size == 1` largesize bounds, and no trailing `< 8` bytes at `offset < end`), propagating incomplete walks to `fail_open_box` so `assert_fragments_decrypted` emits `decrypt_fragments_unparseable` and returns `DecryptionCheck.UNPARSEABLE` (while still raising `ValueError` when any surviving `senc` was detected).
3. Add unit tests in `tests/downloader/tracks/test_fragment_decrypted.py` covering zero-byte files, malformed/overrunning/truncated nested boxes in `moof` and `traf`, and a surviving `senc` paired with a malformed nested box.

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` (no vulnerabilities at confidence ≥ 8 across all 3 changed files; Bandit medium/medium clean; `tests/web/test_error_redaction_guard.py` 14 passed; `redact_all` in `_warn_unparseable_fragments` matches `DebugLogger.sanitize_data` and masks credentials, URLs, and paths).

## Test Gaps (Not Written — Medium/Low)

- Medium: `Track.get_init_segment(byte_range=None, session=session)` HEAD fallback path and Unicode digit rejection (e.g. `"٢٠-١٠٠"`) are not directly pinned in `tests/downloader/tracks/test_track_init_segment.py`.
- Low: Valid non-fragmented MP4 (`FTYP + MOOV`, zero `moof` boxes) returning `DecryptionCheck.CLEAN` is not explicitly pinned in `tests/downloader/tracks/test_fragment_decrypted.py`.
