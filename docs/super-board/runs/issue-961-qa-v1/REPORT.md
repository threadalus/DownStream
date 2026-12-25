# Issue #961 QA Report (v1)

- **Issue:** #961 — ♻️ [refactor] frontend: wire SettingsScreen to typed config queries
- **PR:** #977 (`issue-961-settings-typed-queries` @ `f0c64988c`)
- **Verdict:** FAIL — bounced to Builder (`QA → Ready`, `loop:rebuild-1`)
- **Visual screenshots:** Intentionally omitted — all four v1 failures are non-visual behavioral, cache-hygiene, and test-integrity defects (polling backoff on error, `MutationCache` secret retention, mounted prop-switch state sync, and a surviving-mutant test). Existing Settings UI rendered and passed 241/241 Playwright browser tests across desktop and mobile viewports.

## Acceptance Criteria Results

1. **AC1 — FAIL:** `SettingsScreen` and `SettingsDialogs` read `ui/config`, `session`, `status`, and `availability/rechecks` via typed `useQuery` and run saves/actions via typed `useMutation`, but three concrete regressions were introduced in the new query/mutation wiring:
   - **Defect 1 — Recheck polling hammers failing endpoint (`frontend/src/features/settings/SettingsScreen.tsx:527`):**
     - `refetchInterval` checks only `q.state.data` (`Object.values(q.state.data).some((s) => Boolean(s.running)) ? 1000 : 15000`). Because TanStack Query retains stale `q.state.data` when a refetch fails (`q.state.error !== null`), a stale `running` entry keeps polling `/api/availability/rechecks` every `1000` ms indefinitely while the endpoint returns 500. Previously (`origin/main` `scheduleRecheckPoll`), a failed poll called `queueNext({})` and backed off to `15000` ms.
     - **Witness (Vitest probe):** Seeded `/api/availability/rechecks?services=1` with `movies.running = { mode: 'full', checked: 0, skipped: 0, failed: 0, total: 1 }`, returned HTTP 500 on subsequent polls, advanced fake timers by `5500` ms → observed `6` total requests (`1` initial + `5` retries at 1s intervals) instead of `<= 2` (backing off to 15s on error).
     - **Expected:** Return `15000` when `q.state.error` / `q.state.status === 'error'` (or otherwise back off when the query is in an error state).
     - **Target files:** `frontend/src/features/settings/SettingsScreen.tsx`, `frontend/src/features/settings/SettingsScreen.test.tsx`
   - **Defect 2 — Secret-bearing mutations persist credentials and backup YAML in `MutationCache` (`frontend/src/features/settings/SettingsDialogs.tsx:83,419,486,578,710`, `frontend/src/features/settings/SettingsScreen.tsx:530,531`):**
     - `testWorker` (`api_key`), `changePw` (`current`, `new`), `createKey` (`password` + returned `{ key }`), `downloadBackup` (`password` + returned full YAML backup `text`), `restoreBackup` (`password`, `passphrase`, backup `text`), `mutateSaveDraft` (`extra.password` + API keys in `draft.fields`), and `mutateTestConn` (`sonarr_api_key`, `radarr_api_key`, `downloader_api_key`) use default TanStack Query `useMutation` options (`gcTime: 5m`), leaving plaintext secrets in `runtime.queryClient.getMutationCache()` after dialogs unmount and React state clears them. Previously (`origin/main`), direct `runtime.http.request(...)` calls never cached these variables or results.
     - **Witness (Vitest probe):** Submitted `NewApiKeySheet` with an example password, received an example API key, closed/unmounted `NewApiKeySheet` (`open={false}`), and inspected `runtime.queryClient.getMutationCache().getAll()` → observed the mutation entry still retaining both `state.variables.password` and `state.data.key` in the shared cache after unmount.
     - **Expected:** Configure secret-bearing mutations with `gcTime: 0` and immediately clear/remove their `MutationCache` records when settled or unmounted so passwords, API keys, and backup contents do not persist in the shared mutation cache.
     - **Target files:** `frontend/src/features/settings/SettingsDialogs.tsx`, `frontend/src/features/settings/SettingsScreen.tsx`, `frontend/src/features/settings/SettingsScreen.test.tsx`
   - **Defect 3 — Mounted `part` prop switch leaves newly-enabled query data unsynced (`frontend/src/features/settings/SettingsScreen.tsx:735`):**
     - `pendingLoadRef` is initialized once on mount (`useRef({ warm: initialBoot.warm })`) and cleared to `null` after the first load. When an already-mounted `<SettingsScreen part={part} />` changes `part` (e.g. `connections` → `account`) without unmounting, `sessionQuery` fetches into `queryClient` (`queryKeys.session`), but the effect at line 735 exits early on `if (!pending || reqFetching) return;` and never updates `sessionData` / `formFields`. Previously (`origin/main`), the load effect re-ran whenever `part` changed.
     - **Witness (Vitest probe):** Mounted `<SettingsScreen part="connections" />` without `key`, waited for load, re-rendered the same instance with `part="account"` → `queryClient.getQueryData(queryKeys.session)` contained `{"configured":true,"logged_in":true,"api_key":{"set":true}}`, while `Delete API Key` button never rendered (`HAS_DELETE_BTN=false`) because `sessionData` stayed `null`.
     - **Expected:** Reset/trigger load presentation when `part` changes (or sync enabled query results independently of the one-time `pendingLoadRef`).
     - **Target files:** `frontend/src/features/settings/SettingsScreen.tsx`, `frontend/src/features/settings/SettingsScreen.test.tsx`
