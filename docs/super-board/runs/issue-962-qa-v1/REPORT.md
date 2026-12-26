# QA Report — Issue #962 (v1)

- **PR:** #976 (`issue-962-unify-live-runs-movies-schedule`)
- **Base:** `main`
- **Security pass (`pr-security-review`):** 0 findings across 7 modified production files.

## AC Ledger

| AC | Unit / Component | E2E (Playwright) | Status |
|---|---|---|---|
| 1. `useLiveMergedRuns` reads `queryKeys.runs.live` without duplicate 3s polling loops | `frontend/src/features/series/useLiveMergedRuns.test.tsx:87-228` (4/4; added SSE-before-mount first-consumer fetch test, verified red-green) | `tests/web/beta/test_beta_movies.py`, `test_beta_late_answers.py` | Pass |
| 2. `MoviesScreen`, `MovieDetailScreen`, `ScheduleScreen` share `queryKeys.movies`; `?refresh=1` and `ladderValue` dirty/focus guard hold | `frontend/src/features/movies/MoviesScreen.test.tsx:102-265` (3/3; added clean `:focus-within` guard + detail `Check Again` `?refresh=1` test, verified red-green); `ScheduleScreen.test.tsx:300` | `tests/web/beta/test_beta_movies.py` (55/55), `test_beta_late_answers.py` | Pass |
| 3. `ScheduleScreen` uses typed `useQuery` for `/api/schedule` and `/api/calendar`; `POST /api/hidden` updates `queryKeys.state` and `queryKeys.config` | `frontend/src/features/schedule/ScheduleScreen.test.tsx:299-316` | `tests/web/beta/test_beta_schedule.py` | Pass |
| 4. Existing `ScheduleScreen.test.tsx`, `movieHelpers.test.ts`, and new tests pass with `pnpm --dir frontend run check` (`test_benchmark_inventory.py` removed on `main` in #984 `fc5945278`) | `pnpm --dir frontend run check` (29 files / 413 Vitest + 4 check tests, eslint, tsc, vite build) | 158/158 Chromium beta tests + 41/41 web guard tests | Pass |

## Test gaps (not written)

- **Medium:** `MovieDetailScreen` saving preferences and immediately editing `#mv-ladder` before the `queryKeys.movies` refetch settles (`forceSyncDraftRef` is cleared only on effect run, not on `onChange`).
- **Low:** `ScheduleScreen` `POST /api/hidden` failure rollback when `toggleHiddenMutation` rejects is verified in Playwright (`test_beta_schedule.py`) rather than Vitest.

## Screenshots

- `desktop.png` (1920×1080 — Movies shelf)
- `movie-detail-desktop.png` (1920×1080 — Movie Detail)
- `tablet.png` (1024×768 — Movie Detail)
- `schedule-desktop.png` (1920×1080 — Schedule)
- `mobile.png` (375×667 — Schedule)
- Forensics: 0 console errors, 0 page errors, 0 5xx responses.
