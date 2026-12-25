# QA Report — #957 (`useConfigUnit`)

- **PR:** #975 · **Branch:** `issue-957-shared-use-config-unit` · **Base:** `main`
- **Visual/screenshots:** n/a — pure additive React hook and Vitest suite; no screens wired yet.
- **AC1–AC5:** all 5 verified via `pnpm --dir frontend run check` (26/26 files, 407/407 tests, tsc, eslint, vite build) and 89/89 web guard pytest.
- **Test-gap check:** added mutant-killing Vitest coverage for `staleTime: 0` + `refetchOnMount: 'always'` + `retry: false` over caching `QueryClient` defaults, `enabled: false`, pre-load `save()` guard, overlapping-save `saveId` ordering, in-flight `markDirty()`, JSON 409, and non-`HttpError` conflict checks (3/3 red-green mutant checks confirmed).
- **Security pass (`pr-security-review`):** 0 findings.
- **Test gaps (not written):** Low — explicit `input.config` override and functional `edit(fn)` pre-load throw path.
