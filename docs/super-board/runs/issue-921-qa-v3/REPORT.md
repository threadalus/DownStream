# QA Report — Issue #921 (v3)

- **PR:** #941 (`issue-921-fix-track-byte-range-and-decryption-status`) · **Verified code head:** `a5659f83f9b100d68a2b808dd223afd3a92fe21c`
- **Verdict:** ✅ Pass (QA → Review) · **Visual checks:** n/a (backend downloader logic; screenshots intentionally omitted)
- **Project verifier:** n/a (`.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched)
- **Security pass (`pr-security-review`):** 0 findings (confidence ≥ 8); `tests/web/test_error_redaction_guard.py` + `tests/downloader/core/test_redact_unified.py` pass; Bandit clean.

## Acceptance Criteria Ledger
| AC | Unit Proof |
|---|---|
| AC1: multi-digit ranges (`20-100`) send `Range: bytes=20-100` | `tests/downloader/tracks/test_track_init_segment.py:39-42` (5/5 pass) |
| AC2: reversed (`100-20`) and malformed strings raise `ValueError` | `tests/downloader/tracks/test_track_init_segment.py:46-60` (14/14 pass, 0 HTTP calls) |
| AC3: `CLEAN` on clean fragments; `ValueError` on surviving `senc` | `tests/downloader/tracks/test_fragment_decrypted.py:69-130, 146-152, 210-231` (pass, incl. malformed-box combos) |
| AC4: `UNPARSEABLE` + redacted `decrypt_fragments_unparseable` warning | `tests/downloader/tracks/test_fragment_decrypted.py:133-143, 155-207, 234-255` (20 unparseable incl. top-level/nested `uuid` + redaction pass) |
| AC5: `test_fragment_decrypted.py` and public byte-range tests pass | 56/56 pass; 939/939 (5 env skips) with track + redaction suites; `check_local.py --base origin/main` clean |

## Verification & Edge-Case Probes
- **Local tests:** `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/downloader/tracks/test_fragment_decrypted.py tests/downloader/tracks/test_track_init_segment.py -q` (56 passed)
- **R1 recheck:** top-level `uuid` boxes (`size=12`, largesize `size=20`, EOF `size=0` <24B) and nested `moof`/`traf` `uuid` boxes all return `DecryptionCheck.UNPARSEABLE` with `decrypt_fragments_unparseable`; valid top-level `uuid` boxes pass as `CLEAN`; R1 `[builder]` thread resolved.
- **Extra boundary probes (23/23 pass):** exact `uuid` thresholds (23B/24B, largesize 31B/32B, EOF 23B/24B at top-level, `moof`, and `traf`), 1B/7B files, non-fragmented MP4, largesize + EOF `moof` with surviving `senc` (`ValueError`), directory `read_error`, duplicate bad `moof`s (single warning), `get_init_segment(byte_range=None)` HEAD fallback, and `99-100`/`99-98`/`\r`/whitespace ranges.
- **Test gaps (not written):** Medium: `get_init_segment(byte_range=None)` HEAD fallback, largesize/EOF `moof` + `senc`, exact 23B/24B/31B/32B `uuid` thresholds. Low: non-fragmented MP4 (`FTYP+MOOV`) returning `CLEAN`, duplicate bad `moof` single-warning assertion.
