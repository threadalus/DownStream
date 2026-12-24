# QA Report — Issue #923 (v1)

- **PR:** #952 (`issue-923-config-save-shelf-wake`)
- **Reviewed head:** `4ad3de5cead330bbe79764dfd9b333d605ce964a`
- **Verdict:** ✅ Pass (QA → Review)
- **Visual checks:** n/a — backend HTTP handlers (`downstream/web/web.py`) and movie listing helper (`downstream/web/movies.py`) with no UI edits; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.

## Acceptance Criteria Ledger

| AC | Status | Unit / HTTP Contract Proof | Component / E2E |
|---|---|---|---|
| AC1: `PUT /api/ui/config` changing release settings on a mounted app returns HTTP 200 immediately, sets `shelves["tv"].wake`, and makes zero live Sonarr calls | ✅ Pass | `tests/web/test_local_catalogue_contract.py:627-706` (`test_save_config_release_change_wakes_tv_shelf_without_live_sonarr`) verifies `save_config` (`downstream/web/web.py:2019-2020`) returns HTTP 200, persists `release_time: "21:30"`, sets `tv_shelf.wake`, and records zero calls on `_PoisonedSonarr`; unrelated `history_days` change leaves `wake` unset. | n/a — backend HTTP handler only |
| AC2: `movies.listing(..., library=None)` raises `ValueError` unless `allow_live=True` is passed explicitly | ✅ Pass | `tests/web/test_movies.py:4294-4323` (`test_listing_requires_preloaded_library_unless_allow_live_is_explicit`) verifies `movies.listing` (`downstream/web/movies.py:1898-1909`) raises `ValueError` for omitted `library` and `library=None`, raises `TypeError` for positional `allow_live`, allows `library=[]` with zero live Radarr calls, and permits live fetch when `allow_live=True`. | n/a — backend Python function only |
| AC3: `GET /api/movies` serves from the warm local movie shelf with zero live Radarr calls, never passes `allow_live=True` when shelves are mounted, and still refreshes on explicit `GET /api/movies?refresh=1` | ✅ Pass | `tests/web/test_local_catalogue_contract.py:709-822` (`test_movie_list_uses_shelf_without_allow_live_and_refreshes_on_query`) verifies `movie_list` (`downstream/web/web.py:3191-3209`) serves warm reads with zero Radarr calls and no `allow_live` kwarg, refreshes on `?refresh=1` without `allow_live`, returns HTTP 503 naming DownStream (not Radarr) when shelf `movies` is `None`, and passes `allow_live=True` only on a bare app without shelves. | n/a — backend HTTP handler only |
| AC4: Existing `tests/web/test_movies.py`, `tests/web/test_web_perf.py`, `tests/web/test_local_catalogue_contract.py`, and `tests/web/test_lock_hygiene_guard.py` pass | ✅ Pass | Targeted AC4 suite: 306/306 passed; expanded guard suite (+ `test_catalogue.py`, `test_module_map.py`, `test_error_redaction_guard.py`): 383/383 passed; full `tests/web` suite: 5335/5335 passed; `pnpm --dir frontend run check` and `check_local.py` clean. | n/a — backend suites |

## Commands Run

- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n auto --dist loadfile tests/web/test_movies.py tests/web/test_web_perf.py tests/web/test_local_catalogue_contract.py tests/web/test_lock_hygiene_guard.py -q` → **306 passed in 11.63s**
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n auto --dist loadfile tests/web/test_movies.py tests/web/test_web_perf.py tests/web/test_local_catalogue_contract.py tests/web/test_lock_hygiene_guard.py tests/web/test_catalogue.py tests/web/test_module_map.py tests/web/test_error_redaction_guard.py -q` → **383 passed in 11.94s**
- `TZ=Australia/Melbourne uv run --locked --python 3.13 --group dev --group test pytest -c pyproject.toml -n auto --dist loadfile tests/web --ignore=tests/web/beta -m 'not live and not slow and not process' -q` → **5335 passed in 41.17s**
- `pnpm --dir frontend run check` → **typecheck, eslint, vitest, and vite build passed (exit 0)**
- `python3 tools/ci/check_local.py --base origin/main` → **ruff check, ruff format, bandit (medium/medium), mypy (32 source files), and zero-residue check passed (exit 0)**

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` on `4ad3de5ce`.
- `allow_live` is server-internal (never driven by request parameters) and only set to `True` on bare apps without mounted shelves. `save_config` removes a synchronous outbound Sonarr call per config save while preserving `password_required` and `same_origin_only` guards. The new HTTP 503 response uses a static DownStream message with no secret, URL, or traceback exposure (`test_error_redaction_guard.py` and Bandit medium/medium pass).

## Two-Axis Code Review (`code-review`)

- **Standards:** 0 violations — conforms to ADR 0004 (`docs/adr/0004-local-catalogue-cache.md`), error copy rules (`docs/error-messages.md`), lock hygiene, and module map (`docs/web/module-map.md`).
- **Spec:** 0 gaps — all four ACs of #923 implemented and verified with no scope drift.

## Test Gaps (Not Written — Medium/Low)

- **Medium:** Mounted `GET /api/movies?refresh=1` when Radarr raises `requests.RequestException` (verifying HTTP 502 via `radarr.radarr_failure` in the narrowed `try` block at `downstream/web/web.py:3195-3196`); release-setting saves changing `settings.timezone` or `release_day`/`release_zone` or occurring on a cold TV shelf (`tv_shelf.current is None`).
- **Low:** Calling `movies.listing(..., library=[...], allow_live=True)` to confirm an explicit preloaded list still avoids calling `radarr.radarr_movies`.
