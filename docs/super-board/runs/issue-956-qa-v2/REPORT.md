# Issue #956 QA Report (v2)

- **Issue:** #956 — ♻️ [refactor] frontend: add shared query schemas and SignInLock guard
- **PR:** #973 (`issue-956-shared-query-schemas-signinlock` @ `b933f419a`)
- **Verdict:** PASS — advancing to Review (`QA → Review`)
- **Visual screenshots:** Intentionally omitted — #956 is a non-visual API schema, TanStack Query invalidation, and runtime cache refactor (`frontend/src/api/`, `frontend/src/query/`, `frontend/src/app/`).

## Acceptance Criteria Results

1. **AC1 — PASS:** Shared `queryKeys` parsers (`frontend/src/api/schemas/shared.ts`) validate valid payloads and throw `PayloadValidationError` on malformed responses.
   - Builder rebuild `b933f419a` fixed both QA v1 failures in `parseServiceStatusPayload` (`shared.ts:55-58`) and `ServiceStatusPayload` (`keys.ts:67`): `downloader.ok` now accepts `boolean | null` (rejecting missing/string/number), and `downloader.proxy_refused` accepts `string | number | null` (rejecting objects/arrays/booleans/non-finite numbers). Also allows nullable `inbox.read_at`.
   - Unit proofs: `frontend/src/api/schemas.test.ts:341-370` (valid + malformed cases for all 9 parsers, plus `__proto__` own-key safety), `frontend/src/query/client.test.ts:140-170` (exact route-to-parser association for all 16 shared paths and `PayloadValidationError` rejection across all 9 query option factories).
   - Real backend proof: 20/20 live aiohttp `TestClient` payloads parsed cleanly through `matchSharedQueryPath(path)!.validate(payload)`.
2. **AC2 — PASS:** `isSignInExclusiveQueryKey` and `invalidateQueriesSafely` (`frontend/src/query/client.ts:141-153`) skip `queryKeys.busy` and `queryKeys.services.status('auth' | 'full')` while `signInLock.isActive()` and invalidate non-exclusive keys (`services.status('default')`, `state`), including under prefix `{ queryKey: queryKeys.services.all }`.
   - Proofs: `frontend/src/query/client.test.ts:165-181`, mounted `FloatingProgress` Retry click in `frontend/src/App.test.ts:46-67`.
3. **AC3 — PASS:** `runtime.live.askBusy()` populates `queryKeys.busy` with out-of-order and previous-session guards (`frontend/src/api/live.ts:269-316`, `frontend/src/api/live.test.ts:835-853`, `frontend/src/App.test.ts:88-92`), and `runtime.configRestored()` cancels in-flight `/api/ui/config` requests and invalidates `queryKeys.config` (`frontend/src/app/AppRuntimeContext.tsx:336-343`, `frontend/src/App.test.ts:91-97`).
4. **AC4 — PASS:** `createSyncController` updates `queryKeys.syncLog` via `onSyncLog` and invokes `onComplete` only on `syncing: true -> false` transitions (`frontend/src/api/sync.ts:102-132`, `frontend/src/api/sync.test.ts:190-209`, including verifying failed 502 `POST /api/sync` followed by `{ running: false }` does not fire `onComplete`). `AppRuntimeContext` wires `onComplete` through `invalidateQueriesSafely` with `refetchType: 'active'` and `isSyncRefreshKey` covering `state`, `missing`, `calendar`, `home` (`missing`/`calendar`), `search` (`missing`/`/api/calendar*`), `movies`, and `runs`, while skipping inactive queries, `home.cdm`, and `busy` (`frontend/src/app/AppRuntimeContext.tsx:50-55,254-257`, `frontend/src/App.test.ts:98-105`).
5. **AC5 — PASS:** `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run check` exited 0 (`tsc --noEmit`, `eslint .`, 25 Vitest files / 401 tests passing, `vite build`).

## Real Backend Payload Verification

