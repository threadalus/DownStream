# QA Report — Issue #968 (PR #1011) — v1 (PASS)

Reviewed Builder head `8225d4203e956cbffc8170b8cac0593d5b7bd253` (`issue-968-migrate-languages-devices-queries`).

## Acceptance Criteria

- **AC1 (Typed `useQuery` hooks; shared `queryKeys.inbox` and `queryKeys.config`):** PASS
  - `LanguagesScreen.test.tsx:78-84` verifies active observers on `languagesQueryKeys.list`, `queryKeys.inbox`, and `queryKeys.config`; `LanguagesScreen.tsx:237-239` uses `inboxQueryOptions` and `uiConfigQueryOptions`.
  - `DevicesScreen.test.tsx:83-86` verifies active observers on `devicesQueryKeys.cdm` and `devicesQueryKeys.routes`, plus fallback to `cdm.routes` when `/api/cdm/routes` returns 503.
- **AC2 (Language check/stop/wait/download/audio-upgrade and all `/api/cdm/*` actions via typed `useMutation`):** PASS
  - `LanguagesScreen.test.tsx:86-112` exercises `/api/audio-upgrade/1004`, `/api/profiles/preview`, `/api/ui/download`, `/api/languages/check`, `/api/languages/wait` (optimistic `waiting` + stale-poll survival), and unconditional `/api/languages/stop` (QA removed an `if (stopBtn)` guard that skipped Stop; verified red-green).
  - `DevicesScreen.test.tsx:88-146` exercises all eight `/api/cdm/*` mutations (`route`, `choose`, `reprovision`, `remote-delete`, `delete`, `remote-save`, `add`, `test`) and sequential `Test All`.
- **AC3 (CDM mutations invalidate `['home', 'cdm']` so Home reflects changes immediately):** PASS
  - `DevicesScreen.test.tsx:74-103,146` verifies `runtime.invalidateQueries` marks `['home', 'cdm']` invalidated on all eight `/api/cdm/*` mutations.
  - `DevicesScreen.test.tsx:150-172` (added by QA, verified red-green) confirms a `['home', 'cdm']` consumer with 30 s `staleTime` refetches immediately after a CDM mutation.
  - Live Chromium flow (`Home` → `Devices` → add `.wvd` → close Settings → `Home`) confirmed the Home `CDMs` card updated immediately from `2` to `3`.
- **AC4 (Screen tests, `pnpm --dir frontend run check`, and benchmark inventory):** PASS
  - `pnpm --dir frontend run check`: PASS (eslint, `tsc --noEmit`, 447 Vitest tests + 4 `check.test.mjs`, `vite build`).
  - Beta Playwright (`test_beta_audio_languages.py` + `test_beta_devices.py`): PASS (97/97).
  - `ruff check tests/web/beta/test_beta_audio_languages.py` + web guards + `tests/web/test_benchmark_live.py`: PASS (38/38).
  - `tests/web/test_benchmark_inventory.py` was removed on `main` in #984 (`fc5945278`); `tools/ci/benchmark_inventory.py` compiles cleanly.
  - Full Python unit suite (`tests/downloader tests/web tests/services --ignore=tests/web/beta`): 18,869 passed, 16 skipped, 1 unrelated timing flake (`test_availability_auth_holdoff.py`) that passed 37/37 in isolation.

## Security Pass

- `pr-security-review`: 0 findings on `origin/main...HEAD`. All `/api/cdm/*` and `/api/languages/*` routes are static strings (except existing typed `episode: number` on `/api/audio-upgrade/${String(episode)}`); `RemoteDeviceSheet` never caches or renders secrets; `DevicesScreen` uses SignInLock-safe `runtime.invalidateQueries`; no DOM XSS sinks or auth bypasses.

## Test Gaps (not written — Medium/Low)

- `LanguagesScreen.tsx`: `handleAnswer` 404 gone-fade branch and `'whole'` choice are covered in Playwright (`test_beta_audio_languages.py`) but not duplicated in Vitest; `dataRef.current` starts `null` until first fetch on a warm-cache remount (Medium).
- `DevicesScreen.tsx`: `handleRouteUpdate` `No CDM` toggle and `Preferred` dropdown are covered in Playwright (`test_beta_devices.py`) but not duplicated in Vitest (Low).

## Visual Proof

- `desktop.png` (1920x1080): Languages screen with audio-upgrade prompt and missing-audio episode list after check.
- `devices-desktop.png` (1920x1080): Devices screen after adding a 3rd `.wvd` device, showing local cards and In Use routing side by side.
- `tablet.png` (1024x768): Devices screen two-column layout at tablet width.
- `mobile.png` (375x667): Languages screen at mobile width.
- Console errors: 0 · Page errors: 0 · Failed API responses: 0.
