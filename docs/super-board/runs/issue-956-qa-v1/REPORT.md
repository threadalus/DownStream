# Issue #956 QA Report (v1)

- **Issue:** #956 — ♻️ [refactor] frontend: add shared query schemas and SignInLock guard
- **PR:** #973 (`issue-956-shared-query-schemas-signinlock` @ `88ab23c1f`)
- **Verdict:** FAIL — bounced to Builder (`QA → Ready`, `loop:rebuild-1`)
- **Visual screenshots:** Intentionally omitted — #956 is a non-visual API schema, TanStack Query invalidation, and runtime cache refactor (`frontend/src/api/`, `frontend/src/query/`, `frontend/src/app/`).

## Acceptance Criteria Results

1. **AC1 — FAIL:** `parseServiceStatusPayload` (`frontend/src/api/schemas/shared.ts:51-62`, typed via `StatusOut` at `:15` and `ServiceStatusPayload` at `frontend/src/query/keys.ts:66-71`) rejects two real, valid `/api/status` backend payloads with `PayloadValidationError`:
   - **Witness 1 (initial unchecked health on `GET /api/status`):** `downstream/web/coordinator.py:395` initializes `self.health = {"downloader": {"ok": None}, "sonarr": {"ok": None}, "radarr": {"ok": None}}` and `downstream/web/web.py:6222` returns it verbatim before the first health check completes.
     - Observed: `parseServiceStatusPayload({ downloader: { ok: null }, sonarr: { ok: null }, radarr: { ok: null } })` threw `PayloadValidationError: status.downloader.ok must be a boolean`.
     - Expected: Accept `downloader.ok: boolean | null` (still rejecting missing/`undefined` or non-boolean non-null values like `'yes'` or `1`), matching `NotificationBell.tsx:586-587`, `SettingsModal.tsx:66`, and `SettingsScreen.tsx:607-619`.
   - **Witness 2 (active proxy refusal on `GET /api/status`, `/api/status?auth=1`, `/api/status?full=1`):** `downstream/downloader/core/engine/runtime.py:27,47,163,171` sets `self.proxy_refused = PROXY_HINT` (a string) and `downstream/web/web.py:5840,5911` emits `state["proxy_refused"] = eng.system.proxy_refused`.
     - Observed: `parseServiceStatusPayload({ downloader: { ok: true, proxy_refused: "DownStream's proxy setting was refused: check proxy_providers and proxy settings in downstream.yaml." } })` threw `PayloadValidationError: status.downloader.proxy_refused must be a finite number`.
     - Expected: Accept `downloader.proxy_refused` as `string | number | null` when present (matching `ServicesScreen.tsx:62` and the backend `PROXY_HINT` string), while still rejecting objects, arrays, booleans, and non-finite numbers.
   - **Target files:** `frontend/src/api/schemas/shared.ts`, `frontend/src/query/keys.ts`, `frontend/src/api/schemas.test.ts`
2. **AC2 — PASS:** `isSignInExclusiveQueryKey` and `invalidateQueriesSafely` (`frontend/src/query/client.ts:141-153`) skip `queryKeys.busy` and `queryKeys.services.status('auth' | 'full')` while `signInLock.isActive()` and invalidate non-exclusive keys (`services.status('default')`, `state`). Verified at unit level (`frontend/src/query/client.test.ts:158-171`) and mounted `FloatingProgress` Retry click (`frontend/src/App.test.ts:46-67`).
3. **AC3 — PASS:** `runtime.live.askBusy()` populates `queryKeys.busy` with out-of-order and session-generation guards (`frontend/src/api/live.ts:269-316`, `frontend/src/api/live.test.ts:835-853`, `frontend/src/App.test.ts:91-92`), and `runtime.configRestored()` cancels in-flight requests and invalidates `queryKeys.config` (`frontend/src/app/AppRuntimeContext.tsx:332-339`, `frontend/src/App.test.ts:93-97`).
4. **AC4 — PASS:** `createSyncController` updates `queryKeys.syncLog` via `onSyncLog` and invokes `onComplete` only on `syncing: true -> false` transitions after `emit()` (`frontend/src/api/sync.ts:102-132`, `frontend/src/api/sync.test.ts:190-209`). `AppRuntimeContext` wires `onComplete` through `invalidateQueriesSafely` with `refetchType: 'active'` for `state`, `missing`, `calendar`, `movies`, and `runs` roots while skipping inactive queries and `busy` (`frontend/src/app/AppRuntimeContext.tsx:50,250-253`, `frontend/src/App.test.ts:98-105`).
5. **AC5 — PASS:** `pnpm --dir frontend run check` exited 0 (`tsc --noEmit`, `eslint .`, 25 Vitest files / 402 tests passing, `vite build`).

