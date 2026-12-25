# QA Report — Issue #966 (PR #996) — v1 (PASS)

Reviewed builder head before QA additions: `f212b7fffdf4c0fec355169fbce566ef9c219174` (`issue-966-migrate-downloads-queries`).

## Acceptance Criteria

- **AC1 (Parameterized `useQuery` hooks for paginated `/api/runs`, `/api/leftovers`, job options, downloader logs, and `SignInLock`-safe `queryKeys.busy`):** PASS
  - `frontend/src/features/downloads/DownloadsScreen.test.tsx:52-77` verifies parameterized `useInfiniteQuery` for `/api/runs` (`run_id`, `offset=20`, `outcome=failed`), `leftoversQueryOptions` for `/api/leftovers`, `useJobOptionsQuery` for `/api/jobs/job-1/options`, `useDownloaderLogQuery` for `/api/downloader/log?ref=123abc` (plain-text rendering of `<b>missing</b>`), and `queryKeys.busy` reads without triggering `/api/busy` while `SignInLock` is active.
  - `tests/web/beta/test_beta_downloads.py` (`test_real_paginated_runs_filter_show_more_and_deep_link`, `test_error_reference_shows_matching_log_entry_as_text`, and 65 other browser tests) passes end to end in Chromium.
- **AC2 (All run, job, queue, and leftover actions use typed `useMutation` hooks with `SignInLock`-safe cache invalidation):** PASS
  - `frontend/src/features/downloads/DownloadsScreen.test.tsx:96-99,102-128,153-200` verifies every mutation in `useDownloadsMutations` (`sendInput`, `retryDownload` + 500 error rollback, `saveJobOptions`, `stopRun`, `clearRuns`, `deferRetry`, `jobControl` pause/resume/stop/delete/pause-all/resume-all, `queue` add/remove, `leftover` import/delete), confirming 0 `/api/busy` fetches during `SignInLock` and busy refresh when `SignInLock` is inactive.
  - Mutation red-green proof: removing `store.clearRetries(body.episodeIds)` in `queries.ts` made `DownloadsScreen.test.tsx:153-200` fail; restoring it passed.
- **AC3 (Controlled React prompt state keyed by `runId:promptId`, surviving refetches and `/downloads` ↔ `/downloads/log/$run` switches without DOM scraping):** PASS
  - `frontend/src/features/downloads/DownloadsScreen.test.tsx:79-100,130-151` verifies controlled `value`/`onChange` prompt inputs survive `invalidateQueries`, route remounts between `/downloads` and `/downloads/log/$run`, different `promptId` on the same run, same `promptId` across different `runId`s, failed submits, and clear on successful submit or `resetSession()`.
  - Mutation red-green proof: changing `promptAnswerKey` to return `promptId` only made `DownloadsScreen.test.tsx:130-151` fail; restoring `${runId}:${promptId}` passed.
  - Verified live in Chromium across desktop, tablet, and mobile viewports: typed MFA code `481516` survives switching to `/downloads/log/$run` and back with 0 console or page errors.
- **AC4 (Retry-origin metadata survives `invalidateQueries`, plus screen tests, `pnpm --dir frontend run check`, and benchmark inventory):** PASS
  - `frontend/src/features/downloads/DownloadsScreen.test.tsx:102-128` verifies both pending (`Retrying…`) and queued (`Retry queued`) retry origins survive `runtime.queryClient.invalidateQueries()` and route remounts, and reset on `runtime.resetSession()`.
  - `pnpm --dir frontend run check`: PASS (eslint, tsc, 35 files / 439 Vitest tests + 4 `check.test.mjs`, vite build).
  - `tests/web/test_benchmark_inventory.py`: confirmed removed on `main` in #984 (`fc5945278`); `uv run ... python3 tools/ci/benchmark_inventory.py` exits 0 with valid JSON inventory.
  - Full Python unit suite (`tests/downloader tests/web tests/services --ignore=tests/web/beta`): PASS (18,870 passed, 16 skipped).
  - PR-selected Playwright beta suites (`test_beta_downloads.py`, `test_beta_config_and_budget.py`, `test_beta_csp_and_xss.py`): PASS (75 passed).

## Security Pass

- `pr-security-review`: 0 findings on `origin/main...HEAD`.
  - Dynamic path/query inputs (`batch`, `refCode`, `runId`, `id`) use `encodeURIComponent` or `URLSearchParams`; `jobControl`/`leftover` path segments are closed TypeScript unions; `ErrorRefDialog` renders log text as a React text node (no `dangerouslySetInnerHTML`); `SignInLock` guards all `/api/busy` reads and invalidations; prompt answers live in a per-`AppRuntime` `WeakMap` store cleared on submit success and `resetSession()`.

## Test Gaps (not written — Medium/Low)

- `DownloadsScreen.tsx:203-210`: if `appState.dl_options` is absent and `/api/ui/config` fails for one job, clicking Options on a different job (`same === false`) keeps `needsUiConfigFetch` true without retrying `uiConfigQuery`.
- `DownloadsScreen.tsx:769`: pre-existing React key `q-${prompt.id}` collides if two simultaneous live runs emit the same `prompt.id` on the same frame (prompt input state itself stays isolated by `runId:promptId`).
- `DownloadsScreen.test.tsx`: `FailedScreen` initial load-error branch and offline reconnect banner are covered in `test_beta_downloads.py`, not duplicated in Vitest.

## Visual Proof

- `desktop.png` (1920x1080): Downloads screen with active job (`64% · 3 of 5 tracks`, `14.8 MB/s`), `Needs Your Answer` prompt holding `481516` across `/downloads/log/$run` switch, Ready to Import leftover, Queued row, and History filters.
- `tablet.png` (1024x768): Downloads screen at tablet width retaining `481516` after closing the run log.
- `mobile.png` (375x667): Downloads screen at mobile width showing active progress, prompt card, and Downloads nav badge.
- Console errors: 0 · Page errors: 0.
