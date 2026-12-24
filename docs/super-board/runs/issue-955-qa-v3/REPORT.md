# Issue #955 QA Report (v3)

- **Issue:** #955 — ♻️ [refactor] frontend: type ConfigSnapshot and ui/config schemas
- **PR:** #972 (`issue-955-type-config-snapshot-schemas`, rebuild 2 `7ff39ab85`)
- **Verdict:** PASS — moving `QA → Review`
- **Visual screenshots:** Intentionally omitted — #955 is a non-visual API schema and HTTP/query client boundary refactor under `frontend/src/api/` and `frontend/src/query/keys.ts` (plus a 1-line redundant `?? {}` cleanup in `ServicesScreen.tsx`).

## Acceptance Criteria Results

1. **AC1 — PASS:** `ConfigSnapshot` and `UiConfigPayload` expose typed sections (`settings` with `*_set` flags, `workers[*].api_key_set`, `audio_accept`, `audio_prefer`, `subs_accept`, `upgrade_days`; `defaults`; `service_defaults`; `series`; `movies` with `ConfigMovieValue`; `notifications` with numeric-or-string quiet hours; `tmdb_countries`; `hidden_series`; `quality_ladders`; optional `scoring_rules`; `versions: Record<string, string>`; `backups` including `{ error }`; `dl_options`; `services`; `service_names`) with zero new dependencies (`git diff origin/main -- frontend/package.json frontend/pnpm-lock.yaml` is empty).
   - Unit: `frontend/src/api/schemas.test.ts:245-291`, `tsc --noEmit` (exit 0).
   - Component: n/a (pure API schema/type slice; existing screen tests pass in `pnpm --dir frontend run check`).
   - E2E: `tests/web/beta/test_beta_config_and_budget.py` (3/3 pass).
2. **AC2 — PASS:** Modular zero-dependency parsers under `frontend/src/api/schemas/` (`primitives.ts`, `config.ts`, `uiConfig.ts`) validate valid `/api/ui/config` and `PUT /api/ui/config` payloads and throw `PayloadValidationError` on malformed shapes.
   - Rebuild 2 fixes verified:
     - R2: `parseMovies` (`frontend/src/api/schemas/config.ts:74-86`) validates object movie entries with `OPTION_FIELDS` + `skip_upgrades` and passes non-object movie entries (`null`, primitives, arrays) through verbatim via `defineOwn`, matching `downstream/web/web.py:714-719,2257-2263`.
     - R3: `series[*].sources` array check covered for both valid array and malformed non-array (`frontend/src/api/schemas.test.ts:233,250,322`).
     - R4: `checkFields(..., required = true)` missing-required-field throw covered (`frontend/src/api/schemas.test.ts:313`).
     - QA v3 test addition (red-green mutant verified): added rejecting tests for malformed `movies[*].ladder`, `options`, and `service_options` (`frontend/src/api/schemas.test.ts:281-290`), closing surviving mutant in `parseMovies` (`OPTION_FIELDS` spread). Removing `...OPTION_FIELDS` failed at `schemas.test.ts:283`; restoring passed all 395 tests.
   - Unit: `frontend/src/api/schemas.test.ts:245-336`, `frontend/src/api/http.test.ts:266-303`, `frontend/src/query/client.test.ts:110-111,131-136`.
   - Component: n/a.
   - E2E: `tests/web/beta/test_beta_config_and_budget.py` (3/3 pass).
3. **AC3 — PASS:** Unknown YAML keys inside config sections and non-object `movies` entries survive `parseConfigSnapshot`, `parseUiConfigPayload`, and `buildSaveConfigBody` round-trips untouched per ADR 0005, and dynamic-key maps preserve own `__proto__` keys via `defineOwn` without prototype mutation.
   - Unit: `frontend/src/api/schemas.test.ts:245-307`, `frontend/src/api/http.test.ts:285-299`.
   - Component: n/a.
   - E2E: `tests/web/beta/test_beta_config_and_budget.py::test_saving_a_series_loses_no_key` (pass).
