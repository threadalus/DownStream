# QA Report — Issue #922 (v1)

- **PR:** #950 (`issue-922-isolate-cached-availability-schedule-calendar`)
- **Reviewed head:** `d8e8be185a68a1daf7175fd18f36107e469dd047`
- **Verdict:** ❌ Fail (bounced QA → Ready, `loop:rebuild-1`)
- **Visual checks:** n/a — backend HTTP API handlers in `downstream/web/web.py` with no UI edits; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.

## Acceptance Criteria Ledger

| AC | Status | Unit / HTTP Contract Proof |
|---|---|---|
| AC1: On a mounted cold TV shelf with a cached availability entry, `GET /api/series/{tvdb}/availability?cached=1` returns HTTP 200 with `{"tvdb_id": tvdb, "cached": true, "services": []}`, sets `tv_shelf.wake`, and makes zero live Sonarr calls | ✅ Pass | `tests/web/test_local_catalogue_contract.py:396-458` (`test_cached_series_availability_on_cold_tv_shelf_wakes_shelf_without_live_sonarr` passed against `build_app()` with `_PoisonedSonarr` on `d8e8be185`). |
| AC2: Existing warm `series_availability` (including locked shelf and local 404) and non-cached cold-shelf tests in `tests/web/test_local_catalogue_contract.py` remain green | ✅ Pass | `tests/web/test_local_catalogue_contract.py:322-391` (warm `?cached=1`, locked shelf saved-snapshot read, local 404, stale-source isolation, and non-cached cold-shelf fallback all passed on `d8e8be185`). |
| AC3: On a warm TV shelf with one or more series absent from the local episode cache, `GET /api/schedule` and `GET /api/calendar` return HTTP 200 from locally cached and calendar rows with zero live Sonarr calls | ❌ Fail | Partial miss returns HTTP 200 with zero live Sonarr calls, but `_local_schedule_items` (`downstream/web/web.py:9191-9210`) misdates an uncached broadcast-schedule series using Sonarr's `airDateUtc` from `calendar.v1` and emits a false-positive late episode. |
| AC4: Missing series IDs encountered during local Schedule or Calendar reads are queued via `cache.queue_refresh` strictly on the async event loop (never inside a synchronous worker thread) | ✅ Pass | `tests/web/test_local_catalogue_contract.py:557-612` asserts `asyncio.get_running_loop() is loop` and `threading.current_thread() is loop_thread` on every `queue_refresh` call; `tests/web/test_web_perf.py:2616-2637` confirms mid-read connection changes abort with 503 without queueing stale refreshes. |
| AC5: Legacy bare apps without mounted TV shelf and episode cache keep their existing fallback, and `tests/web/test_local_catalogue_contract.py`, `tests/web/test_web_perf.py`, and `tests/web/test_lock_hygiene_guard.py` pass | ❌ Pending | Bare-app fallbacks pass (`test_local_catalogue_contract.py:460-463`, `test_web_perf.py:2406-2408`, `2772`) and 154/154 web tests + `check_local.py` (ruff, ruff format, bandit, mypy, frontend check, zero-residue) pass; pending rebuild and regression test for the High finding below. |

## High Finding (Blocking — Needs App Code Fix)

### 1. Uncached broadcast-schedule series is misdated from `calendar.v1` in `GET /api/schedule`

- **Location:** `downstream/web/web.py:9191-9210` (`_local_schedule_items`)
- **Witness:** Warm TV shelf with managed broadcast Series 3 (`broadcast: {"from": "S01E01", "start": "<next_week>", "time": "20:30"}`), episode `3002` (S01E01, `hasFile=False`, `monitored=True`, Sonarr `airDateUtc` = 2 days ago) present in `calendar.v1`, and Series 3 evicted from `episodes.v2`.
- **Expected:** `GET /api/schedule` returns `missing: []` for Series 3 (matching the warm episode-cache result `[]` and `_local_calendar_items`'s broadcast handling), never dating broadcast-scheduled episodes by Sonarr's `airDateUtc`, while still queueing `"3"` via `cache.queue_refresh`.
- **Actual (verified on `d8e8be185`):**
  - Warm `episodes.v2`: `GET /api/schedule` → `missing: []`
  - Evicted `episodes.v2`: `GET /api/schedule` → `missing: [(3002, '2026-12-22T08:34:01.067028Z', '2026-12-22T20:30:00+11:00')]`
  - Cause: `_local_schedule_items` adds broadcast series to both `candidate_sids` and `plan_sids`. On a cache miss, `_local_episode_source` omits `sid` from `plan_rows` (so `broadcast_dates` returns `{}` and `dated` is empty), while still returning `cal_by_sid.get(sid, [])` in `candidate_rows[sid]`. The `non_broadcast` loop then emits the episode under Sonarr's `airDateUtc`, and `wanted_automatically` falls back to Sonarr's date because `ReleasePlan(show, [])` has empty `slots`.
- **Rung / target file:** `build_app()` HTTP contract test in `tests/web/test_local_catalogue_contract.py`; fix in `downstream/web/web.py` (`_local_schedule_items`).

## What Fixed Looks Like

1. In `downstream/web/web.py::_local_schedule_items`, skip `sid` in the `non_broadcast` loop when `(shows.get(serie.get("tvdbId")) or {}).get("broadcast")` is configured and `sid in missing_sids` (equivalently `sid not in plan_rows`), matching `_local_calendar_items` so uncached broadcast shows are not misdated from `calendar.v1` while their episode-cache refresh is queued.
2. Extend `test_schedule_and_calendar_partial_episode_cache_misses_stay_local_and_queue_on_event_loop` in `tests/web/test_local_catalogue_contract.py` with a past-dated Sonarr episode on uncached broadcast Series 3 (whose broadcast schedule starts in the future) and assert `GET /api/schedule` excludes it while still queueing `"3"`.

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` — no high-confidence (≥ 8) vulnerabilities introduced across `downstream/web/web.py`, `tests/web/test_local_catalogue_contract.py`, and `tests/web/test_web_perf.py`. Auth middleware is unchanged, `missing_sids` derives strictly from internal catalogue snapshot IDs, connection-key re-checks prevent cross-connection reads or refreshes, and Bandit medium/medium + `tests/web/test_error_redaction_guard.py` pass.

## Test Gaps (Not Written — Medium/Low)

- Medium: Locked cold TV shelf (`tv_shelf.lock.locked()`) with `?cached=1` and no matching saved snapshot (wakes `tv_shelf` and returns empty cached payload with zero live Sonarr calls); partial `calendar.v1` window overlap (`cal is not None` and `cal_covers is False`) with mixed cached and uncached series.
- Low: All series absent from `episodes.v2` (0 cached) on a warm TV shelf; `missing_sids` empty skips calling `cache.queue_refresh`.
