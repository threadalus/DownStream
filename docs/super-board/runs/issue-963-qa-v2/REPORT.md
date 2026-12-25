# QA Report v2 — Issue #963 (PR #985)

- **AC1 (Availability keys & cached isolation):** PASS — `queries.test.ts:11-45`, `SeriesMatchPanel.test.tsx:2570-2613` (`?cached=1` only + `focusManager`/`onlineManager` no-refetch), live Chromium (`?cached=1` only, 0 refetches on focus/visibility/online).
- **AC2 (Probe mutations & sequence guards):** PASS — `SeriesMatchPanel.test.tsx:2580-2753` (stale probe, stale `?cached=1`, out-of-order quality probes, `deferRefresh`, save error/recovery) + `test_beta_series.py` / `test_beta_recheck.py` / `test_beta_late_answers.py` (491/491 across 7 Playwright suites).
- **AC3 (No raw `/api/state` bypass):** PASS — `SeriesDetailScreen.tsx:38-51` (`cancelQueries` + `refetch()`), `SeriesMatchPanel.test.tsx:2531-2652`, `test_beta_series.py:1044`.
- **AC4 (Checks):** PASS — `pnpm --dir frontend run check` (406/406 + 4/4, 3x series Vitest stress 59/59 0 flakes), `test_benchmark_inventory.py` (6/6), web guards (104/104), 7 Playwright series suites (491/491).
- **Rebuild R1–R4 verified:** `refetchOnWindowFocus: false` and `refetchOnReconnect: false` on `availabilityQuery`, `probeQuery`, and `seriesAvailabilityQueryOptions`; unused `seriesProbeQueryOptions` removed; PR #985 renamed.
- **Security & visual:** `pr-security-review: 0 findings`; desktop (1920x1080), tablet (1024x768), mobile (375x667) — 0 console errors, 0 page errors, 0 5xx/401/403.
