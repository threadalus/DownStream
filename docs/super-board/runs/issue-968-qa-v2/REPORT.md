# QA Report — Issue #968 (PR #1011) — v2 (PASS)

Reviewed Builder rebuild head `ea37b3bd6456fc0c8c18ccb9e73684ac12df00f6` (`issue-968-migrate-languages-devices-queries`).

## Acceptance Criteria

- **AC1 (Typed `useQuery` hooks; shared `queryKeys.inbox` and `queryKeys.config`):** PASS
  - `LanguagesScreen.test.tsx:78-84` verifies active observers on `languagesQueryKeys.list`, `queryKeys.inbox`, and `queryKeys.config`; `LanguagesScreen.tsx:239-241` uses `inboxQueryOptions` and `uiConfigQueryOptions`.
  - `DevicesScreen.test.tsx:83-86` verifies active observers on `devicesQueryKeys.cdm` and `devicesQueryKeys.routes`, plus fallback to `cdm.routes` when `/api/cdm/routes` returns 503.
- **AC2 (Language check/stop/wait/download/audio-upgrade and all `/api/cdm/*` actions via typed `useMutation`):** PASS
  - `LanguagesScreen.test.tsx:86-112` covers `/api/audio-upgrade/1004`, `/api/profiles/preview`, `/api/ui/download`, `/api/languages/check`, `/api/languages/wait` (optimistic `waiting` + stale-poll survival), and unconditional `/api/languages/stop`.
  - `DevicesScreen.test.tsx:88-157` covers all eight `/api/cdm/*` mutations (`route`, `choose`, `reprovision`, `remote-delete`, `delete`, `remote-save`, `add`, `test`) and sequential `Test All`.
- **AC3 (CDM mutations invalidate `['home', 'cdm']` so Home reflects changes immediately):** PASS
  - `DevicesScreen.test.tsx:74-111,156,159-182` verifies `runtime.invalidateQueries` marks `['home', 'cdm']` invalidated on every CDM mutation and refetches a 30 s `staleTime` Home consumer immediately.
  - Live Chromium SPA check (`Home` -> click `CDMs` -> add `.wvd` -> `Escape` to `Home`) updated `CDMs` immediately from `2` to `3`.
- **AC4 (Screen tests, `pnpm --dir frontend run check`, and benchmark inventory):** PASS
  - `pnpm --dir frontend run check`: PASS (eslint, `tsc --noEmit`, 450 Vitest + 4 `check.test.mjs`, `vite build`).
  - Beta Playwright (`test_beta_audio_languages.py` + `test_beta_devices.py`): PASS (97/97).
  - `ruff check tests/web/beta/test_beta_audio_languages.py` + web guards + `tests/web/test_benchmark_live.py`: PASS (59/59).
  - `tests/web/test_benchmark_inventory.py` was removed on `main` in #984 (`fc5945278`); `tools/ci/benchmark_inventory.py` compiles cleanly.

## Rebuild R1–R4 Verification (Mutation-Tested Red-Green)

- **R1 (`DevicesScreen.tsx:193,313`):** `/api/cdm/remote-save` and `/api/cdm/add` route through `useSensitiveMutation`; `DevicesScreen.test.tsx:100-116` killed both mutants reverting either hook to `useCdmSnapshotMutation`.
- **R2 (`LanguagesScreen.tsx:170-172,295-297`):** `dataRef` initializes from warm `languagesQueryKeys.list` cache and stays synced with `languagesQuery.data`; `LanguagesScreen.test.tsx:144-184` killed the `null` init mutant.
- **R3 (`LanguagesScreen.tsx:307-320,346-353`):** `initialLoad` re-runs `runInitialGoing()` (`/api/runs?live=1`); `LanguagesScreen.test.tsx:186-214` killed the omitted-`runInitialGoing` mutant.
- **R4 (`DevicesScreen.tsx:117-124`):** `applyCdmSnapshot` calls `removeQueries` on `devicesQueryKeys.routes` when `snapshot.routes` is omitted; `DevicesScreen.test.tsx:184-211` killed the `setQueryData(undefined)` mutant.

## Security Pass

- `pr-security-review`: 0 findings on `origin/main...HEAD`. Remote secrets and `.wvd`/`.prd` uploads are purged from `MutationCache` via `useSensitiveMutation` on both settle and unmount; `DevicesScreen` uses SignInLock-safe `runtime.invalidateQueries`; all API paths are static except typed numeric `episode` on `/api/audio-upgrade/${String(episode)}`; 0 DOM XSS sinks.

## Test Gaps (not written — Medium/Low)

- `LanguagesScreen.tsx`: `handleAnswer` 404 gone-fade branch and `'whole'` choice are covered in Playwright (`test_beta_audio_languages.py`) only (Low).
- `DevicesScreen.tsx`: `handleRouteUpdate` `No CDM` toggle and `Preferred` dropdown are covered in Playwright (`test_beta_devices.py`) only (Low).

## Visual Proof

- `desktop.png` (1920x1080): Languages screen with audio-upgrade prompt and missing-audio list after Check.
- `devices-desktop.png` (1920x1080): Devices screen after adding a 3rd `.wvd` device, showing local devices and In Use routing.
- `tablet.png` (1024x768): Devices screen two-column layout at tablet width.
- `mobile.png` (375x667): Languages screen at mobile width.
- Console errors: 0 · Page errors: 0 · Failed API responses: 0.