## Real Backend Payload Verification

Ran live aiohttp `TestClient` against `downstream/web/web.py::build_app` with `beta_harness.rich` + `FakeSonarr` + `FakeDownloader` and parsed all 13 HTTP 200 responses through `frontend/src/api/schemas/shared.ts`:

| Endpoint | Parser | Result |
|---|---|---|
| `GET /api/status` (pre-health-check initial `coord.health`) | `parseServiceStatusPayload` | FAIL — `PayloadValidationError: status.downloader.ok must be a boolean` (`{"ok":null}`) |
| `GET /api/status?auth=1` | `parseServiceStatusPayload` | PASS |
| `GET /api/status?full=1` | `parseServiceStatusPayload` | PASS |
| `GET /api/status?auth=1` (`proxy_refused = PROXY_HINT`) | `parseServiceStatusPayload` | FAIL — `PayloadValidationError: status.downloader.proxy_refused must be a finite number` |
| `GET /api/status?full=1` (`proxy_refused = PROXY_HINT`) | `parseServiceStatusPayload` | FAIL — `PayloadValidationError: status.downloader.proxy_refused must be a finite number` |
| `GET /api/state` | `parseStatePayload` | PASS |
| `GET /api/movies` | `parseMoviesPayload` | PASS |
| `GET /api/inbox` | `parseInboxPayload` | PASS |
| `GET /api/runs` | `parseRunsListPayload` | PASS |
| `GET /api/runs?live=1` | `parseRunsLivePayload` | PASS |
| `GET /api/leftovers` | `parseLeftoversPayload` | PASS |
| `GET /api/cookies` | `parseServiceCookiesPayload` | PASS |
| `GET /api/service-checks` | `parseServiceChecksPayload` | PASS |

## Additional Verification Run

- `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run check`: exit 0 (`tsc --noEmit`, `eslint .`, 25 files / 402 tests, `vite build`).
- Python guard suite (`test_dom_xss_guard.py`, `test_css_hygiene.py`, `test_beta_locator_guard.py`, `test_ci_parity.py`, `test_pre_push_drift.py`, `test_beta_xdist_guard.py`, `test_local_catalogue_contract.py`, `test_lock_hygiene_guard.py`, `test_error_redaction_guard.py`, `test_module_map.py`, `test_push_endpoint_guard.py`): 171/171 passed.

## Security Pass (`pr-security-review`)

- **Result:** 0 findings.
- Reviewed all 15 modified files against `origin/main` (`f1a04fac4`). Changes are pure client-side TypeScript schema validators, TanStack Query invalidation guards, and unit/runtime tests. Own `__proto__` keys are preserved safely via `defineOwn` / object spread without prototype pollution; `SignInLock` hardens against stealing one-shot sign-in results; no DOM XSS sinks, secrets, auth bypasses, or server-side injection surfaces were introduced.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- Prefix invalidation (`{ queryKey: queryKeys.services.all }`) while `SignInLock` is active in `frontend/src/query/client.test.ts`.
- `applyLiveFrame` skipping `queryKeys.busy` invalidation while `SignInLock` is active in `frontend/src/App.test.ts`.
- Malformed optional field coverage in `frontend/src/api/schemas.test.ts`: `state.downloader_error`, `state.services`, `status.authentication_setups`, `status.downloader.error`, `cookies.folder`/`wants`/`error`, `service_checks.last_run`, and non-finite `NaN`/`Infinity` checks on `movies.ended`, `inbox.unread`, `leftovers.days`.
