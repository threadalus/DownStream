# QA Report — Issue #931 (v1)

- **PR:** #951 (`issue-931-deduplicate-downloads-buildtrackoptions`) · **Reviewed base head:** `8cbcdd6d2` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — pure helper deduplication refactor with no UI, layout, CSS, or copy changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings (pure helper deduplication replacing local `TRACK_ID_MAX_LEN`, `isSafeTrackId`, `hasUsableTrackId`, `buildTrackOptions`, and `TrackSelection` with the identical canonical exports from `frontend/src/ui/trackOptions.ts`; CLI argument-injection guards preserved verbatim; no DOM sinks, network, auth, or secrets changed; `test_dom_xss_guard.py` + `test_css_hygiene.py` + `test_module_map.py` + `test_benchmark_inventory.py` 29 passed; `test_beta_config_and_budget.py` + `test_beta_csp_and_xss.py` + `test_beta_downloads.py` 99 passed).

## Acceptance Criteria Ledger

| AC | Status | Proof |
|---|---|---|
| AC1: `frontend/src/features/downloads/TrackPickerSheet.tsx` imports and re-exports `buildTrackOptions` from `../../ui/trackOptions` with no duplicate `buildTrackOptions` or track-ID guard copies remaining | ✅ | `frontend/src/features/downloads/TrackPickerSheet.tsx:9,21,24` imports and re-exports `buildTrackOptions` and `type TrackSelection` from `../../ui/trackOptions`; `rg` confirms 0 local definitions of `TRACK_ID_MAX_LEN`, `isSafeTrackId`, `hasUsableTrackId`, or `buildTrackOptions`; strict reference identity verified at `frontend/src/ui/trackOptions.test.ts:294`; TV-only season/episode-range UI untouched. |
| AC2: `frontend/src/features/downloads/index.ts` and `frontend/src/features/series/seriesHelpers.test.ts` continue to pass against the single shared implementation | ✅ | `frontend/src/features/downloads/index.ts:6,17` re-exports `buildTrackOptions` and `type TrackSelection`; `frontend/src/ui/trackOptions.test.ts:295` asserts `downloadsIndexBuildTrackOptions === buildTrackOptions`; `frontend/src/features/series/seriesHelpers.test.ts:3,100-122` passes 53/53 tests against the shared function. |
| AC3: `pnpm --dir frontend test` passes across all frontend unit tests | ✅ | `pnpm --dir frontend test` passed 25/25 files, 389/389 tests (`trackOptions.test.ts` 22/22, `seriesHelpers.test.ts` 53/53); affected browser suites passed 99/99 (`test_beta_config_and_budget.py`, `test_beta_csp_and_xss.py`, `test_beta_downloads.py`); guard and inventory suites passed 29/29. |
| AC4: `pnpm --dir frontend run check` exits 0 with no new warnings or errors | ✅ | `pnpm --dir frontend run check` (`tsc --noEmit`, `eslint .` 0 warnings/errors, `vitest run` 389/389, `vite build`) and `python3 tools/ci/check_local.py --base origin/main` exited 0. |

## Test Gaps (Not Written)

- Medium: no mounted component test for `frontend/src/features/downloads/TrackPickerSheet.tsx` clicking `Start Download` (`[data-trk-submit]`) to verify `onConfirm(plans)` calls `buildTrackOptions` with `{ bulk, singleEpisode }`; `applyVideoTrackOptions` `normH` fallback when `height: 0` alongside non-zero `eq_height` is not explicitly pinned.
- Low: none.
