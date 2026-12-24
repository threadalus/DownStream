# QA Report — Issue #927 (v1)
- **PR:** #940 (`issue-927-move-episode-range-helpers`) · **Reviewed base head:** `4ecfc4572` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — pure helper move with re-exports and no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings (pure range-parsing and span-formatting helpers with static anchored regexes; no DOM sinks, network, auth, or secrets; `test_dom_xss_guard.py` + `test_css_hygiene.py` + `test_module_map.py` 23 passed).
## Acceptance Criteria Ledger
| AC | Status | Proof |
|---|---|---|
| AC1: `trackOptions.ts` exports `cmpPos`, `parseRangeExpr`, `formatEpisodeSpans` with nullable inputs and structural episode items | ✅ | `frontend/src/ui/trackOptions.ts:138-247`; unit + structural type tests for `SeriesEpisode` and `SelectableEpisode` in `frontend/src/ui/trackOptions.test.ts:133-196`. |
| AC2: `seriesHelpers.ts` re-exports all three from `../../ui/trackOptions` with no local duplicate | ✅ | `frontend/src/features/series/seriesHelpers.ts:575`; `rg` found 0 local duplicates; reference identity asserted at `frontend/src/ui/trackOptions.test.ts:192-194`; `tests/web/beta/test_beta_bulk_episodes.py` 23 passed. |
| AC3: `pnpm --dir frontend test` passes including `seriesHelpers.test.ts` and `trackOptions.test.ts` | ✅ | `pnpm --dir frontend test` 26/26 files, 390/390 tests passed (`seriesHelpers.test.ts` 53/53, `trackOptions.test.ts` 15/15). |
| AC4: `pnpm --dir frontend run check` exits 0 with no new warnings or errors | ✅ | `tsc --noEmit`, `eslint .` (0 warnings/errors), `vitest run` (390/390), and `vite build` exited 0; `python3 tools/ci/check_local.py --base origin/main` exited 0. |
## Test Gaps (Not Written)
- Medium: `formatEpisodeSpans` exact 4-span vs 5-span truncation boundary (`trackOptions.ts:244`) and input non-mutation; `parseRangeExpr` lowercase tokens (`s1e2`) and omitted `E`/`S` shorthand (`S1E1-3`, `S1-2`).
- Low: `pad2` two-digit and zero-season formatting (`S00E12`) and `cmpPos(0, 5, 1, 1)`.
