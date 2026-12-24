# Issue #955 QA Report (v1)

- **Issue:** #955 — ♻️ [refactor] frontend: type ConfigSnapshot and ui/config schemas
- **PR:** #972 (`issue-955-type-config-snapshot-schemas` @ `b7a09b1e9`)
- **Verdict:** FAIL — bounced to Builder (`QA → Ready`, `loop:rebuild-1`)
- **Visual screenshots:** Intentionally omitted — #955 is a non-visual API schema and HTTP/query client boundary refactor under `frontend/src/api/` and `frontend/src/query/keys.ts`.

## Acceptance Criteria Results

1. **AC1 — PASS:** `ConfigSnapshot` and `UiConfigPayload` expose typed sections (`settings` with `*_set` flags and `workers[*].api_key_set`, `defaults`, `service_defaults`, `series`, `movies`, `notifications`, `tmdb_countries`, `hidden_series`, `quality_ladders`, optional `scoring_rules`, `versions: Record<string, string>`, `backups`, `dl_options`, `services`, `service_names`) with zero new `frontend/package.json` or `frontend/pnpm-lock.yaml` dependencies.
2. **AC2 — FAIL:** `parseSettings` (`frontend/src/api/schemas/config.ts:44-55`) omits runtime validation for four typed fields declared on `ConfigSettings` (`audio_accept?: string | boolean`, `audio_prefer?: string | boolean`, `subs_accept?: string | boolean`, `upgrade_days?: number | string`). Malformed payloads pass without throwing `PayloadValidationError`.
   - **Witnesses (unit):**
     - `parseConfigSnapshot({ versions: {}, settings: { audio_accept: 123 } })` -> returned object instead of throwing `PayloadValidationError`
     - `parseConfigSnapshot({ versions: {}, settings: { audio_prefer: {} } })` -> returned object instead of throwing `PayloadValidationError`
     - `parseConfigSnapshot({ versions: {}, settings: { subs_accept: [] } })` -> returned object instead of throwing `PayloadValidationError`
     - `parseConfigSnapshot({ versions: {}, settings: { upgrade_days: true } })` -> returned object instead of throwing `PayloadValidationError`
     - `parseConfigSnapshot({ versions: {}, settings: { upgrade_days: Number.NaN } })` -> returned object instead of throwing `PayloadValidationError`
   - **Expected:** Throw `PayloadValidationError` for each malformed declared field on `ConfigSettings`.
   - **Target files:** `frontend/src/api/schemas/config.ts`, `frontend/src/api/schemas.test.ts`
3. **AC3 — FAIL:** Dynamic-key object builders assign via `out[k] = ...` onto plain `{}` objects in `parseEntryMap` (`frontend/src/api/schemas/config.ts:61,67`), `parseNotifications` `events` (`frontend/src/api/schemas/config.ts:88,92`), and `expectStringRecord` (`frontend/src/api/schemas/primitives.ts:30,33`). An own `__proto__` key parsed from JSON is dropped from own properties on round-trip and mutates the output prototype in `parseEntryMap`.
   - **Witness (unit):**
     - `const parsed = parseConfigSnapshot(JSON.parse('{"versions":{"__proto__":"v1"},"series":{"__proto__":{"managed":true}}}'));`
     - Observed: `Object.hasOwn(parsed.versions, '__proto__') === false`, `Object.hasOwn(parsed.series, '__proto__') === false`, and `parsed.series.managed === true` (inherited via mutated prototype).
   - **Expected:** Own keys (including `__proto__`) remain own properties (e.g. via `Object.defineProperty`) without mutating `Object.getPrototypeOf(out)` or leaking inherited lookups.
   - **Target files:** `frontend/src/api/schemas/primitives.ts`, `frontend/src/api/schemas/config.ts`, `frontend/src/api/schemas.test.ts`
4. **AC4 — PASS:** `pnpm --dir frontend run check` exited 0 (`tsc --noEmit`, `eslint .`, 25 test files / 393 tests passing, `vite build`).

## Additional Verification Run

- Real backend payload check (`web.public_config` + `options.dl_specs()` on `beta_harness.rich` and `beta_harness.configured`): both parsed cleanly through `parseUiConfigPayload` (9 version keys, 88 `dl_options`).
- Python guard suite (`test_dom_xss_guard.py`, `test_css_hygiene.py`, `test_benchmark_inventory.py`, `test_module_map.py`, `test_local_catalogue_contract.py`): 36/36 passed.
- Playwright config round-trip suite (`tests/web/beta/test_beta_config_and_budget.py`): 3/3 passed.

## Security Pass (`pr-security-review`)

- **Result:** 0 findings.
- Diff covers pure client-side TypeScript schema validators, type exports, and unit tests. No secrets, auth bypasses, DOM XSS sinks, or server-side injection surfaces were introduced. The `__proto__` prototype mutation in `parseEntryMap` affects only the local returned map from the authenticated server's own `/api/ui/config` JSON (does not pollute `Object.prototype`) and is tracked above as a functional/round-trip defect under AC3.

## Test-Gap Check — Medium / Low Gaps (Not Written)

- Non-finite number rejections (`NaN` / `Infinity`) for `hidden_series`, `notifications.quiet`, `scoring_rules[*].value`, and `backups.saved[*].size`.
- Malformed nested shapes for `service_defaults`, `series`, `movies`, `notifications.events`, `notifications.targets[*].levels`, `quality_ladders[*].profile`, `quality_ladders[*].steps`, and `backups.offsite`/`backups.latest`/`backups.error` (whitespace-only).
- `buildSaveConfigBody` unknown-key round-trip assertions for `notifications`, `service_defaults`, and `movies` in addition to `settings` and `series`.
