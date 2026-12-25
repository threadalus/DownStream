# QA Report — Issue #965 (PR #995) — v2 (PASS)

Reviewed head before QA evidence commit: `de3b16a2094d6945b0988d91f9fcd0876412f94b` (`issue-965-series-sheets-inbox`).

## Acceptance Criteria

- **AC1 (Shared `queryKeys.inbox` with 15 s bell / 2 s remote-ask polling):** PASS
  - `frontend/src/features/series/SeriesSheets.test.tsx:66-89` verifies simultaneous `NotificationBell` + `RemoteAskBanner` share `queryKeys.inbox` with 1 deduplicated read, 2 s polling while matching is active, and 15 s polling while only the bell is open.
  - `frontend/src/features/series/SeriesSheets.test.tsx:91-117` verifies a mid-POST 2 s `GET /api/inbox` poll is aborted (`midSignal?.aborted === true`) in `inboxActionMutation.onSuccess` (`frontend/src/app/NotificationBell.tsx:192`) so stale data cannot overwrite `unread` or `lastSync`.
  - `tests/web/beta/test_beta_notifications.py:338-390` (`[chromium-refresh]` and `[chromium-mark_read]`) passes end to end in Chromium, confirming reopen deduplication and `AbortSignal` cancellation of both pre-POST and mid-POST `/api/inbox` fetches.
- **AC2 (`SeriesSettingsSheet`, `SeriesMatchPanel`, `TrackPickerSheet` typed queries/mutations + leave guards + `runtime.drafts`):** PASS
  - `frontend/src/features/series/queries.test.ts:47-61` (2/2) verifies `release`, `profiles`, and `services` query keys and signal-aware `queryOptions`.
  - `frontend/src/features/series/SeriesSheets.test.tsx:147-233` (6/6) verifies `SeriesSettingsSheet` typed queries, learned release zone query, language mutation, leave-guard prompt, two-step partial failure, and `TrackPickerSheet` tracks mutation with stale-response sequence guards.
  - `frontend/src/features/series/SeriesMatchPanel.test.tsx` (57/57) verifies search/probe/save mutations, validation, 409 conflicts, discard prompt, and `runtime.drafts` preservation.
- **AC3 (`POST /api/hidden` updates both `queryKeys.state` and `queryKeys.config`):** PASS
  - `frontend/src/features/series/SeriesSheets.test.tsx:177-179,194` verifies `useSeriesHiddenMutation` updates both `queryKeys.state` and `queryKeys.config` to `[900001]` on success and preserves `[]` on 500 failure.
  - Beta Playwright suites `test_beta_series.py` and `test_beta_schedule.py` pass.
- **AC4 (Existing `SeriesMatchPanel.test.tsx`, new inbox/sheet tests, `pnpm --dir frontend run check`, Python/Playwright suites):** PASS
  - `pnpm --dir frontend run check`: PASS (eslint, tsc, 434 Vitest tests, 4 `check.test.mjs`, vite build).
  - `tests/web/test_benchmark_inventory.py`: confirmed removed on `main` in #984 (`fc5945278`).
  - Full Python unit suite (`tests/downloader tests/web tests/services --ignore=tests/web/beta`): PASS (18,870 passed, 16 skipped).
  - PR-selected beta Playwright suites + `test_beta_schedule.py` + `test_beta_sheet_drag.py` + `test_beta_frontend_stability.py`: PASS (588 passed, including `test_beta_notifications.py` 12/12).
  - `ruff check tests/web/beta/test_beta_notifications.py`: PASS.

## Security Pass

- `pr-security-review`: 0 findings on `origin/main...HEAD`. All dynamic path/query parameters (`zone`, `service`, `loginId`, `item.action.run`) use `encodeURIComponent`; inbox action paths are union-typed and response-validated via `parseInboxPayload`; no unsafe DOM/XSS sinks, auth bypasses, or secret exposures introduced.

## Test Gaps (not written — Medium/Low)

- `NotificationBell` closed-state polling suppression (`open={false}` triggers 0 `/api/inbox` requests) and `inboxActionMutation` error alert rendering in `SeriesSheets.test.tsx`.
- `RemoteAskBanner` submit error rendering (`.fnote.bad`) and input/error reset when `shownId` changes in `SeriesSheets.test.tsx`.
- `useSeriesHiddenMutation` (`frontend/src/features/series/queries.ts:171-181`) cancels `queryKeys.config` in `onSuccess` but not `queryKeys.state` (mirrors `saveConfig` in `AppRuntimeContext.tsx:334`).

## Visual Proof

- `desktop.png` (1920x1080): Notification Bell open with Requests 1 / Updates 1, unread item, Mark all read button, and Sync footer (`Last sync 3 min ago · Next sync in 12 min`).
- `tablet.png` (1024x768): Harbor Lights Series Settings sheet open with Service priority and Hide from Schedule switch.
- `mobile.png` (375x667): Notification Bell open at mobile width with loaded item and Sync footer.
- Console errors: 0 · Page errors: 0.
