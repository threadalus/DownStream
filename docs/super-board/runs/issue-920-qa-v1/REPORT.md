# QA Report — Issue #920 (v1)

- **PR:** #942 (`issue-920-rank-unset-ladder-ties-by-service-priority`) · **Reviewed base head:** `7cc0a42da` · **Verdict:** ✅ Pass
- **Visual checks:** n/a — backend ranking change in `downstream/web/movies.py` and `downstream/web/quality.py` with no UI edits; screenshots intentionally omitted.
- **Project verifier:** n/a — `.agents/skills/verify-startup-recovery` targets `downstream/web/jobs.py`, untouched here.
- **Security (`pr-security-review`):** 0 findings — diff only drops `priority_before_bitrate` from `candidate_rank_key` and its call in `MovieCandidate.rank_for`; no new input, auth, crypto, injection, or data-exposure surfaces.

## Acceptance Criteria Ledger

| AC | Status | Proof |
|---|---|---|
| AC1: Without a Quality ladder, an Eligible source on a higher-priority service beats a higher-bitrate Eligible source at equal resolution and dynamic range | ✅ | `tests/web/test_movies.py:434-453`, `tests/web/test_movies.py:487-498`, `tests/web/test_quality.py:249-261`; red-green mutation verified (swapping `priority` and `-bitrate` in `quality.py:862` fails `test_movies.py:494`). |
| AC2: With a Quality ladder, ladder steps still outrank Service priority and Service priority breaks ties within the same step | ✅ | `tests/web/test_movies.py:414-431` and new `tests/web/test_movies.py:456-485` (`movie_quality_ladder="1080p first"`): red-green mutation verified against both `has_ladder=False` in `movies.py:784` (`test_movies.py:479` fails) and `-hdr` before `priority` in `quality.py:859` (`test_movies.py:479` fails). |
| AC3: `downstream/web/quality.py::candidate_rank_key` no longer accepts or exposes `priority_before_bitrate` | ✅ | `tests/web/test_quality.py:240-247` (`inspect.signature` + `pytest.raises(TypeError)`); `rg priority_before_bitrate` finds 0 production callers. |
| AC4: `tests/web/test_movies.py` verifies both unset-ladder Service priority tie-breaking and ladder-enabled ranking, and the full pytest suite passes | ✅ | Targeted `tests/web/test_movies.py tests/web/test_quality.py`: 202 passed; `tools/ci/check_local.py --base origin/main` (ruff, ruff format, bandit, mypy, zero-residue) + `pnpm --dir frontend run check` clean; full pytest suite: 19267 passed, 16 skipped, 0 failed. |

## Test Gaps (Not Written)

- Medium: `recheck_movie` retained-match re-sorting (`downstream/web/movies.py:902`) under unset-ladder Service priority tie-breaking; Sourcery advisory on pre-deployment cached `last_search` reports before refresh (left for Reviewer triage).
- Low: equal-priority, equal-bitrate alphabetical `display_tag` tie-breaking in `tests/web/test_movies.py`; `has_error=True` with higher Service priority losing to a valid lower-priority source in `tests/web/test_movies.py`.
