# Issue #955 QA Report (v2)

- **Issue:** #955 — ♻️ [refactor] frontend: type ConfigSnapshot and ui/config schemas
- **PR:** #972 (`issue-955-type-config-snapshot-schemas` @ `aca9abbcb`)
- **Verdict:** PASS — moving `QA → Review`
- **Visual screenshots:** Intentionally omitted — #955 is a non-visual API schema and HTTP/query client boundary refactor under `frontend/src/api/` and `frontend/src/query/keys.ts` (with a 1-line redundant `?? {}` cleanup in `ServicesScreen.tsx`).

## Acceptance Criteria Results

1. **AC1 — PASS:** `ConfigSnapshot` and `UiConfigPayload` expose typed sections (`settings` with `*_set` flags, `workers[*].api_key_set`, `audio_accept`, `audio_prefer`, `subs_accept`, `upgrade_days`; `defaults`; `service_defaults`; `series`; `movies`; `notifications` with numeric-or-string quiet hours; `tmdb_countries`; `hidden_series`; `quality_ladders`; optional `scoring_rules`; `versions: Record<string, string>`; `backups` including `{ error }`; `dl_options`; `services`; `service_names`) with zero new dependencies (`git diff origin/main -- frontend/package.json frontend/pnpm-lock.yaml` is empty).
   - Unit: `frontend/src/api/schemas.test.ts:237-253`, `tsc --noEmit` (exit 0).
   - Component: n/a (pure API schema/type slice; existing screen tests pass in `pnpm --dir frontend run check`).
   - E2E: `tests/web/beta/test_beta_config_and_budget.py` (3/3 pass against built bundle).
2. **AC2 — PASS:** Modular zero-dependency parsers under `frontend/src/api/schemas/` (`primitives.ts`, `config.ts`, `uiConfig.ts`) validate valid `/api/ui/config` and `PUT /api/ui/config` payloads and throw `PayloadValidationError` on malformed shapes.
   - Rebuild fix verified: `parseSettings` (`frontend/src/api/schemas/config.ts:41`) now validates `audio_accept`, `audio_prefer`, `subs_accept` (`string|boolean`) and `upgrade_days` (`string|number`, finite). Witnesses that failed on `b7a09b1e9` now throw `PayloadValidationError` on `aca9abbcb` (`frontend/src/api/schemas.test.ts:276-281`).
   - Unit: `frontend/src/api/schemas.test.ts:237-253,272-294`, `frontend/src/api/http.test.ts:266-273,295-296`, `frontend/src/query/client.test.ts:110-111,131-136`.
   - Component: n/a (screen callers unchanged in this expand slice).
   - E2E: `tests/web/beta/test_beta_config_and_budget.py` (3/3 pass).
3. **AC3 — PASS:** Unknown YAML keys inside config sections survive `parseConfigSnapshot`, `parseUiConfigPayload`, and `buildSaveConfigBody` round-trips untouched per ADR 0005.
   - Rebuild fix verified: `expectStringRecord` (`primitives.ts:35`), `parseEntryMap` (`config.ts:67`), and `parseNotifications` `events` (`config.ts:96`) now write dynamic keys via `defineOwn` (`Object.defineProperty`). Own `__proto__` keys that dropped and mutated `parseEntryMap`'s prototype on `b7a09b1e9` now stay own properties on `aca9abbcb` without prototype mutation (`frontend/src/api/schemas.test.ts:255-270`).
   - Unit: `frontend/src/api/schemas.test.ts:237-270`, `frontend/src/api/http.test.ts:285-294`.
   - Component: n/a.
   - E2E: `tests/web/beta/test_beta_config_and_budget.py::test_saving_a_series_loses_no_key` (pass).
4. **AC4 — PASS:** `pnpm --dir frontend run check` exited 0 (`tsc --noEmit`, `eslint .`, 25 test files / 394 tests passed including 14 in `schemas.test.ts` and 7 in `http.test.ts`, `vite build` clean).

## Additional Verification Run

- **Real backend payload probe:** Generated live payloads from `downstream.web.web.public_config` + `options.dl_specs()` + `profiles.templates()` (`rich`: 11 versions, 88 `dl_options`, 5 `quality_ladders`, 13 `scoring_rules`; `minimal_backups_error`: 7 versions, 88 `dl_options`, backups `{ error }`). Both parsed cleanly through `parseUiConfigPayload` via Vite SSR loader and preserved unknown YAML keys across `buildSaveConfigBody`.
- **Python guard suite** (11 files: `test_dom_xss_guard.py`, `test_css_hygiene.py`, `test_module_map.py`, `test_local_catalogue_contract.py`, `test_lock_hygiene_guard.py`, `test_error_redaction_guard.py`, `test_push_endpoint_guard.py`, `test_ci_parity.py`, `test_pre_push_drift.py`, `test_beta_xdist_guard.py`, `test_beta_locator_guard.py`): 171/171 passed.
- **Playwright Chromium beta config round-trip suite** (`tests/web/beta/test_beta_config_and_budget.py`): 3/3 passed.
- **Playwright Chromium ServicesScreen targeted smoke** (`tests/web/beta/test_beta_services_settings.py -k "services_without_a_managed_series or backend_service_key or downloader_out_of_reach"`): 3/3 passed.
- **Project verifier** (`verify-startup-recovery`): not affected (`downstream/web/jobs.py` untouched).

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings`.
- Complete diff against `origin/main` covers pure client-side TypeScript schema parsers, type re-exports, query/HTTP validation wiring, and unit tests. No secrets, auth bypasses, DOM XSS sinks, or server-side injection surfaces were added. `PayloadValidationError` messages report only static schema paths, never raw values. Dynamic-key map builders use `Object.defineProperty` (`defineOwn`) so own `__proto__` keys do not mutate prototypes.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- Valid `/api/ui/config` payload resolution test directly through `uiConfigQueryOptions` in `frontend/src/query/client.test.ts` (currently exercises malformed rejection; valid parsing is pinned in `schemas.test.ts:244-251`).
- Non-finite number rejections (`NaN` / `Infinity`) for `hidden_series`, `notifications.quiet`, `scoring_rules[*].value`, `backups.saved[*].size`, and `workers[*].max_concurrent` (shared `isFiniteNumber` helper is pinned on `upgrade_days` in `schemas.test.ts:280-281`).
- Malformed nested shapes for `service_defaults`, `series`, `movies`, `notifications.events`, `notifications.targets[*].levels`, `quality_ladders[*].steps`, `quality_ladders[*].profile`, and `backups.offsite`/`backups.latest`/`backups.error` (whitespace-only).
- `buildSaveConfigBody` unknown-key round-trip assertions for `notifications`, `service_defaults`, and `movies` in addition to `settings` and `series`.

## Notes for Reviewer Triage (Automated Bot Threads)

- `sourcery-ai` thread on `frontend/src/query/client.test.ts:135`: false positive (`QueryClient.query()` exists in the repo's `@tanstack/react-query` package and passes in Vitest).
- `sourcery-ai` thread on `frontend/src/api/http.test.ts:293`: pre-existing intentional behavior (`buildSaveConfigBody` replaces `defaults` wholesale so Options screen can clear default flags, already pinned in `http.test.ts:227-232`).
