# QA Report — Issue #903 (v1)

- **PR:** #908 (`issue-903-unify-configured-service-discovery`)
- **Reviewed head:** `65b2e3718715e4c1249f87f9870eda794b783685`
- **Verdict:** ❌ Fail (bounced QA → Ready, `loop:rebuild-1`)
- **Visual checks:** n/a — backend service-discovery refactor with no UI changes; screenshots intentionally omitted.

## Acceptance Criteria Ledger

| AC | Status | Unit / Verification Proof |
|---|---|---|
| AC1: Shared helper in `eligibility.py` / `availability.py`, thin wrappers in `movies.py` and `availability.py` | ✅ Pass | `downstream/web/eligibility.py:304` (`configured_media_services`), `downstream/web/movies.py:268`, `downstream/web/availability.py:634`; verified by `tests/web/test_eligibility.py:181-237`, `tests/web/test_availability.py:95-190`, `tests/web/test_movies.py:220-290,2698-2800` |
| AC2: Existing selection semantics preserved (movie tag ordering + worker-routed, TV priority ordering + explicit search + service defaults, `ServiceInputs` reuse, movie cookie-path override) | ❌ Fail | Regression when `movies.configured_services` is called with `coord=None` (bound/default coordinator via `sync.on_coordinator(None)`). Details below. |
| AC3: Pytest suite passes with coverage for auth cookies, geofence, worker-routed services, priority ordering, and movie cookie-path override | ✅ Pass | `1055 passed` across `tests/web/test_availability.py`, `tests/web/test_movies.py`, `tests/web/test_web.py`, `tests/web/test_eligibility.py` |
| AC4: `python3 tools/ci/check_local.py` exits 0 | ✅ Pass | `python3 tools/ci/check_local.py --base origin/main` exited 0 (`ruff check`, `ruff format --check`, `bandit`, `mypy downstream/web`, `check_zero_residue.py`) |

## High Finding (Blocking — Needs App Code Fix)

### `movies.configured_services` regresses when `coord=None`

- **Location:** `downstream/web/movies.py:268-280`, `downstream/web/eligibility.py:325-328`
- **Prior behaviour (`origin/main`):** `movies.configured_services` opened `with sonarr_sync.on_coordinator(coord) as coord:`, which yields `sonarr_sync.current_coordinator()` when `coord is None` (`downstream/web/sync.py:390-394`).
- **New behaviour (`65b2e37`):** `movies.configured_services` forwards `coord=None` directly to `eligibility.configured_media_services`, which rejects `all_services is None and shared is None and coord is None` with `ValueError` and uses `contextlib.nullcontext()` when `coord is None`.

#### Witness 1 (`shared=None`, `coord=None`)
- **Call:** `with sync.on_coordinator(sync.COORDINATOR): movies.configured_services({}, None)`
- **Expected:** Resolves the active coordinator via `on_coordinator(None)` and discovers configured movie services from its engine and settings.
- **Actual:** Raises `ValueError: configured_media_services requires all_services, shared, or coord` at `downstream/web/eligibility.py:326`.

#### Witness 2 (`shared=ServiceInputs(...)`, `coord=None`)
- **Call:** `movies.configured_services({}, None, shared=shared)` with `SETTINGS["downloader_config_dir"]` set, `SETTINGS["cookies_dir"] == ""`, `SETTINGS["country"] == "AU"`, `shared.tv["country"] == ""`, and `shared.cookie_folder != str(engine.system.paths().cookies)`.
- **Expected:** Resolves the active coordinator, applies `override_shared_cookie_dir` (re-reading engine cookies instead of `TV_CK`), and falls back to `settings["country"] or "AU"` so AU-geofenced open services (`OPEN_AU`) stay included.
- **Actual:** Returns `['TV_CK']` — `active_coord` is `None`, so `override_shared_cookie_dir` is silently skipped and `OPEN_AU` is dropped.

#### What Fixed Looks Like
- Resolve `coord` in `movies.configured_services` via `coord=sonarr_sync.current_coordinator(coord)` (or `with sonarr_sync.on_coordinator(coord) as active_coord:`), **without** making `eligibility.configured_media_services` unconditionally resolve `coord=None` (so `availability.configured_services` and direct `configured_media_services()` calls do not read from the process-default coordinator).
- Add unit tests in `tests/web/test_movies.py` covering both `movies.configured_services(config, None)` and `movies.configured_services(config, None, shared=shared)` under `sync.on_coordinator(...)` with `downloader_config_dir` set.

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` (no vulnerabilities at confidence ≥ 8 across all 5 changed files; Bandit medium/medium clean).

## Test Gaps (Not Written — Medium/Low)

- Medium: `override_shared_cookie_dir` when `shared.cookie_folder is None` (e.g. `_service_context` cookie read failure) is not directly asserted in `tests/web/test_movies.py`.
- Low: `OSError` branch on `engine.system.paths()` alongside the existing `EngineError` test in `tests/web/test_movies.py:2790`.
