# DownStream

Feature, UI or behaviour change: read `docs/adr/` first. Those decisions are settled; code that contradicts one is a bug.

Editing `downstream/web/web.py` or `downstream/web/sync.py`: read `docs/web/module-map.md` first for verified landmarks in both files.

Netflix TV pairing, PlayReady SL3000 licensing, Apple TV+ QR pairing, Netflix playback-stop events, or Stan UHD profiles: read `docs/services/IMPOSSIBLE.md` before changing those adapters.

Stan Android TV service discovery or device-pairing QR: read `docs/reference/stan-androidtv-contract.md` before changing the Stan adapter.

Any text a failure shows: follow `docs/error-messages.md`.

Opening a pull request: follow `CONTRIBUTING.md`. The release writes `CHANGELOG.md` and the version from the pull request's title and `## Release Notes`, so leave both alone. Before changing `.github/workflows/release.yml` or `tools/ci/release.py`, read `docs/releasing.md`.

Merging a pull request: once every CI job is green, wait at most 10 minutes for `Kody Code Review`, then merge without it if no review thread is open. If Kody reports a real bug after the merge, fix it in a new pull request.

## Local checks

Use this hook only in trusted clones. It runs code from the checkout with your local file permissions. Review unfamiliar changes in an isolated environment before pushing them.

Install the hook once per clone from the repository root. If you already use a pre-push hook or a custom `core.hooksPath`, integrate `tools/ci/pre-push` there and pass it Git's original input.

```sh
hook=$(git rev-parse --git-path hooks/pre-push) &&
  mkdir -p "$(dirname "$hook")" &&
  cp -n tools/ci/pre-push "$hook"
```

`cp -n` leaves an existing copy unchanged, and every worktree of that clone shares the installed hook. `python3 tools/ci/check_local.py` warns when `hooks/pre-push` is missing or differs from `tools/ci/pre-push`. It does not execute or replace the installed hook.

If the warning appears, compare the files first. Refresh only when the installed file is still a DownStream copy of `tools/ci/pre-push`:

```sh
hook=$(git rev-parse --git-path hooks/pre-push) &&
  diff -u "$hook" tools/ci/pre-push
```

```sh
hook=$(git rev-parse --git-path hooks/pre-push) &&
  cp tools/ci/pre-push "$hook" &&
  chmod +x "$hook"
```

Leave a customized hook in place and fold in the current `tools/ci/pre-push` yourself.

Push from a clean checkout with every outgoing branch and tag pointing to `HEAD`. Leave it untouched until the push finishes. Deleting refs alone skips checks.

The hook lints the files changed since the previous remote tip. It runs Ruff and Bandit, mypy on the changed packages (`downstream/downloader`, `downstream/web`, `downstream/services`), and the frontend typecheck, lint and Vitest tests. For a new branch, it compares with the common ancestor of the main or integration branch. Python tests run in CI, not before a push.

Each PR runs the Python unit tests and the browser tests for the screens it changes. The downloader tests are skipped when only `frontend/` and `tests/web/` change. Run `python3 tools/ci/check_local.py --list` to preview those browser tests; `--base <commit>` sets the comparison point. Pushes to main publish the image without re-running tests. GitHub Actions (`.github/workflows/ci.yml`) runs the full Chromium suite on release tags. Keep pre-publish security and image checks enabled. `docs/ci-checks.md` lists every check and the settings kept outside Git.

## Rules and enforcement

| Rule | Enforced by |
| --- | --- |
| Warm browsing `GET` routes read the local catalogue, never live Sonarr/Radarr (ADR 0004) | `tests/web/test_local_catalogue_contract.py` |
| Beta browser tests scope text locators via `on_screen(...)`, never raw `page.get_by_text` | `tests/web/test_beta_locator_guard.py` |
| Never hold a synchronous lock across `await`, or any shared lock across blocking HTTP/subprocess calls | `tests/web/test_lock_hygiene_guard.py` |
| Redact secrets, tokens, and tracebacks from HTTP errors and logs | `tests/web/test_error_redaction_guard.py` |
| Keep `docs/web/module-map.md` landmarks aligned with `downstream/web/web.py` and `downstream/web/sync.py` | `tests/web/test_module_map.py` |
| Follow service adapter conventions and keep repo doc paths valid | `tests/services/test_adapter_conventions.py`, `tests/services/test_session_lock_wiring.py` |
| Living install/Docker docs match the shipped Compose file and clone URLs | `tests/web/test_doc_truth_phantoms.py` |
| Scheduler and adapter tests share one sign-in error pattern (`downstream/web/sign_in.py::LOGIN`) | `tests/services/test_adapter_conventions.py` (`test_scheduler_sign_in_words_is_shared_login_pattern`) |
| Living docs name current repo paths and skip retired agent tooling and archived companion repos | `tests/web/test_doc_truth.py` |
| Living agent docs name `threadalus/DownStream`, never the pre-rename GitHub owner | `tests/services/test_adapter_conventions.py` (`test_living_docs_use_current_github_owner`) |
| Prevent DOM XSS sinks, unsafe CSS, and SSRF push endpoints | `tests/web/test_dom_xss_guard.py`, `tests/web/test_css_hygiene.py`, `tests/web/test_push_endpoint_guard.py` |
| Keep pre-push checks, CI parity, and beta xdist isolation intact | `tools/ci/check_local.py`, `tests/web/test_ci_parity.py`, `tests/web/test_pre_push_drift.py`, `tests/web/test_beta_xdist_guard.py` |
| No leftover legacy package names in tracked code or markdown outside the scanner allowlist | `tools/ci/check_zero_residue.py`, `tests/web/test_zero_residue.py` |
| Leave `CHANGELOG.md` and version edits to the release workflow | `docs/releasing.md` (release workflow) |
| Architectural & domain judgment (ADRs, error copy, impossible adapter constraints) | `docs/adr/`, `docs/error-messages.md`, `docs/services/IMPOSSIBLE.md`, `docs/reference/stan-androidtv-contract.md` (review only) |

## Agent skills

- GitHub Issues and Wayfinder — `docs/agents/issue-tracker.md`
- Triage labels — `docs/agents/triage-labels.md`
- Domain terms and decisions — `docs/agents/domain.md`
