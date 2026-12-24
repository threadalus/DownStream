# QA Report — Issue #921 (v2)

- **PR:** #941 (`issue-921-fix-track-byte-range-and-decryption-status`) · **Reviewed head:** `070cd5f40cf9327893f38d7e09cb5e74589e5d68`
- **Verdict:** ✅ Pass (QA → Review) · **Visual checks:** n/a (backend downloader track logic; screenshots intentionally omitted)
- **Project verifier:** n/a (`.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched)
- **Security pass (`pr-security-review`):** 0 findings (confidence ≥ 8); `tests/web/test_error_redaction_guard.py` + `tests/downloader/core/test_redact_unified.py` pass; Bandit clean.

## Acceptance Criteria Ledger
| AC | Unit Proof |
|---|---|
| AC1: multi-digit ranges (`20-100`) send `Range: bytes=20-100` | `tests/downloader/tracks/test_track_init_segment.py:39-42` (5/5 pass) |
| AC2: reversed (`100-20`) and malformed strings raise `ValueError` | `tests/downloader/tracks/test_track_init_segment.py:46-60` (14/14 pass, 0 HTTP calls) |
| AC3: `CLEAN` on clean fragments; `ValueError` on surviving `senc` | `tests/downloader/tracks/test_fragment_decrypted.py:69-130, 146-152, 210-224` (pass, incl. malformed-box combos) |
| AC4: `UNPARSEABLE` + redacted `decrypt_fragments_unparseable` warning | `tests/downloader/tracks/test_fragment_decrypted.py:133-143, 155-207, 227-248` (15 unparseable + redaction cases pass) |
| AC5: `test_fragment_decrypted.py` and public byte-range tests pass | 50/50 pass; 453/453 with redaction suites; `check_local.py --base origin/main` clean |

## Verification & Edge-Case Probes
- **Local tests:** `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/downloader/tracks/test_fragment_decrypted.py tests/downloader/tracks/test_track_init_segment.py -q` (50 passed)
- **v1 blocker recheck:** empty file (`empty.mp4` → `empty_file`), malformed/overrunning/truncated nested `moof`/`traf` boxes, and surviving `senc` paired with malformed boxes all verified fixed; both `[builder]` threads resolved.
- **Additional probes (all pass):** non-fragmented MP4 (`FTYP+MOOV` → `CLEAN`), truncated nested `uuid` (`UNPARSEABLE`), largesize `moof` + `senc` (`ValueError`), bad-then-clean `moof` (`UNPARSEABLE`), two bad `moof`s (single warning), directory path (`read_error` → `UNPARSEABLE`).
- **Test gaps (not written):** Medium: truncated nested `uuid` box (`track.py:287-290`), `get_init_segment(byte_range=None)` HEAD fallback, largesize `moof` with `senc`. Low: non-fragmented MP4 (`FTYP+MOOV`, 0 `moof`) returning `CLEAN`.
