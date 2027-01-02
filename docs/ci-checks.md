# CI checks

GitHub Actions runs every test and publishes every image from [`.github/workflows/ci.yml`](../.github/workflows/ci.yml), and cuts releases from [`.github/workflows/release.yml`](../.github/workflows/release.yml) ([Releasing](releasing.md)).

## What runs when

| Job | Pull request | `main` | `v*` tag |
| --- | --- | --- | --- |
| `changes` | Plans affected browser, wheel, and image jobs | Marks push outputs | Schedules all 6 Playwright shards |
| `lint-and-security` | Yes (Ruff, mypy, Bandit, Gitleaks in parallel) | Yes, with the route and backup secret tests | Yes, with the route and backup secret tests |
| `frontend` | Yes (ESLint, types, tests and build) | Yes | Yes |
| `test-unit` (7 parallel shards) | Yes. The 3 downloader shards stop early when only `frontend/` and `tests/web/` change | No | Yes |
| `test-playwright` (1–6 parallel shards) | Changed screens, sharded across 1–4 runners | No | Full suite across 6 runners |
| `docker-build-and-smoke` | In parallel when the image changes | No | No |
| `docker-publish` | No | Publishes `sha-<commit>`, and `latest` unless it is already at a newer commit | Publishes the version and `sha-<commit>` |

Jobs whose trigger condition is false are skipped on that run.

`lint-and-security` runs Ruff, mypy, Bandit, Gitleaks and a search for names DownStream no longer uses.
It also builds and checks the wheel, on a pull request only when the wheel changes.

`python3 tools/ci/check_local.py --list` prints the browser tests that your branch will run.
When the plan includes navigation or the full suite, shard 1 also runs the narrow Global Search test in WebKit.
Both browsers check complete and incomplete results at 320, 375 and 390 pixels. The other tests run in Chromium.

To repeat the narrow check after building the frontend, run these commands from the repository root.

```sh
uv run --group test playwright install --with-deps chromium webkit
uv run --group test pytest -c pyproject.toml -p no:asyncio -p no:aiohttp \
  -o "pythonpath=. tests/web/beta" --browser chromium --browser webkit \
  tests/web/beta/test_beta_navigation.py::test_global_search_keeps_controls_inside_narrow_dialog
```

## Checks on a pull request

| Check | From |
| --- | --- |
| `lint-and-security`, `frontend`, `test-unit`, `test-playwright`, `docker-build-and-smoke`, `docker-publish` | Jobs in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) |
| `Kody Code Review` | A GitHub App that reviews the change |
| `Sourcery review` | A GitHub App that reviews the change, with [SOURCERY.md](../SOURCERY.md) |

## Factory branches on TanStack Source

The [TanStack Source](https://source.tanstack.com/@threadalus/DownStream) factory opens its fixes from `factory/issue-*` branches, which GitHub Actions doesn't see.
[`.source/workflows/factory.ts`](../.source/workflows/factory.ts) runs the frontend checks, Ruff, mypy, Bandit and the unit tests on each push to one.
Browser tests, the wheel and the image run on GitHub once the pull request opens there with `src github-sync open <number>`.

To start it by hand, run `src workflow run factory --ref factory/issue-<number>`.
A branch made before the workflow reached `main` needs `src pr update-branch <number>` first.

## Settings outside Git

- **GitHub Packages (GHCR):** `docker-publish` signs in with the workflow's built-in `GITHUB_TOKEN`, and only `docker-publish` grants `packages: write`.
- **GitHub ruleset `main`:** changes need a pull request with every review thread resolved, and nobody can delete or force-push `main`.
  It doesn't require any check to pass before a merge.
  Deploy keys bypass it. Otherwise it would block the release commit.
- **Source branch rule `main`:** asks for the same pull request and resolved threads as the GitHub ruleset.
- **GitHub environment `release`:** holds `RELEASE_DEPLOY_KEY`, and only `main` can use it.

## Rename a job

The Release workflow waits for `docker-publish` in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).
If you rename that job or workflow file, change [`.github/workflows/release.yml`](../.github/workflows/release.yml) in the same pull request. `tests/web/test_release.py` fails if they differ.
