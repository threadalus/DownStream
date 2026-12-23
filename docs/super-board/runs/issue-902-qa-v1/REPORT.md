# QA Report — Issue #902 (PR #909, v1)

- **Head tested:** `91eed5a0619255e08b1789905259ad870f4603ec` · **Verdict:** PASS (4/4 AC)
- **AC1 (native dialog helpers):** `MovieDetailScreen.tsx:41,162,168,178` and `SeriesOverviewView.tsx:68,771-811,1092` import `openNativeDialog`/`closeNativeDialog` from `libraryState.ts`; 0 local `openDialog`/`closeDialog` remain; unit `libraryState.test.ts:286-300`, component `SeriesMatchPanel.test.tsx:606,1604`, e2e `test_beta_movies.py` + `test_beta_series.py`.
- **AC2 (shared offer builder):** `buildServiceOfferItems` (`AvailabilityParts.tsx:1200-1240`) used by `MovieDetailScreen.tsx:477` and `EpisodeOffers.tsx:149`; movie `tmdbId`/`movieFileId` and TV `tvdb`/`episodeFileId` stay in callers; unit `SeriesMatchPanel.test.tsx:216-252`, component `SeriesMatchPanel.test.tsx:521-652,2225-2295`.
- **AC3 (`pnpm --dir frontend test`):** 24 files, 372 passed (0 failed).
- **AC4 (`pnpm --dir frontend run check` + `check_local.py`):** tsc, eslint, vitest, vite build, zero-residue all exit 0.
- **Browser & regression:** `pytest -n auto tests/web/beta/test_beta_movies.py tests/web/beta/test_beta_series.py -q` → 388 passed; `test_dom_xss_guard.py`, `test_css_hygiene.py`, `test_display_services.py` → 13 passed.
- **Visual checks:** `desktop.png` (1920×1080), `tablet.png` (1024×768), `mobile.png` (375×667), `ac1-movie-dialog.png`, `ac2-series-overview.png` — 0 console errors, 0 page errors, 0 5xx responses.
- **Security (`pr-security-review`):** 0 findings (pure frontend TS/React refactor; no new sinks, secrets, or auth changes).
- **Test gaps (not written — Medium/Low):** `buildServiceOfferItems` offer-level `needsSignIn`, `retryDisabled: true` on non-auth failures, empty failure reason fallbacks, and clicking a `retry: true` movie match row (`[data-offer-action="ATVP"]`) directly in `MovieDetailScreen`.