4. **AC4 — PASS:** `pnpm --dir frontend run check` exited 0 (`tsc --noEmit`, `eslint .`, 25 test files / 395 tests passed including 15 in `schemas.test.ts` and 7 in `http.test.ts`, `vite build` clean).

## Additional Verification Run

- **Real backend payload probes:** Generated live `/api/ui/config` payloads from `downstream.web.web.public_config` + `options.dl_specs()` + `profiles.templates()`:
  - `minimal` (7 versions, 88 `dl_options`, `backups: { error }`)
  - `rich` (11 versions, 88 `dl_options`, 3 built-in ladders, workers with `api_key_set`, non-object `movies` entries `null`/string/array, unknown YAML keys)
  - `profiles` (5 `quality_ladders` with `profile` blocks, 13 `scoring_rules`, `quiet: null`, empty `backups.offsite`)
  All three parsed cleanly through `parseUiConfigPayload` via Vite SSR loader and preserved unknown YAML keys and non-object `movies` entries through `buildSaveConfigBody`.
- **Python guard suite** (11 files: `test_dom_xss_guard.py`, `test_css_hygiene.py`, `test_module_map.py`, `test_local_catalogue_contract.py`, `test_lock_hygiene_guard.py`, `test_error_redaction_guard.py`, `test_push_endpoint_guard.py`, `test_ci_parity.py`, `test_pre_push_drift.py`, `test_beta_xdist_guard.py`, `test_beta_locator_guard.py`): 171/171 passed.
- **Playwright Chromium beta config round-trip suite** (`tests/web/beta/test_beta_config_and_budget.py`): 3/3 passed.
- **Playwright Chromium ServicesScreen targeted smoke** (`tests/web/beta/test_beta_services_settings.py -k "services_without_a_managed_series or backend_service_key or downloader_out_of_reach"`): 3/3 passed.
- **Project verifier** (`verify-startup-recovery`): not affected (`downstream/web/jobs.py` untouched).

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings`.
- Complete diff against `origin/main` covers pure client-side TypeScript schema parsers, type re-exports, query/HTTP validation wiring, unit tests, and QA reports. No secrets, auth bypasses, DOM XSS sinks, or server-side injection surfaces were introduced. `PayloadValidationError` messages report static schema paths only. Dynamic-key map builders (`expectStringRecord`, `parseEntryMap`, `parseMovies`, `parseNotifications.events`) use `Object.defineProperty` (`defineOwn`) so own `__proto__` keys do not mutate prototypes.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- Valid `/api/ui/config` payload resolution test directly through `uiConfigQueryOptions` in `frontend/src/query/client.test.ts` (valid parsing is pinned in `schemas.test.ts:245-261`).
- Non-finite number rejections (`NaN` / `Infinity`) on `hidden_series`, `notifications.quiet`, `scoring_rules[*].value`, `backups.saved[*].size`, and `workers[*].max_concurrent` (shared `isFiniteNumber` helper is pinned on `upgrade_days` in `schemas.test.ts:319-320`).
- Malformed nested shapes for `service_defaults` fields, `notifications.events`, `notifications.targets[*].levels`, `quality_ladders[*].steps`/`profile`, and `backups.offsite`/`latest`/whitespace-only `error`.
- `buildSaveConfigBody` unknown-key round-trip assertions for `notifications` and `service_defaults` in addition to `settings`, `series`, and `movies`.

## Notes for Reviewer Triage (Automated Bot Threads)

- `plaintext-review` thread `PRRT_kwDOVvxFJs7IsCrP` (`frontend/src/api/schemas.test.ts:280`): addressed in this QA v3 commit by adding rejecting tests for malformed `movies[*].ladder`, `options`, and `service_options` (`schemas.test.ts:281-290`, red-green mutant verified).
- `sourcery-ai` note on `defaults` in `buildSaveConfigBody`: pre-existing intentional behavior (`frontend/src/api/http.ts:52`, unchanged in this PR; pinned in `http.test.ts:227-232`).
