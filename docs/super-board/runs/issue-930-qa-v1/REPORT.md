# QA Report — Issue #930 (v1)

- **PR:** #949 (`issue-930-move-build-track-options`) · **Reviewed base head:** `88420adc9` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — pure helper refactor with no UI or DOM changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings (pure client-side option builder; static flag keys; `pickedSubs.every(hasUsableTrackId)` preserved verbatim; no DOM sinks, network, auth, or secrets; `test_dom_xss_guard.py` + `test_css_hygiene.py` + `test_module_map.py` 23 passed).

## Acceptance Criteria Ledger

| AC | Status | Proof |
|---|---|---|
| AC1: `frontend/src/ui/trackOptions.ts` exports canonical `buildTrackOptions` (handling video, audio, subtitles, and chapters) and `TrackSelection`, accepting nullable `SeasonTrackData` | ✅ | `frontend/src/ui/trackOptions.ts:46-51,277-290,407-458`; unit + structural type tests for null/undefined, Series `SeasonTrackData`, Downloads `SeasonTrackData` (including all-null fields), mixed valid + placeholder/unsafe subtitle ID fallback, and missing-language `--sdh-mode` fallback in `frontend/src/ui/trackOptions.test.ts:282-381` (2 red-green mutants killed). |
| AC2: `frontend/src/features/series/seriesHelpers.ts` re-exports `buildTrackOptions` and `TrackSelection` from `../../ui/trackOptions` with no duplicate implementation | ✅ | `frontend/src/features/series/seriesHelpers.ts:574-580` re-exports both with zero local body; `frontend/src/ui/trackOptions.test.ts:285-290` asserts strict reference identity (`seriesBuildTrackOptions === buildTrackOptions`) and type compatibility; `series/TrackPickerSheet.tsx` compiles under `tsc --noEmit`. |
| AC3: `pnpm --dir frontend test` passes, including `seriesHelpers.test.ts` and `trackOptions.test.ts` | ✅ | `pnpm --dir frontend test` — 25/25 files, 389/389 tests passed (`trackOptions.test.ts` 22/22, `seriesHelpers.test.ts` 53/53). |
| AC4: `pnpm --dir frontend run check` exits 0 with no new warnings or errors | ✅ | `pnpm --dir frontend run check` (`tsc --noEmit`, `eslint .` 0 warnings/errors, `vitest run` 389/389, `vite build`) and `python3 tools/ci/check_local.py --base origin/main` exited 0. |

## Test Gaps

- **High (written, red-green verified):**
  - Mixed valid + placeholder/unsafe subtitle IDs (`trackOptions.test.ts:356-362`): killed `.every(hasUsableTrackId)` → `.some(hasUsableTrackId)` mutant guarding `--subtitle-ids`.
  - Missing-language non-forced subtitles (`trackOptions.test.ts:368-380`): killed dropping `!nfSet.size ||` on `nfPool` (`trackOptions.ts:442`), directly confirming `--sdh-mode` is preserved.
- **Medium (not written):**
  - Unknown subtitle IDs in `sel.subtitles` absent from `data.subtitles` → `--no-subs: true` (`trackOptions.ts:421-423`).
  - Multi-language forced + non-forced set equality in reversed order (`['fr', 'en']` vs `['en', 'fr']`) and forced subtitle with missing language paired with non-forced subtitle (`trackOptions.ts:436-439`).
  - Non-forced pool containing only SDH/CC tracks (no plain track) omitting `--sdh-mode` (`trackOptions.ts:443`).
- **Low (not written):** none.
