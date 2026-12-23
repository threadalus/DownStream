# DownStream

Feature, UI or behaviour change: read `docs/adr/` first. Those decisions are settled; code that contradicts one is a bug.

Editing `downstream/web/web.py` or `downstream/web/sync.py`: read `docs/web/module-map.md` first for verified landmarks in both files.

Netflix TV pairing, PlayReady SL3000 licensing, Apple TV+ QR pairing, Netflix playback-stop events, or Stan UHD profiles: read `docs/services/IMPOSSIBLE.md` before changing those adapters.

Stan Android TV service discovery or device-pairing QR: read `docs/reference/stan-androidtv-contract.md` before changing the Stan adapter.

Any text a failure shows: follow `docs/error-messages.md`.

Opening a pull request: follow `CONTRIBUTING.md`. The release writes `CHANGELOG.md` and the version from the pull request's title and `## Release Notes`, so leave both alone. Before changing `.github/workflows/release.yml` or `tools/ci/release.py`, read `docs/releasing.md`.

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

Each PR runs every Python unit test and the browser tests for the screens it changes. Run `python3 tools/ci/check_local.py --list` to preview those browser tests; `--base <commit>` sets the comparison point. Pushes to main publish the image without re-running tests. CircleCI (`.circleci/config.yml`) runs the full Chromium suite on release tags. Keep pre-publish security and image checks enabled. `docs/ci-checks.md` lists every check and the settings kept outside Git.

## Agent skills

- GitHub Issues and Wayfinder — `docs/agents/issue-tracker.md`
- Triage labels — `docs/agents/triage-labels.md`
- Domain terms and decisions — `docs/agents/domain.md`

<!-- super-board:begin v3.3.0 (managed; edits inside are overwritten on upgrade) -->
## Super Board

Board: Backlog · Ready · Building · QA · Review · Blocked · Done. Labels route: `qa` skips Building · `bug`, `feature`, none → built first.

| When | Use | NEVER |
|---|---|---|
| Set up / repair the board | `/super-board onboard` | DON'T hand-edit config mid-run |
| Check tickets before a run | `/super-board lint` | NEVER run with AC-less tickets |
| Drain the board | `/super-board run` | NEVER build, test or merge from the orchestrator |
| Board state / halt | `/super-board status` · `/super-board stop` | |
| Build one ticket | `/super-build` | NEVER build outside the card's worktree |
| QA a branch, or a live URL alone | `/super-qa` · `/super-qa <url>` | NEVER mark QA pass without evidence |
| Review a PR, merge | `/super-review` | NEVER `gh pr merge` direct — merge gate only |
| Turn Sentry, PostHog, PR problems into tickets | `/super-collect` | DON'T skip the verifier; it hands off to `/to-spec` |
| UI polish | `/ui-refine-loop` (human runs it) | board NEVER runs it |
| Diagram / explainer page | `/visual` | |
| Commit, pull, push this branch | `/git-sync` | NEVER force push or rebase shared history |

| Rule | Value |
|---|---|
| Config | `.claude/super-board/configs/<slug>.json` |
| Isolation | 1 card · 1 worktree · 1 branch |
| Merge | auto for normal changes · money, auth, destructive schema (DROP/TRUNCATE/RENAME) → human · PR > 400 changed lines → human |
| Migrations | additive → robot migrates allowed DBs only · live DB ALWAYS → 🙋 needs you |
| Blocked card | block-template comment · last line `blocked-by:` · 🙋 = needs you |
| Secrets | NEVER read `.env`; key names via `.claude/bin/super-board-env-check.sh` |

## Writing (super-board)

| Thing | Format → `.claude/skills/super-board/references/writing-standard.md` |
|---|---|
| Commit, PR title | `<emoji> [type] scope: subject` + short bullets · ✨ feat 🐛 fix 🔧 chore ♻️ refactor 🧪 test 📝 docs |
| PR body | blocks: status · Problem · Solution · AC + proof · history · Before\|After · Risk — `super-board-pr-body.sh` |
| Ticket | Problem · Context · Fix · AC · Risk · Blocked by → `docs/agents/issue-tracker.md` |
| Comment | `[role] [label] status` · Did · ✅ Done · ❌ Not done · Next · ≤ 8 lines |
| PR author notes | file + critical inline review comments: Purpose · What changed · Why it matters → `.claude/skills/super-board/references/pr-author-notes.md` |

- NEVER chain steps with arrows. One step per line, lettered under Where.
- NEVER link screenshots. Embed a raw URL pinned to a sha.
- DON'T repeat file lists in status comments. DON'T write "Not verified" or "Next" in a PR body.
<!-- super-board:end -->
