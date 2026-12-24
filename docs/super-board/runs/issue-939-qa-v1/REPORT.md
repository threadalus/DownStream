# QA Report — Issue #939 (v1)

- **PR:** #953 (`issue-939-remove-dead-helpers-and-merge-daemon-thread`)
- **Reviewed head:** `f42e19f74e1a4ea16b4132cde5a1aa27491e6010`
- **Verdict:** ✅ Pass (QA → Review)
- **Visual checks:** n/a — pure backend dead-code removal (`hybrid.py`, `_catalogue.py`) and daemon-thread helper merge (`web.py`) with no UI, CSS, or frontend changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.

## Acceptance Criteria Ledger

| AC | Status | Unit / Contract Proof | Component / E2E |
|---|---|---|---|
| AC1: Unused `global directories` and discarded `console.status("Already Injected")` are removed from `downstream/downloader/core/tracks/hybrid.py` | ✅ Pass | `downstream/downloader/core/tracks/hybrid.py:224-284` removes both dead statements (`rg` confirms 0 matches in `hybrid.py`); `tests/downloader/core/test_hybrid_hdr10plus.py:387-405` (`test_hybrid_returns_early_when_output_already_exists_without_status_call`) proves early return on existing output without invoking `console.status` or `extract_stream`. | n/a — backend Python init only |
| AC2: Redundant `if not eff_policy.is_internal: raise` branch is removed from `downstream/downloader/core/engine/_catalogue.py` while `SystemExit` still propagates | ✅ Pass | `downstream/downloader/core/engine/_catalogue.py:155-159` removes the redundant `try`/`except SystemExit` wrapper; `EngineRuntime.run` (`downstream/downloader/core/engine/runtime.py:165-171`) preserves policy gating; `tests/downloader/remote/unit/test_handlers_serialize.py:255-274` (`test_remote_search_propagates_system_exit_for_external_policy`) proves `SystemExit(2)` propagates for `is_internal=False` and converts to `APIError` for `is_internal=True`. | n/a — backend engine search only |
| AC3: `downstream/web/web.py` exposes one `_run_in_daemon_thread(fn, *args, name: str = "sonarr-events")` helper used by both `watch_sonarr_events` (`name="sonarr-events"`) and `watch_service_checks` (`name="service-check"`), and `in_daemon_thread` is removed | ✅ Pass | `downstream/web/web.py:10029-10049` defines `_run_in_daemon_thread(fn, *args, name: str = "sonarr-events")`, called by `watch_sonarr_events` (`downstream/web/web.py:10076`) and `watch_service_checks` (`downstream/web/web.py:12823`); `in_daemon_thread` is deleted (`rg` confirms 0 definitions/calls in `downstream/`). Verified by `tests/web/test_sonarr_events.py:374-404`, `tests/web/test_service_check.py:639-686`, and `tests/web/test_web_perf.py:2024` (preserves 2-arg monkeypatch seam). | n/a — backend asyncio loops only |
| AC4: `tests/web/test_sonarr_events.py`, `tests/web/test_service_check.py`, `tests/web/test_web_perf.py`, `tests/downloader/tracks/test_hybrid_selection.py`, `tests/web/test_module_map.py`, and `tests/web/test_lock_hygiene_guard.py` pass | ✅ Pass | Targeted AC4 + new tests pass 354/354; expanded guard + remote suite (`test_error_redaction_guard.py`, `test_coordinator.py`, `tests/downloader/remote`) passes 2439/2439 (2 macOS loopback skips); `check_local.py --base origin/main` passes ruff check, ruff format, bandit, mypy (266 source files), and zero-residue check. | n/a — backend suites |

## Commands Run

- `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend build && TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n auto --dist loadfile tests/web/test_sonarr_events.py tests/web/test_service_check.py tests/web/test_web_perf.py tests/downloader/tracks/test_hybrid_selection.py tests/downloader/core/test_hybrid_hdr10plus.py tests/downloader/remote/unit/test_handlers_serialize.py tests/web/test_module_map.py tests/web/test_lock_hygiene_guard.py -m "not live and not slow and not process" -q` → **354 passed in 12.05s**
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n auto --dist loadfile tests/web/test_error_redaction_guard.py tests/web/test_coordinator.py tests/downloader/remote -m "not live and not slow and not process" -q` → **2439 passed, 2 skipped in 23.04s**
- `pnpm --dir frontend run check` → **typecheck, eslint, vitest, and vite build passed (exit 0)**
- `python3 tools/ci/check_local.py --base origin/main` → **ruff check, ruff format, bandit (medium/medium), mypy (266 source files), and zero-residue check passed (exit 0)**

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` on `f42e19f74`.
- Removing `global directories` and discarded `console.status("Already Injected")` adds no attack surface. Dropping the redundant `except SystemExit` block in `_catalogue.py` does not alter policy authorization (`EngineRuntime.run` enforces `is_internal` handling). `_run_in_daemon_thread` takes static thread names from internal watchers, preserves `read_auth` and `no_credentials(e)` guards in `watch_service_checks`, and introduces no injection, auth bypass, secret exposure, or unsafe deserialization. Bandit medium/medium and `test_error_redaction_guard.py` pass.

## Two-Axis Code Review (`code-review`)

- **Standards:** 0 violations — conforms to `AGENTS.md`, `docs/web/module-map.md`, lock hygiene, and error-redaction guards; removes duplicated daemon-thread helper and dead statements.
- **Spec:** 0 gaps — all four ACs of #939 implemented and verified with no scope drift.

## Test Gaps (Not Written — Medium/Low)

- **Medium:** `_run_in_daemon_thread` settling a `BaseException` (such as `SystemExit`) after task cancellation or event-loop closure (`downstream/web/web.py:10035-10040`); `EmbeddedCatalogue.search` remote-search happy path returning `SearchResult` and non-`SystemExit` error propagation for `is_internal=False` (`downstream/downloader/core/engine/_catalogue.py:157-159`).
- **Low:** none.
