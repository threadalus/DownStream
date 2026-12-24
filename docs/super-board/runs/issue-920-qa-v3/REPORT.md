# QA Report — Issue #920 (v3 — Post-Rebase)

- **PR:** #942 (`issue-920-rank-unset-ladder-ties-by-service-priority`) · **Reviewed head:** `65d3c89c3` (merged `origin/main` `52e39bc7c`) · **Verdict:** ✅ Pass
- **Visual checks:** n/a — backend ranking and cache-fingerprint change in `downstream/web/movies.py` and `downstream/web/quality.py` with no UI edits; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings — full diff vs `origin/main` removes `priority_before_bitrate` from `candidate_rank_key` / `MovieCandidate.rank_for` and appends literal `"unset-priority-first"` to the non-cryptographic `ladder_fingerprint` payload when `not ladder and priority`; no new input, auth, crypto, injection, or data-exposure surfaces.

## Acceptance Criteria Ledger

| AC | Status | Proof |
|---|---|---|
| AC1: Without a Quality ladder, an Eligible source on a higher-priority service beats a higher-bitrate Eligible source at equal resolution and dynamic range | ✅ | `tests/web/test_movies.py:434-453`, `tests/web/test_movies.py:487-498`, `tests/web/test_quality.py:249-261` passing on `65d3c89c3`; R1 pre-change cache invalidation (`tests/web/test_movies.py:503-522`) passing on `65d3c89c3`. |
| AC2: With a Quality ladder, ladder steps still outrank Service priority and Service priority breaks ties within the same step | ✅ | `tests/web/test_movies.py:414-431` and `tests/web/test_movies.py:456-485` (`movie_quality_ladder="1080p first"`) passing on `65d3c89c3`. |
| AC3: `downstream/web/quality.py::candidate_rank_key` no longer accepts or exposes `priority_before_bitrate` | ✅ | `tests/web/test_quality.py:240-247` (`inspect.signature` + `pytest.raises(TypeError)`); `rg priority_before_bitrate` finds 0 production callers. |
| AC4: `tests/web/test_movies.py` verifies both unset-ladder Service priority tie-breaking and ladder-enabled ranking, and the full pytest suite passes | ✅ | Targeted `tests/web/test_movies.py tests/web/test_quality.py tests/web/test_stream_profiles.py`: 232 passed; `tests/services/test_session_files.py`: 35 passed; `pnpm --dir frontend install --frozen-lockfile && pnpm --dir frontend run check` (26 test files / 390 tests) & `tools/ci/check_local.py --base origin/main` clean; full pytest suite: 19268 passed, 16 skipped, 0 failed. |

## Post-Rebase Verification

- **Diff integrity vs `origin/main` (`52e39bc7c`):** `git diff 99326def4..65d3c89c3 -- downstream/web/movies.py downstream/web/quality.py tests/web/test_movies.py tests/web/test_quality.py` is empty; the rebase merge introduced zero regressions to the #920 changes or tests.
- **Prior merge-gate blocker resolved:** `tests/services/test_session_files.py::test_session_store_lock_does_not_follow_existing_symlink` passes cleanly both standalone (`35 passed`) and in the full `config.verify_commands` pytest run (`19268 passed, 16 skipped, 0 failed`).

## Test Gaps (Not Written)

- Medium: `recheck_movie` retained-match re-sorting (`downstream/web/movies.py:905`) under unset-ladder Service priority tie-breaking; end-to-end `upgrade_listing` invalidation of a pre-change `profile_stamp="287c3858af87"` stored upgrade row (shares `ladder_fingerprint`).
- Low: equal-priority, equal-bitrate alphabetical `display_tag` tie-breaking and `has_error=True` higher-priority candidate losing to a valid lower-priority candidate in `tests/web/test_movies.py`.
