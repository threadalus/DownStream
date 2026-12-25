# QA Report — Issue #962 (v3)

- **PR:** #976 (`issue-962-unify-live-runs-movies-schedule`)
- **Base:** `main`
- **Security pass (`pr-security-review`):** 0 findings across all 7 modified production files (inline vulnerability review and false-positive filter).

## R3 Rebuild Fix (`[qa]` thread `PRRT_kwDOVvxFJs7I-OxC`)

- **Cause:** `MoviesScreen` and `MovieDetailScreen` share `queryKeys.movies` with `staleTime: 0` and `refetchOnMount: 'always'`. In `test_back_to_the_scrolled_movie_shelf_restores_the_filters_and_focus` (`tests/web/beta/test_beta_movies.py:219`) and `test_back_after_a_movie_leaves_the_results_keeps_the_filters_until_cleared` (`tests/web/beta/test_beta_movies.py:258`), opening `MovieDetailScreen` rendered from cache immediately while its mount `GET /api/movies` stayed in flight. Running `sync_movies(server)` and navigating back before that response finished let `MoviesScreen` deduplicate onto the pre-sync fetch under `-n 4` load.
- **Fix:** Wrapped detail navigation at `tests/web/beta/test_beta_movies.py:219-221` and `258-260` in `expect_response(re.compile(r"/api/movies$"))` and asserted `detail_movies.value.finished() is None` before calling `sync_movies(server)` and navigating back.
- **Stress verification:** 5 consecutive `-n 4 --dist worksteal` runs of both tests (45/45 executions) plus full 158/158 Chromium beta suite passed with 0 failures.

## AC Ledger

| AC | Unit / Component | E2E (Playwright) | Status |
|---|---|---|---|
| 1. `useLiveMergedRuns` reads `queryKeys.runs.live` without duplicate 3s polling loops | `frontend/src/features/series/useLiveMergedRuns.test.tsx:87-228` (4/4) | `tests/web/beta/test_beta_movies.py`, `test_beta_late_answers.py` | Pass |
| 2. `MoviesScreen`, `MovieDetailScreen`, `ScheduleScreen` share `queryKeys.movies`; `?refresh=1` and `ladderValue` dirty/focus guard hold | `frontend/src/features/movies/MoviesScreen.test.tsx:102-352` (4/4); `ScheduleScreen.test.tsx:300` | `tests/web/beta/test_beta_movies.py` (R3 fixed at lines 219-221, 258-260), `test_beta_late_answers.py` | Pass |
| 3. `ScheduleScreen` uses typed `useQuery` for `/api/schedule` and `/api/calendar`; `POST /api/hidden` updates `queryKeys.state` and `queryKeys.config` | `frontend/src/features/schedule/ScheduleScreen.test.tsx:299-316` | `tests/web/beta/test_beta_schedule.py` | Pass |
| 4. Existing `ScheduleScreen.test.tsx`, `movieHelpers.test.ts`, and new Movies/live-runs tests pass with `pnpm --dir frontend run check` (`test_benchmark_inventory.py` removed on `main` in #984 `fc5945278`) | `pnpm --dir frontend run check` (29 files / 414 Vitest + 4 check tests, eslint, tsc, vite build); `tools/ci/check_local.py --base origin/main` | 158/158 Chromium beta (`test_beta_movies.py`, `test_beta_schedule.py`, `test_beta_late_answers.py`), 5/5 stress runs (45/45), 158/158 web guard tests | Pass |

## Test gaps (not written)

- **Low:** `ScheduleScreen` `POST /api/hidden` error rollback when `toggleHiddenMutation` rejects is verified in Playwright (`test_beta_schedule.py`) rather than Vitest.
- **Low:** `QuickPickerDialog` 409 download conflict handling matches pre-existing behavior (no `?refresh=1` trigger in QuickPicker).

## Screenshots

- `desktop.png` (1920×1080 — Movies shelf, settled)
- `tablet.png` (1024×768 — Movie Detail after mount `GET /api/movies`, settled)
- `mobile.png` (375×667 — Schedule screen, settled)
- Forensics: 0 console errors, 0 page errors, 0 5xx responses.
