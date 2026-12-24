# QA Report — Issue #922 (v2)

- **PR:** #950 (`issue-922-isolate-cached-availability-schedule-calendar`)
- **Reviewed head:** `46bc3ebc19777c17beae65a54fcd25ce2f8ad1f8`
- **Verdict:** ✅ Pass (QA → Review)
- **Visual checks:** n/a — backend HTTP API handlers in `downstream/web/web.py` with no UI edits; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.

## Rebuild 1 Verification

- QA v1 High finding (`downstream/web/web.py:9191-9210`, uncached broadcast-schedule series misdated from `calendar.v1` using Sonarr's `airDateUtc`): **fixed** at `downstream/web/web.py:9203-9204` (`if sid in missing_sids and (shows.get(serie.get("tvdbId")) or {}).get("broadcast"): continue`) and pinned with past-dated episode `3002` in `tests/web/test_local_catalogue_contract.py:534, 580`.
- Uncached non-broadcast `release_gap` ranking: `_local_plans_for_shows` (`downstream/web/web.py:9153-9155`) falls back to `candidate_rows` when `sid not in plan_rows`, preserving same-evening 15-minute offset between episodes `2001` and `2002` (`tests/web/test_local_catalogue_contract.py:595-597`).

## Acceptance Criteria Ledger

| AC | Status | Unit / HTTP Contract Proof | Component / E2E |
|---|---|---|---|
| AC1: On a mounted cold TV shelf with a cached availability entry, `GET /api/series/{tvdb}/availability?cached=1` returns HTTP 200 with `{"tvdb_id": tvdb, "cached": true, "services": []}`, sets `tv_shelf.wake`, and makes zero live Sonarr calls | ✅ Pass | `tests/web/test_local_catalogue_contract.py:396-458` (`test_cached_series_availability_on_cold_tv_shelf_wakes_shelf_without_live_sonarr`) passed on `46bc3ebc1` against real `build_app()` with `_PoisonedSonarr`. | n/a — backend HTTP handler only |
| AC2: Existing warm `series_availability` (including locked shelf and local 404) and non-cached cold-shelf tests in `tests/web/test_local_catalogue_contract.py` remain green | ✅ Pass | `tests/web/test_local_catalogue_contract.py:322-392` (warm `?cached=1`, locked shelf saved-snapshot read, local 404, stale-source isolation, non-cached cold-shelf fallback) passed on `46bc3ebc1`. | n/a — backend HTTP handler only |
| AC3: On a warm TV shelf with one or more series absent from the local episode cache, `GET /api/schedule` and `GET /api/calendar` return HTTP 200 from locally cached and calendar rows with zero live Sonarr calls | ✅ Pass | `tests/web/test_local_catalogue_contract.py:466-620` (partial miss with `calendar.v1` coverage and without `calendar.v1`, uncached broadcast past-dated episode `3002` excluded, uncached `release_gap` 15-min offset verified) and `tests/web/test_web_perf.py:2604-2616` passed on `46bc3ebc1`. | n/a — backend HTTP handlers only |
| AC4: Missing series IDs encountered during local Schedule or Calendar reads are queued via `cache.queue_refresh` strictly on the async event loop (never inside a synchronous worker thread) | ✅ Pass | `tests/web/test_local_catalogue_contract.py:560-620` asserts `asyncio.get_running_loop() is loop` and `threading.current_thread() is loop_thread` on every `queue_refresh` call; `tests/web/test_web_perf.py:2616-2637` confirms mid-read connection changes return 503 with `cache.refresh_requested == set()`. | n/a — event-loop identity verified in-process |
| AC5: Legacy bare apps without mounted TV shelf and episode cache keep their existing fallback, and `tests/web/test_local_catalogue_contract.py`, `tests/web/test_web_perf.py`, and `tests/web/test_lock_hygiene_guard.py` pass | ✅ Pass | Bare-app fallbacks pass (`tests/web/test_local_catalogue_contract.py:460-463`, `tests/web/test_web_perf.py:2406-2410`, `2772-2775`); AC5 targeted suite 109/109 passed; expanded web suite 154/154 passed; full verify Python suite 19314/19314 passed (16 skipped); `pnpm --dir frontend run check` 385/385 passed; `check_local.py` clean. | n/a — backend suites |

## Commands Run

- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/web/test_local_catalogue_contract.py tests/web/test_web_perf.py tests/web/test_lock_hygiene_guard.py -q` → **109 passed in 4.93s**
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/web/test_local_catalogue_contract.py tests/web/test_web_perf.py tests/web/test_lock_hygiene_guard.py tests/web/test_error_redaction_guard.py tests/web/test_module_map.py tests/web/test_episode_cache.py -q` → **154 passed in 15.68s**
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n auto --dist loadfile tests/downloader tests/web tests/services --ignore=tests/web/beta -m 'not live and not slow and not process' -q` → **19314 passed, 16 skipped in 147.48s**
- `pnpm --dir frontend run check` → **typecheck clean, eslint clean, 385/385 vitest passed, vite build succeeded**
- `python3 tools/ci/check_local.py --base origin/main` → **ruff check, ruff format, bandit (medium/medium), mypy (32 source files), frontend checks, zero-residue all passed**

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` on `46bc3ebc1`.
- Auth middleware (`password_required`, `same_origin_only`) unchanged; `missing_sids` derives strictly from server-owned `snapshot["series"]` IDs; `connection_key` re-checks guard both response emission and `cache.queue_refresh`; Bandit medium/medium and `tests/web/test_error_redaction_guard.py` pass with zero high-confidence (≥ 8) vulnerabilities.

## Test Gaps (Not Written — Medium/Low)

- **Medium:** Locked cold TV shelf (`tv_shelf.lock.locked()`) with `?cached=1` and no matching saved snapshot (wakes `tv_shelf` and returns empty cached payload with zero live Sonarr calls); partial `calendar.v1` window overlap (`cal is not None` and `cal_covers is False`) with mixed cached and uncached series.
- **Low:** All series absent from `episodes.v2` (0 cached) on a warm TV shelf; empty `missing_sids` skips invoking `cache.queue_refresh`.
