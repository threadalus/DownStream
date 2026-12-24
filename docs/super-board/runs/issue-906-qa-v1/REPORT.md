# QA Report — Issue #906 (v1)

- **PR:** #925 (`issue-906-shared-title-entry-normalisation`)
- **Reviewed head:** `4653b86313c4c1e12e6cb2a6747658f8ad3168ee`
- **Verdict:** ✅ Pass (QA → Review)
- **Visual checks:** n/a — backend config-save validation and normalisation with no UI changes; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py` startup recovery, untouched by this diff.

## Acceptance Criteria Ledger

| AC | Status | Verification Proof |
|---|---|---|
| AC1: `checked_config` in `downstream/web/web.py` routes both `series` and `movies` entries through a shared per-library entry-normaliser hook that dispatches by library kind without merging series-only fields into movie entries | ✅ Pass | `normalise_title_entry` (`downstream/web/web.py:2064-2231`) dispatches `"movies"`/`"movie"` to `_normalise_movie_entry` (`downstream/web/web.py:2030-2061`) and `"series"`/`"tv"` to the series branch; `checked_config` routes both maps through it (`downstream/web/web.py:2257-2268`). Unit: `tests/web/test_web.py:7173-7201` (spies dispatch order `[("series", 123), ("movies", 603), ("movies", "0700")]` and confirms no series fields leak into movies); `tests/web/test_movies.py:1916, 1955-1964`. |
| AC2: Movie entries validate `options`, `service_options`, and `ladder` on save with targeted validation errors matching series-entry error conventions, while explicitly preserving unknown top-level keys and existing ladder-rename/delete behaviour | ✅ Pass | `_normalise_movie_entry` validates mapping shape, `options` (`check_options` with `dl_specs`), `service_options` (`check_options` with `free=True`), and `ladder` (`check_ladder_name`), while deep-copying unknown top-level keys and leaving boolean/non-numeric movie keys untouched (`downstream/web/web.py:1714-1715, 2030-2061, 2262-2268, 2588-2594`). Unit: `tests/web/test_movies.py:1864-1952` (13 invalid cases, unknown-key preservation, plain/quoted keys, boolean/non-numeric keys, ladder rename/delete); `tests/web/test_web.py:7204-7216` (`backup_data` rejects malformed movies and restores valid quoted keys with unknown keys). |
| AC3: `uv run pytest -c pyproject.toml tests/web/test_movies.py tests/web/test_web.py -q` passes, including tests for invalid movie `options`/`service_options`/`ladder` rejection, unknown-key preservation, ladder rename/delete, and plain/quoted keys | ✅ Pass | `1011 passed` in `tests/web/test_movies.py` and `tests/web/test_web.py`. Also verified: `39 passed` on guard tests (`test_error_redaction_guard.py`, `test_module_map.py`, `test_lock_hygiene_guard.py`, `test_local_catalogue_contract.py`), `19265 passed, 16 skipped` across full `verify_commands` Python suite, and `pnpm --dir frontend run check` exit 0. |
| AC4: `python3 tools/ci/check_local.py` exits 0 | ✅ Pass | Both `python3 tools/ci/check_local.py` and `python3 tools/ci/check_local.py --base origin/main` exited 0 (`ruff check`, `ruff format --check`, `bandit`, `mypy downstream/web` across 32 files, `check_zero_residue.py`). |

## Security Pass (`pr-security-review`)

- **Result:** `pr-security-review: 0 findings` (inline review of full diff against `origin/main` across all 3 modified files; non-string option keys and non-string ladder names now fail fast with 400 `HTTPBadRequest` without leaking option values or secrets; `previous["auth"]` unchanged; `backup_data` retains `_freeze_value(data, strict=True)` cycle protection; 0 findings at confidence ≥ 8; Bandit and `test_error_redaction_guard.py` clean).

## Test Gaps (Not Written)

- Medium: `downstream/web/web.py:2042-2046` — falsy non-mapping `options`/`service_options` values (e.g. `[]`, `""`, `False`) and `None`-valued movie validated keys (`{"ladder": None, "options": None, "extra": 1}`) are not yet directly covered by unit cases in `tests/web/test_movies.py`.
- Medium: `downstream/web/web.py:2077-2080, 2111-2116` — new `Mapping` guards for non-mapping `series` entry and non-mapping series `options`/`service_options` in `normalise_title_entry("series", ...)` are not directly asserted in `tests/web/test_web.py`.
- Low: `downstream/web/web.py:2037, 2075` — default `key=""` / `key=0` formatting in `_normalise_movie_entry` and `"tv"` kind alias in `normalise_title_entry`.