2. **AC2 — PASS:** `SettingsStore` preserves multi-tab unsaved drafts, `SettingsLeaveSheet` blocking, `saveBase` conflict merging, `extra.password` re-auth, and `radarr_url` sidebar sync.
   - Proofs: `frontend/src/features/settings/saveBase.test.ts` (100/100 passed), `frontend/src/features/settings/SettingsScreen.test.tsx:61-105`, and Playwright suite `tests/web/beta/test_beta_services_settings.py` + `test_beta_workers.py` + `test_beta_recheck.py` + `test_beta_config_and_budget.py` (241/241 passed).
3. **AC3 — FAIL:** `saveBase.test.ts` (100/100), `pnpm --dir frontend run check` (404/404), and `tests/web/test_benchmark_inventory.py` pass, **but** the backup-restore invalidation test in `frontend/src/features/settings/SettingsScreen.test.tsx:92-120` has a surviving mutant (`SOURCERY.md` L17):
   - **Defect 4 — Restore invalidation regression goes undetected (`frontend/src/features/settings/SettingsScreen.test.tsx:92-120`):**
     - `RestoreBackupSheet.onRestored` runs both `store.settingsRestored()` (which calls `runtime.configRestored()` → `invalidateQueries({ queryKey: queryKeys.config, exact: true })`) and `await store.dropAllDrafts()` (which calls `loadData(false, null)` → `refetchConfig(...)`). Because the test only reads `queryKeys.config` after `dropAllDrafts()` has refetched `/api/ui/config`, deleting `store.settingsRestored()` or `queryKeys.config` invalidation still passes the test.
     - **Witness (Vitest probe):** Spied on `runtime.configRestored` and mocked it to a no-op (`() => undefined`), ran the Maintenance restore flow → `queryClient.getQueryData(queryKeys.config)?.config.settings.history_days` was still `99` (`PROBE4_CACHED_DAYS_WITHOUT_CONFIG_RESTORED=99`).
     - **Expected:** Assert `queryKeys.config` invalidation independently of `SettingsScreen`'s post-restore `loadData` refetch (e.g., verify `invalidateQueries` / `configRestored()` is triggered for `queryKeys.config` or verify invalidation with a separate observer / spy that fails when invalidation is removed).
     - **Target files:** `frontend/src/features/settings/SettingsScreen.test.tsx`

## Non-Regression Verification Note

- Verified Sourcery comment on `SettingsScreen.tsx:722` (`loadData` sets `loadError` on refresh failure) against `origin/main`: on `origin/main`, `handleSaveWorkers` (`:1213`), `myReader.take` (`:945`), `myReader.drop` (`:1005`), and `onRetry` (`:1694`) all passed `warm = null` to `loadData`, setting `loadError`; only initial mount passed non-null `warm`, which PR #977 preserved via `pendingLoadRef` (`:739`). Not a regression introduced by PR #977.

## Verification Commands Run

- `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run check`: exit 0 (`tsc --noEmit`, `eslint .`, 26 Vitest files / 404 tests passing, `vite build`).
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml tests/web/test_benchmark_inventory.py tests/web/test_dom_xss_guard.py -q`: 11/11 passed.
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n 4 --dist loadfile tests/web/beta/test_beta_recheck.py tests/web/beta/test_beta_workers.py tests/web/beta/test_beta_config_and_budget.py tests/web/beta/test_beta_services_settings.py -q`: 241/241 passed.
- Live Vitest defect probes (temporary probe deleted after run): confirmed all 4 defects above (`PROBE1_RECHECK_CALLS=6`, `PROBE2_MUTATION_CACHE` retained password & API key after dialog unmount, `PROBE3` `HAS_DELETE_BTN=false` after mounted part switch, `PROBE4_CACHED_DAYS_WITHOUT_CONFIG_RESTORED=99`).

## Security Pass (`pr-security-review`)

- **Result:** 0 high-confidence (>=8) exploitable vulnerabilities.
- Reviewed complete PR diff against `origin/main` across all 5 modified files (`SettingsScreen.tsx`, `SettingsDialogs.tsx`, `settingsStore.ts`, `types.ts`, `SettingsScreen.test.tsx`). Changes are client-side React/TanStack Query wiring and TypeScript schema types. No DOM XSS sinks, injection vectors, or server-side auth bypasses were introduced, and `resetSession()` calls `queryClient.clear()` on sign-out. Retention of plaintext passwords, created API keys, worker credentials, and backup YAML in TanStack Query's in-memory `MutationCache` after dialogs close is tracked as Defect 2 under AC1 above so secrets are cleared immediately on settle/unmount.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- Medium: Component-level `SettingsScreen.test.tsx` coverage for non-save mutations (`handleTestConnection`, `handleDeleteApiKey`, `handleSignOutOthers`, `handleOpenWhatsNew`, `handleForceRecheck`) and `SettingsDialogs` POST actions (`WorkerSheet`, `InstantUpdatesSheet`, `ChangePasswordSheet`, `NewApiKeySheet`, `DownloadBackupSheet`) — currently covered in Playwright e2e (`test_beta_services_settings.py`, `test_beta_workers.py`, `test_beta_recheck.py`) rather than Vitest.
- Medium: Component-level `SettingsLeaveSheet` blocking test in `SettingsScreen.test.tsx` (covered in Playwright `test_beta_services_settings.py:624,3538,3697`).
- Low: `toSettingsHealth` malformed/non-object subfields unit test in `types.ts`.
