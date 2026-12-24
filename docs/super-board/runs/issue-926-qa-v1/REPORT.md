# QA Report — Issue #926 (v1)
- **PR:** #932 (`issue-926-extract-shared-track-formatting-helpers`) · **Reviewed base head:** `a4194c4b3` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — pure helper extraction with no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings (pure formatting/filter/selection helpers; no DOM sinks, network, auth, or secrets; `test_dom_xss_guard.py` + `test_css_hygiene.py` + `test_module_map.py` 23 passed).
## Acceptance Criteria Ledger
| AC | Status | Proof |
|---|---|---|
| AC1: `trackOptions.ts` exports all 10 helpers compatible with Series + Downloads types | ✅ | `frontend/src/ui/trackOptions.ts:61-136`; compile+runtime Series & Downloads type test `frontend/src/ui/trackOptions.test.ts:112-125` (red-green mutation verified). |
| AC2: `series/TrackPickerSheet.tsx` imports from `../../ui/trackOptions`, no local copies | ✅ | `frontend/src/features/series/TrackPickerSheet.tsx:6-17`; `rg` found 0 local duplicates; `tests/web/beta/test_beta_bulk_episodes.py -k choose_tracks` 10 passed. |
| AC3: `trackOptions.test.ts` covers formatting, haystacks, defaults, grouping, media | ✅ | `frontend/src/ui/trackOptions.test.ts:6-126` (11/11 tests green including exact `1e6`/`1e9` boundaries and typed Series/Downloads fixtures). |
| AC4: `pnpm --dir frontend run check` exits 0 with no new warnings or errors | ✅ | `tsc --noEmit`, `eslint .`, `vitest run` (26 files, 386 tests), and `vite build` exited 0; `check_local.py --base origin/main` exited 0. |
## Test Gaps (Not Written)
- Medium: `fmtBytes(999_999)` / `fmtBitrate(999)` lower-bound values, `audioHaystack({ channels: 0 })`, and `defaultSelection` set mutation isolation.
- Low: `hasMedia({ sel: { video: '', audio: new Set(), subtitles: new Set() } })` empty-string video id.
