# QA Report — Issue #905 (v1 — FAIL)

- **PR:** #917 (`issue-905-upgrade-check-scope`)
- **Reviewed head:** `5b89080bebd304da672cd5a1b3e1c2d84429e4ca`
- **Verdict:** FAIL — bounce `QA → Ready` (`loop:rebuild-1`)
- **Security pass (`pr-security-review`):** 0 findings

## AC Verification

| AC | Status | Proof / Reason |
|---|---|---|
| AC1 — Shared target scope (`kind: "series" \| "movie"`, positive `id`) in `upgrades_action`, `scan_upgrades`, `upgrade_check_due`, legacy `series` compat | ✅ Pass | `tests/web/test_web.py:11579-11595`, `tests/web/test_web.py:11920-11947`, `tests/web/test_movies.py:3327-3355` |
| AC2 — Skipped movies and TV series appear in shared "Not Checked" rendered by `UpgradesScreen.tsx` with correct routes | ❌ Fail | Fails on cold shelves: `tests/web/beta/test_beta_quality_upgrades.py:460` (`test_upgrades_lists_all_managed_series_with_upgrades_off`) fails 100% (`Not Checked 2` missing); with Radarr configured + skipped movie (`capture-meta.json`), opening `#/downloads/upgrades` directly renders only the 2 TV series and omits the skipped movie because `movie_shelf` is cold and `UpgradesScreen` never refreshes once shelves warm. |
| AC3 — `uv run pytest -c pyproject.toml tests/web/test_movies.py tests/web/test_web.py -q` passes | ❌ Fail | `tests/web/test_movies.py:3290` (`test_movie_upgrades_from_search_appear_before_a_full_check`) fails intermittently (~1 in 3–5 runs) with `assert len(responses.calls) == calls` (`9 == 8`): `_not_checked_items` (`downstream/web/web.py:16433`) wakes `tv_shelf` mid-request, firing `GET http://sonarr:8989/api/v5/series` during `GET /api/upgrades`. |
| AC4 — `pnpm --dir frontend test` passes with movie & TV coverage in `UpgradesScreen` | ✅ Pass | 25/25 test files, 374/374 tests pass (`frontend/src/features/upgrades/UpgradesScreen.test.tsx:30-59`). |
| AC5 — `python3 tools/ci/check_local.py` exits 0 | ✅ Pass | Exited 0. |

## Defects Found

### 1. Cold-cache `notChecked` drops skipped series and movies on initial `/downloads/upgrades` load
- **Where:** `downstream/web/web.py:16414-16441`, `frontend/src/features/upgrades/UpgradesScreen.tsx:284-290`
- **Repro:** `uv run pytest -c pyproject.toml tests/web/beta/test_beta_quality_upgrades.py -k test_upgrades_lists_all_managed_series_with_upgrades_off -vv`
- **Expected:** Opening `#/downloads/upgrades` directly shows all managed TV series and Radarr movies with `skip_upgrades: true` (e.g. `Not Checked 2` in the existing beta test; `Not Checked 3` when a skipped movie is also configured).
- **Actual:** When `tv_shelf` is cold/locked during `/api/state` boot, `_not_checked_items` returns `[]` and `/api/upgrades` emits `"notChecked": []`. `UpgradesScreen.tsx:285` checks `if (Array.isArray(data?.notChecked)) return data.notChecked;`, hiding the `appState.series` fallback so `Not Checked` vanishes completely. Likewise, when `movie_shelf` is cold (user opens `#/downloads/upgrades` before `#/movies`), `_not_checked_items` omits skipped movies and `UpgradesScreen` never re-fetches once `movie_shelf` finishes warming (`before-fix-desktop.png`, `before-fix-tablet.png`, `before-fix-mobile.png` show `Not Checked 2` instead of `3`).
- **What fixed looks like:** Skipped TV series render immediately even if `tv_shelf` was cold/locked when `/api/upgrades` ran, and skipped movies appear on `#/downloads/upgrades` without requiring a manual page reload once `movie_shelf` warms (and `test_upgrades_lists_all_managed_series_with_upgrades_off` plus a beta test with a skipped movie both pass).

### 2. `GET /api/upgrades` wakes `tv_shelf` mid-request, causing intermittent Sonarr call during cold `/api/upgrades`
- **Where:** `downstream/web/web.py:16421-16439`, `downstream/web/web.py:16487-16488`
- **Repro:** Run `uv run pytest -c pyproject.toml tests/web/test_movies.py -k test_movie_upgrades_from_search_appear_before_a_full_check -q` in a loop (fails ~1 in 3–5 runs with `assert 9 == 8`, extra call `GET http://sonarr:8989/api/v5/series`).
- **Expected:** `GET /api/upgrades` on a cold cache makes 0 extra Sonarr/Radarr HTTP calls during the request (`len(responses.calls) == calls`).
- **Actual:** `_not_checked_items` calls `tv_shelf.wake.set()` even when no series in config has `skip_upgrades: true`, and awaits `_run_ui_sync` / `movie_shelf.read` after shelf wakes, allowing the background `tv_shelf` sync to execute `GET http://sonarr:8989/api/v5/series` before `GET /api/upgrades` finishes.
- **What fixed looks like:** Only wake a cold shelf in `_not_checked_items` when config actually has a skipped entry for that library (and defer `wake.set()` until after awaits in `upgrades`), so `test_movie_upgrades_from_search_appear_before_a_full_check` passes reliably across 15+ consecutive runs.

## Test Gaps (not written — blocked on app fixes)
- **High (needs app fix):** Beta Playwright test covering direct open of `#/downloads/upgrades` with both skipped TV series and skipped Radarr movie (`tests/web/beta/test_beta_quality_upgrades.py`).
- **Medium:** Unit tests for `parse_upgrade_scope` boundary inputs (`id: 0`, `-1`, `1_000_000_000`, `targets: "bad"`, `targets: [123]`, combined `targets` + `series`).
- **Medium:** Unit test verifying a targeted movie scan clears a resolved movie upgrade and keeps a failed movie's prior upgrade.
- **Low:** Vitest test for a skipped movie with `year: null` in `UpgradesScreen.test.tsx`.
