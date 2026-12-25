# Issue #961 QA Report (v2)

- **Issue:** #961 — ♻️ [refactor] frontend: wire SettingsScreen to typed config queries
- **PR:** #977 (`issue-961-settings-typed-queries` @ `392087bbe`)
- **Verdict:** PASS — moving `QA → Review`
- **Screenshots:** `desktop.png` (1920×1080), `tablet.png` (1024×768), `mobile.png` (375×667) captured against the live aiohttp server at `/#/settings/connections` with 0 console errors, 0 page errors, and 0 HTTP 4xx/5xx responses.

## QA v1 Rebuild Verification (all 4 defects fixed)

1. **Recheck polling error backoff (`SettingsScreen.tsx:528-532`) — VERIFIED:**
   - `rechecksQuery.refetchInterval` returns `15000` when `q.state.status === 'error' || q.state.error !== null`, preventing 1s retry loops against failing `/api/availability/rechecks` while stale `running` data remains in cache.
   - Covered by `SettingsScreen.test.tsx:157-180` (fake timers verify 1s poll on running → 500 error → 0 calls over next 5s → retry at 15s).
2. **Sensitive mutation cache hygiene (`SettingsDialogs.tsx:24-47,110,446,513,605,737`, `SettingsScreen.tsx:536-537`) — VERIFIED:**
   - `useSensitiveMutation` configures `gcTime: 0`, resets the observer, and removes settled entries from `MutationCache` in `finally` and on unmount for `testWorker`, `changePw`, `createKey`, `downloadBackup`, `restoreBackup`, `mutateSaveDraft`, and `mutateTestConn`.
   - Covered by `SettingsScreen.test.tsx:148,182-212` asserting passwords, created API keys, proxy re-auth passwords, and Sonarr API keys are absent from `MutationCache`.
3. **Mounted `part` prop switch sync (`SettingsScreen.tsx:501,739-746,1016,1505,2432,2451`) — VERIFIED:**
   - `prevPartRef` detects `part` transitions on an already-mounted `<SettingsScreen part={part} />`, resets `pendingLoadRef` / `rechecksSeededRef`, carries stored drafts, and derives `activeSession` from `sessionQuery.data`.
   - Covered by `SettingsScreen.test.tsx:214-230` (unkeyed `connections → account → availability` renders `Delete API Key`, `proxy_auth_header`, and `Movies`).
4. **Restore invalidation mutant kill (`SettingsScreen.test.tsx:137-155`) — VERIFIED:**
   - Test subscribes to `runtime.queryClient.getQueryCache()` and asserts an explicit `invalidate` action on `queryKeys.config`.
   - Live mutation check: removing `this.runtime.configRestored()` in `settingsStore.ts` fails `SettingsScreen.test.tsx` (`AssertionError: expected false to be true`); restoring passes 407/407 Vitest tests.

## Acceptance Criteria Ledger

| AC | Unit | Component | E2E | Verdict |
|---|---|---|---|---|
| AC1: `SettingsScreen` & `SettingsDialogs` read `ui/config`, `session`, `status`, `availability/rechecks` via typed `useQuery` and run saves/actions via typed `useMutation` | n/a (`tsc --noEmit` validates shared schemas in `types.ts`) | `SettingsScreen.test.tsx:52-70,72-101,157-230` | `test_beta_services_settings.py`, `test_beta_workers.py`, `test_beta_recheck.py`, `test_beta_config_and_budget.py` (241/241) | PASS |
| AC2: `SettingsStore` preserves multi-tab unsaved drafts, `SettingsLeaveSheet` blocking, `saveBase` conflict merging, `extra.password` re-auth, `radarr_url` sidebar sync | `saveBase.test.ts` (100/100) | `SettingsScreen.test.tsx:72-155` | `test_beta_services_settings.py`, `test_beta_workers.py`, `test_beta_recheck.py`, `test_beta_config_and_budget.py` (241/241) | PASS |
| AC3: `saveBase.test.ts` + screen-level load/save/restore tests + `pnpm --dir frontend run check` + `tests/web/test_benchmark_inventory.py` pass | `saveBase.test.ts` (100/100), full Vitest (407/407) | `SettingsScreen.test.tsx` (6/6, restore mutant killed) | `tests/web/test_benchmark_inventory.py` + `test_dom_xss_guard.py` (11/11), 6 additional web guard suites (88/88) | PASS |

## Verification Commands Run

- `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run check`: exit 0 (`tsc --noEmit`, `eslint .`, 26 Vitest files / 407 tests passing, `vite build`).
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/web/test_benchmark_inventory.py tests/web/test_dom_xss_guard.py -q`: 11/11 passed.
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/web/test_local_catalogue_contract.py tests/web/test_beta_locator_guard.py tests/web/test_css_hygiene.py tests/web/test_error_redaction_guard.py tests/web/test_lock_hygiene_guard.py tests/web/test_push_endpoint_guard.py -q`: 88/88 passed.
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n 4 --dist loadfile tests/web/beta/test_beta_recheck.py tests/web/beta/test_beta_workers.py tests/web/beta/test_beta_config_and_budget.py tests/web/beta/test_beta_services_settings.py -q`: 240/241 passed in parallel run (1 test hit `dist/` during concurrent `vite build`), isolated rerun of `test_a_save_keeps_what_another_tab_saved_meanwhile` passed (1/1 in 2.53s) → 241/241 passed.
- Live Playwright viewport screenshot check (`1920×1080`, `1024×768`, `375×667` on `/#/settings/connections`): 0 console errors, 0 page errors, 0 HTTP 4xx/5xx responses.

## Security Pass (`pr-security-review`)

- **Result:** 0 high-confidence (≥8) exploitable vulnerabilities.
- Reviewed complete diff against `origin/main` across `SettingsScreen.tsx`, `SettingsDialogs.tsx`, `settingsStore.ts`, `types.ts`, and `SettingsScreen.test.tsx`. No DOM XSS sinks, injection vectors, hardcoded secrets, or server-side auth bypasses were introduced. `useSensitiveMutation` clears secret-bearing mutation inputs and responses (`gcTime: 0`, `MutationCache.remove`) on settle and unmount, and `resetSession()` clears `QueryClient` on sign-out.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- Medium: Vitest component tests for `SettingsLeaveSheet` blocking and remaining `SettingsDialogs` POST actions (`WorkerSheet`, `InstantUpdatesSheet`, `ChangePasswordSheet`, `DownloadBackupSheet`) and rejected `useSensitiveMutation` error-path purge (covered in Playwright e2e `test_beta_services_settings.py` and `test_beta_workers.py`).
- Low: Direct unit test for `toSettingsHealth` with malformed/non-object subfields (`types.ts:107-120`).
