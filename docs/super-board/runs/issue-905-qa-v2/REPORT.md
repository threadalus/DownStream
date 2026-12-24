# QA Report — Issue #905 (v2 — PASS)

- **PR:** #917 (`issue-905-upgrade-check-scope`)
- **Reviewed head:** `8854456c0e0d6239b6ef9c98388f56e3c58acbcb`
- **Verdict:** PASS — advance `QA → Review`
- **Security pass (`pr-security-review`):** 0 findings

## AC Verification

| AC | Status | Proof |
|---|---|---|
| AC1 — Shared target scope (`kind: "series" \| "movie"`, positive `id`) in `upgrades_action`, `scan_upgrades`, `upgrade_check_due`, legacy `series` compat | ✅ Pass | `tests/web/test_web.py:11579-11595`, `tests/web/test_web.py:11920-11947`, `tests/web/test_movies.py:3327-3355` |
| AC2 — Skipped movies and TV series appear in shared "Not Checked" rendered by `UpgradesScreen.tsx` with correct routes | ✅ Pass | `tests/web/test_movies.py:3359-3420`, `frontend/src/features/upgrades/UpgradesScreen.test.tsx:30-84`, `tests/web/beta/test_beta_quality_upgrades.py:456-477`; cold-open capture renders `Not Checked 3` (`Harbor Lights` + `The Long Field` → `#/settings/quality`, `The Long Harbor (2021)` → `#/movies/700001`) across desktop, tablet, and mobile with 0 console/page/5xx errors |
| AC3 — `uv run pytest -c pyproject.toml tests/web/test_movies.py tests/web/test_web.py -q` passes | ✅ Pass | 1008 passed (32.16s); 20/20 consecutive runs of `test_movie_upgrades_from_search_appear_before_a_full_check` passed; 6/6 guard suites passed |
| AC4 — `pnpm --dir frontend test` passes with movie & TV coverage in `UpgradesScreen` | ✅ Pass | 25/25 test files, 375/375 tests passed (`frontend/src/features/upgrades/UpgradesScreen.test.tsx:30-84`) |
| AC5 — `python3 tools/ci/check_local.py` exits 0 | ✅ Pass | Exit 0 (ruff, ruff format, bandit, mypy, tsc, eslint, vitest) |

## QA v1 Defects Re-checked

1. **Cold-cache `notChecked` drop (`web.py`, `UpgradesScreen.tsx`) — Fixed.** `_cached_shelf_snapshot` reads saved snapshots while locked, `_not_checked_items` returns `notCheckedIncomplete: true` when a needed shelf is cold, and `UpgradesScreen` merges client series immediately and polls until complete (`test_beta_quality_upgrades.py` 36/36, `test_beta_series_upgrades.py` 26/26, cold-open screenshots `after-fix-*.png` show `Not Checked 3`).
2. **`GET /api/upgrades` wake race (`web.py`) — Fixed.** `_not_checked_items` only queues wakes for libraries with configured `skip_upgrades` entries and `upgrades()` calls `shelf.wake.set()` after all awaits (`test_upgrades_cold_payload_skips_tv_wake_without_skipped_series` + 20/20 consecutive runs of `test_movie_upgrades_from_search_appear_before_a_full_check`).

## Test Gaps (not written)

- **Medium:** Unit tests for `parse_upgrade_scope` boundary inputs (`id: 0`, `-1`, `1_000_000_000`, `targets: "bad"`, `targets: [123]`, combined `targets` + `series`, `series: [0, True]`) in `tests/web/test_web.py`.
- **Medium:** Unit test verifying a targeted movie scan clears a resolved movie upgrade and keeps a failed movie's prior upgrade in `tests/web/test_movies.py`.