Ran live aiohttp `TestClient` against `downstream/web/web.py::app` with `beta_harness.rich` + `seed_downloads` + `seed_history` + `FakeSonarr` + `FakeDownloader` and parsed all 20 HTTP 200 responses through `frontend/src/query/keys.ts::matchSharedQueryPath(path)!.validate(payload)`:

| Endpoint | Parser | Result |
|---|---|---|
| `GET /api/status` (initial unchecked `coord.health`, `ok: null`) | `parseServiceStatusPayload` | PASS |
| `GET /api/status?auth=1` | `parseServiceStatusPayload` | PASS |
| `GET /api/status?full=1` | `parseServiceStatusPayload` | PASS |
| `GET /api/status?auth=1` (`proxy_refused = PROXY_HINT`) | `parseServiceStatusPayload` | PASS |
| `GET /api/status?full=1` (`proxy_refused = PROXY_HINT`) | `parseServiceStatusPayload` | PASS |
| `GET /api/session` | `parseSessionPayload` | PASS |
| `GET /api/state` | `parseStatePayload` | PASS |
| `GET /api/counts` | `parseCountsPayload` | PASS |
| `GET /api/busy` | `parseBusyPayload` | PASS |
| `GET /api/movies` (Radarr configured) | `parseMoviesPayload` | PASS |
| `GET /api/movies` (Radarr disabled) | `parseMoviesPayload` | PASS |
| `GET /api/inbox` (populated) | `parseInboxPayload` | PASS |
| `GET /api/inbox` (fresh empty) | `parseInboxPayload` | PASS |
| `GET /api/runs` | `parseRunsListPayload` | PASS |
| `GET /api/runs?live=1` | `parseRunsLivePayload` | PASS |
| `GET /api/leftovers` | `parseLeftoversPayload` | PASS |
| `GET /api/ui/config` | `parseUiConfigPayload` | PASS |
| `GET /api/log` | `parseSyncLogPayload` | PASS |
| `GET /api/cookies` | `parseServiceCookiesPayload` | PASS |
| `GET /api/service-checks` | `parseServiceChecksPayload` | PASS |

## Additional Verification Run

- `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run check`: exit 0 (`tsc --noEmit`, `eslint .`, 25 files / 401 tests passed, `vite build`).
- Python guard suite (`test_dom_xss_guard.py`, `test_css_hygiene.py`, `test_beta_locator_guard.py`, `test_ci_parity.py`, `test_pre_push_drift.py`, `test_beta_xdist_guard.py`, `test_local_catalogue_contract.py`, `test_lock_hygiene_guard.py`, `test_error_redaction_guard.py`, `test_module_map.py`, `test_push_endpoint_guard.py`): 171/171 passed.

## Security Pass (`pr-security-review`)

- **Result:** 0 findings.
- Reviewed complete PR diff against `origin/main` across all 16 modified files. Changes are client-side TypeScript schema parsers, TanStack Query invalidation guards, runtime cache wiring, and unit/runtime tests. Dynamic map keys use `defineOwn` (safe against prototype pollution, verified with `__proto__` test), `SignInLock` hardens against stealing one-shot sign-in results, error messages leak no payload values, and no DOM XSS sinks, secrets, or server-side attack surfaces were added.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- `applyLiveFrame` skipping `queryKeys.busy` invalidation while `SignInLock` is active (`frontend/src/App.test.ts`; helper itself is unit-tested in `client.test.ts`).
- Malformed optional field coverage in `frontend/src/api/schemas.test.ts`: `state.downloader_error`, `state.services`, `status.authentication_setups`, `status.downloader.error`, `cookies.folder`/`wants`/`error`, `service_checks.last_run`, and non-finite `NaN`/`Infinity` checks on `movies.ended`, `inbox.unread`, `leftovers.days`.
- Type narrowing alignment in `frontend/src/query/keys.ts`: `InboxPayload.read_at` (`string | null`) and `ServiceStatusPayload.downloader.error` (`string | null`) to match `shared.ts` nullable string checks (current backend always emits string `read_at` and string `error`).
