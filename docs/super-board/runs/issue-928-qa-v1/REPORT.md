# QA Report — Issue #928 (v1)
- **PR:** #947 (`issue-928-deduplicate-downloads-formatting-and-range`) · **Reviewed base head:** `30ff67914` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — pure helper deduplication refactor with no UI, layout, CSS, or copy changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings (pure helper deduplication replacing 16 local helpers with shared `trackOptions` imports and re-exports; single-episode fallback rendered as React text via `formatEpisodeSpans`; `isSafeTrackId`/`buildTrackOptions` untouched; no DOM sinks, network, auth, or secrets; `test_dom_xss_guard.py` + `test_css_hygiene.py` + `test_module_map.py` 23 passed; `test_beta_csp_and_xss.py` + `test_beta_downloads.py` 96 passed).

## Acceptance Criteria Ledger
| AC | Status | Proof |
|---|---|---|
| AC1: `TrackPickerSheet.tsx` imports all 13 helpers from `../../ui/trackOptions` with no duplicate copies remaining | ✅ | `frontend/src/features/downloads/TrackPickerSheet.tsx:6-20` imports `audioGroupKey`, `audioHaystack`, `cmpPos`, `defaultSelection`, `fmtBitrate`, `fmtBytes`, `formatEpisodeSpans`, `hasMedia`, `parseRangeExpr`, `rangeCls`, `seasonLabel`, `subtitleHaystack`, and `videoHaystack`; `rg` found 0 local duplicate helper definitions; single-episode `episodeCode` replaced with `formatEpisodeSpans([currentSeason.eps[0]])` at `TrackPickerSheet.tsx:695`; `buildTrackOptions` untouched (`TrackPickerSheet.tsx:161-373`). |
| AC2: `TrackPickerSheet.tsx` and `downloads/index.ts` continue to export `parseRangeExpr` and `formatEpisodeSpans` | ✅ | `TrackPickerSheet.tsx:22` re-exports both; `frontend/src/features/downloads/index.ts:7-8` re-exports both; strict function-identity assertions pass at `frontend/src/ui/trackOptions.test.ts:207-210`. |
| AC3: `pnpm --dir frontend test` passes with no regressions in Downloads or Series track picker tests | ✅ | `pnpm --dir frontend test` passed 25/25 files, 385/385 tests (`trackOptions.test.ts` 18/18, `seriesHelpers.test.ts` 53/53); affected browser suites passed (`test_beta_config_and_budget.py` 3/3; `test_beta_csp_and_xss.py` + `test_beta_downloads.py` 96/96); `test_benchmark_inventory.py` 6/6. |
| AC4: `pnpm --dir frontend run check` exits 0 with no new warnings or errors | ✅ | `tsc --noEmit`, `eslint .` (0 warnings/errors), `vitest run` (385/385), and `vite build` exited 0; `python3 tools/ci/check_local.py --base origin/main` exited 0. |

## Test Gaps (Not Written)
- Medium: no mounted component test for `frontend/src/features/downloads/TrackPickerSheet.tsx` exercising the `repCode` single-episode fallback (`TrackPickerSheet.tsx:695`), track search filtering (`videoHaystack`/`audioHaystack`/`subtitleHaystack`), `audioGroupKey` exclusive selection, or `hasMedia` submit gating.
- Low: `formatEpisodeSpans([ep])` single-episode formatting for Specials (`seasonNumber: 0` → `S00E01`) and 3-digit episode numbers (`S01E100`).
