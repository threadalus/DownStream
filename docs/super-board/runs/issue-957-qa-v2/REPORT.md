# QA Report — #957 (`useConfigUnit`) · v2

- **PR:** #975 · **Branch:** `issue-957-shared-use-config-unit` · **Base:** `main` · **Reviewed code SHA:** `4648259ab`
- **Visual/screenshots:** n/a — pure additive React hook and runtime hook; no UI screens modified yet.
- **AC1–AC5 & R1–R3:** verified via `pnpm --dir frontend run check` (26/26 files, 409/409 tests, tsc, eslint, vite build) and 156/156 web guard pytest (`tests/web/`).
- **Mutation checks:** 5/6 killed red-green on R1a (pre-save cancel), R1b (post-save cancel), R2a (save queue serialization), R2b (`pendingSaves` `isSaving` guard), R3a (`registerConfigRestoreHook`); R3b (`run()` epoch guard) survived only while `mutationFn` still rejects unless a post-reset GET is in flight.
- **Security pass (`pr-security-review`):** 0 findings across all 5 changed files against `origin/main`.
- **Test gaps (not written):** Medium — `run()` epoch guard with in-flight post-reset GET; Low — functional `edit(fn)` pre-load throw path.
