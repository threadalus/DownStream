# QA Report — Issue #904 (v1)

- **PR:** #916 (`issue-904-bounded-service-fanout`)
- **Reviewed head:** `920096bee2b93f9bd266b00c665c80b355bdedb8`
- **Verdict:** ✅ Pass (QA → Review)
- **Visual checks:** n/a — backend concurrency and timeout refactor with no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py` startup recovery, untouched by this diff.

## Acceptance Criteria Ledger

| AC | Status | Verification Proof |
|---|---|---|
| AC1: Shared `bounded_service_fanout` helper in `sources.py` or `eligibility.py` accepting services, callback, deadline, concurrency limit/semaphore, and timeout label, returning successes and named failures | ✅ Pass | `ServiceFanoutFailure` and `bounded_service_fanout` in `downstream/web/eligibility.py:401-474`. Unit: `tests/web/test_eligibility.py:243-274` (empty input, overall deadline + queued cancellation, input-order successes, exception isolation + credential redaction); semaphore slot bounding exercised via `tests/web/test_movies.py:587-624` and `tests/web/test_availability.py:430-472`. |
| AC2: `movies.search_services` uses `bounded_service_fanout` and preserves `ServiceSearchFailure`, slot bounding, and overall deadline behaviour | ✅ Pass | `downstream/web/movies.py:727-747` delegates to `eligibility.bounded_service_fanout` with `max_workers=SEARCHES_AT_ONCE`, `slots=search_slots`, `deadline=time.monotonic() + SEARCH_TIMEOUT`, and maps failures to `ServiceSearchFailure`; `_bounded_search` removed. Unit: `tests/web/test_movies.py:527-624`. |
| AC3: TV availability fan-out in `downstream/web/availability.py` adopts `bounded_service_fanout` without merging movie candidate judgement with TV season/episode probe bodies | ✅ Pass | `downstream/web/availability.py:1848-1896` delegates to `eligibility.bounded_service_fanout` with `PROBE_TIMEOUT` (optional `timeout`/`slots`) and maps failures/timeouts to `status="error"` (`check_incomplete`) rows while keeping `_probe_one` / `probe_service_availability_rows` separate from `movies.search_service`. Unit: `tests/web/test_availability.py:272-490`. |
| AC4: `uv run pytest -c pyproject.toml tests/web/test_movies.py tests/web/test_availability.py -q` passes with unit tests covering overall timeout, slot contention, and one-service failure isolation | ✅ Pass | `233 passed` (`tests/web/test_movies.py`, `tests/web/test_availability.py`); `241 passed` including `tests/web/test_eligibility.py`; `85 passed` on `test_eligibility.py`, `test_automatic_selection.py`, `test_lock_hygiene_guard.py`, and `test_error_redaction_guard.py`. |
| AC5: `python3 tools/ci/check_local.py` exits 0 | ✅ Pass | `python3 tools/ci/check_local.py --base origin/main` and default `python3 tools/ci/check_local.py` both exited 0 (`ruff check`, `ruff format --check`, `bandit`, `mypy downstream/web`, `check_zero_residue.py`). |

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` (inline review of full diff against `origin/main` across all 6 modified files; default redaction uses `no_credentials` in `eligibility.py` and `_sanitize_error` with `web.py`'s `no_credentials` in `availability.py`; 0 findings at confidence ≥ 8; Bandit clean).

## Test Gaps (Not Written)

- Medium: `downstream/web/availability.py:1877-1895` — timeout/failure fallback preserving `configured=True` attached source URLs and cached multi-catalog display rows (`if displays and cached`) is not yet directly exercised in `tests/web/test_availability.py`.
- Medium: `downstream/web/eligibility.py:424-439` — direct unit cases in `tests/web/test_eligibility.py` for `deadline=None`, custom `service_name`, and custom `format_error` (currently `slots` and `format_error` are exercised indirectly via `test_movies.py` and `test_availability.py`).
- Low: `downstream/web/availability.py:1851` — non-`Exception` `BaseException` branch in `_format_fanout_error`.
