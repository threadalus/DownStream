# QA Report — Issue #903 (v2)

- **PR:** #908 (`issue-903-unify-configured-service-discovery`)
- **Reviewed head:** `042182211cf60e4869654dae128d8b70c8b39002`
- **Verdict:** ✅ Pass (QA → Review)
- **Visual checks:** n/a — backend service-discovery refactor with no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py` startup recovery, untouched by this diff.

## Acceptance Criteria Ledger

| AC | Status | Verification Proof |
|---|---|---|
| AC1: Shared helper in `eligibility.py`/`availability.py`, thin wrappers in `movies.py` & `availability.py` | ✅ Pass | `eligibility.configured_media_services` (`downstream/web/eligibility.py:304`) + `ServiceInputs` (`:296`); thin wrappers `movies.configured_services` (`downstream/web/movies.py:268`) and `availability.configured_services` (`downstream/web/availability.py:634`). Unit: `tests/web/test_eligibility.py:181-237`, `tests/web/test_availability.py:95-190`, `tests/web/test_movies.py:2698-2821`. |
| AC2: Selection semantics preserved (movie tag+worker-routed, TV priority+explicit-search+defaults, `ServiceInputs` reuse, movie cookie-path override, `coord=None`) | ✅ Pass | QA v1 `coord=None` regression fixed in `042182211` via `coord=sonarr_sync.current_coordinator(coord)` (`downstream/web/movies.py:274`). Verified by `tests/web/test_eligibility.py:181-237` (TV vs movie flags), `tests/web/test_movies.py:2720-2794` (`ServiceInputs` identity/reuse + all 4 cookie-path override branches), and `tests/web/test_movies.py:2797-2821` (`coord=None` bare + shared with `cookie_folder=None` and `"AU"` fallback). |
| AC3: Pytest suite passes with auth cookies, geofence, worker-routed, priority ordering, movie cookie-path override coverage | ✅ Pass | `1056 passed` in 27.17s (`tests/web/test_availability.py`, `tests/web/test_movies.py`, `tests/web/test_web.py`, `tests/web/test_eligibility.py`). |
| AC4: `python3 tools/ci/check_local.py` exits 0 | ✅ Pass | `python3 tools/ci/check_local.py --base origin/main` and default `python3 tools/ci/check_local.py` both exited 0 (`ruff check`, `ruff format --check`, `bandit`, `mypy downstream/web`, `check_zero_residue.py`). |

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` (diff against `origin/main` reviewed inline across all modified modules; no vulnerabilities at confidence ≥ 8; Bandit clean).

## Test Gaps (Not Written — Low)

- Low: `OSError` path-lookup branch on `engine.system.paths()` alongside the `EngineError` test in `tests/web/test_movies.py:2790`.
- Low: Direct `configured_media_services(..., coord=coord, country="")` preserving explicit empty `country` instead of coordinator `"AU"` default.
