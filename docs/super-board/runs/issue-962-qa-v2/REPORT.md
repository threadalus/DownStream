# QA Report — Issue #962 (v2)

- **PR:** #976 (`issue-962-unify-live-runs-movies-schedule`)
- **Verified code head:** `f65258c77d08eab34bb0c882b29d70f6d4243c89`
- **Base:** `main`
- **Security pass (`pr-security-review`):** 0 findings across all 7 modified production files (inline vulnerability review and false-positive filter).

## R1 Rebuild Verification

- Confirmed `frontend/src/features/movies/MovieDetailScreen.tsx:150-165,629-634`: `hold` evaluates `formDirtyRef.current || (!force && Boolean(formRef.current?.matches(':focus-within')))`, `#mv-ladder` `onChange` clears `forceSyncDraftRef.current = false` and sets `formDirtyRef.current = true`, and `moviesQuery.error` clears `forceSyncDraftRef.current = false`.
- Verified non-tautological regression test `frontend/src/features/movies/MoviesScreen.test.tsx:268-352` passes (covers both post-save edit before deferred refetch settles and failed post-save `GET /api/movies` 500 followed by clean focused refresh).

## AC Ledger

| AC | Unit / Component | E2E (Playwright) | Status |
|---|---|---|---|
| 1. `useLiveMergedRuns` reads `queryKeys.runs.live` without duplicate 3s polling loops | `frontend/src/features/series/useLiveMergedRuns.test.tsx:87-228` (4/4: multi-consumer dedup, 3s waiting/`left` poll, 500 retry, session reset, SSE-seeded first mount) | `tests/web/beta/test_beta_movies.py`, `test_beta_late_answers.py`, `test_beta_series.py`, `test_beta_core_paths.py` | Pass |
| 2. `MoviesScreen`, `MovieDetailScreen`, `ScheduleScreen` share `queryKeys.movies`; `?refresh=1` and `ladderValue` dirty/focus guard hold | `frontend/src/features/movies/MoviesScreen.test.tsx:102-352` (4/4 incl. R1 post-save edit & failed-refetch guard); `ScheduleScreen.test.tsx:300` | `tests/web/beta/test_beta_movies.py`, `test_beta_late_answers.py` | Pass |
| 3. `ScheduleScreen` uses typed `useQuery` for `/api/schedule` and `/api/calendar`; `POST /api/hidden` updates `queryKeys.state` and `queryKeys.config` | `frontend/src/features/schedule/ScheduleScreen.test.tsx:299-316` | `tests/web/beta/test_beta_schedule.py` | Pass |
| 4. Existing `ScheduleScreen.test.tsx`, `movieHelpers.test.ts`, and new Movies/live-runs tests pass with `pnpm --dir frontend run check` (`test_benchmark_inventory.py` removed on `main` in #984 `fc5945278`) | `pnpm --dir frontend run check` (29 files / 414 Vitest + 4 check tests, eslint, tsc, vite build) | 158/158 Chromium beta (`test_beta_movies.py`, `test_beta_schedule.py`, `test_beta_late_answers.py`) + 244/244 (`test_beta_series.py`, `test_beta_core_paths.py`) + 72/72 web guard tests | Pass |

## Test gaps (not written)

- **Low:** `ScheduleScreen` `POST /api/hidden` error rollback when `toggleHiddenMutation` rejects is verified in Playwright (`test_beta_schedule.py`) rather than Vitest.
- **Low:** `QuickPickerDialog` 409 download conflict handling matches pre-existing behavior (no `?refresh=1` trigger in QuickPicker).

## Screenshots

- `desktop.png` (1920×1080 — Movies shelf)
- `movie-detail-desktop.png` (1920×1080 — Movie Detail after Quality preference save)
- `tablet.png` (1024×768 — Movie Detail)
- `schedule-desktop.png` (1920×1080 — Schedule, loaded)
- `mobile.png` (375×667 — Schedule, loaded)
- Forensics: 0 console errors, 0 page errors, 0 5xx responses.
