# QA Report — #957 (`useConfigUnit`) · v3

- **PR:** #975 · **Branch:** `issue-957-shared-use-config-unit` · **Base:** `main` · **Reviewed code SHA:** `45bb480f5`
- **Visual/screenshots:** n/a — pure additive React hook and runtime hook; no UI screens modified yet.
- **AC1–AC5 & R4–R6:** verified via `pnpm --dir frontend run check` (26/26 files, 410/410 tests, tsc, eslint, vite build) and 171/171 web guard pytest (`tests/web/`).
- **QA thread fixes:** R5 (`useConfigUnit.test.tsx:111-114`) now edits the loaded draft before `resetDraft()` and asserts both `isDirty === false` and server-derived `draft`; R6 (`useConfigUnit.test.tsx:140-141`) exercises `edit((cur) => cur)` before load in the `enabled: false` test and asserts synchronous throw + `isDirty === false`.
- **Mutation checks:** 4/4 killed red-green on M1 (delete `setDraftBox(null)` in `resetDraft`), M2 (set `isDirty` before pre-load throw in `edit`), M3 (delete `draftBoxRef.current = null` in `onSuccess`), and M4 (delete `draftBoxRef.current = null` in `clearLocalState`).
- **Security pass (`pr-security-review`):** 0 findings across all production files vs `origin/main` (`AppRuntimeContext.tsx`, `query/index.ts`, `query/useConfigUnit.ts`).
- **Test gaps (not written):** Medium — `run()` epoch guard with an in-flight post-reset GET; Low — `edit(undefined)` when `TDraft` permits `undefined`.
