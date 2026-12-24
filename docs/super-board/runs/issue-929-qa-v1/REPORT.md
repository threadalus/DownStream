# QA Report — Issue #929 (v1)
- **PR:** #944 (`issue-929-extract-video-audio-track-options`) · **Reviewed base head:** `caae5b6e3` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — pure helper extraction with no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings (pure client-side option builders; static flag keys; `isSafeTrackId` preserved verbatim; no DOM sinks, network, auth, or secrets; `test_dom_xss_guard.py` + `test_css_hygiene.py` + `test_module_map.py` 23 passed).
## Acceptance Criteria Ledger
| AC | Status | Proof |
|---|---|---|
| AC1: `trackOptions.ts` exports `hasUsableTrackId`, `isSafeTrackId`, and video/audio option builders with Series & Downloads structural types | ✅ | `frontend/src/ui/trackOptions.ts:249-390`; unit + structural type tests for `SeriesVideo`/`DlVideo`/`DlAudio` in `frontend/src/ui/trackOptions.test.ts:198-262` (3 red-green mutants verified). |
| AC2: `seriesHelpers.ts` delegates video/audio flag construction in `buildTrackOptions` to shared helpers with identical CLI flag output | ✅ | `frontend/src/features/series/seriesHelpers.ts:16-20,602-603`; line-by-line parity checked; `seriesHelpers.test.ts:83-209` passes across explicit IDs, placeholder/unsafe fallback, HYBRID, and bulk/multi-episode modes. |
| AC3: `pnpm --dir frontend test` passes including all `buildTrackOptions` cases in `seriesHelpers.test.ts` | ✅ | `pnpm --dir frontend test` 26/26 files, 393/393 tests passed (`seriesHelpers.test.ts` 53/53, `trackOptions.test.ts` 18/18). |
| AC4: `pnpm --dir frontend run check` exits 0 with no new warnings or errors | ✅ | `tsc --noEmit`, `eslint .` (0 warnings/errors), `vitest run` (393/393), and `vite build` exited 0; `python3 tools/ci/check_local.py --base origin/main` exited 0. |
## Test Gaps (Not Written)
- Medium: `applyVideoTrackOptions` unknown `videoId`, non-DV HYBRID companion cap, and `{ bulk: true, useIds: true }` mutual-exclusion guard (`trackOptions.ts:310-343`); `applyAudioTrackOptions` non-numeric/`0` channels and empty-language fallback (`trackOptions.ts:352-389`).
- Low: `applyVideoTrackOptions` missing `height`/`eq_height` (`qH === 0`) and `applyAudioTrackOptions` single-codec single-pool omission.
