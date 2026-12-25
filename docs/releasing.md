# Releasing

Every merge to `main` that people using DownStream would notice becomes a release by itself. You don't start it.

## What happens after a merge

The [Release workflow](../.github/workflows/release.yml) starts each time CI finishes, so it holds no runner while CI runs:

1. When GitHub Actions CI passes on a merge to `main`, it picks the next version from the pull requests merged since the last release.
   If none calls for one, it stops.
2. It writes the version and the release notes to the files, commits them to `main` and tags the commit `vX.Y.Z`.
3. CI runs every test on the tag and publishes `ghcr.io/threadalus/downstream:X.Y.Z`.
4. When that CI passes, the workflow publishes the GitHub Release.

Releases run one at a time. Only the newest commit on `main` is tagged, so merges that land together go out together.
When CI fails or is cancelled, nothing is released.

## How the version is picked

| Pull request title | Next version after 2.3.4 |
| --- | --- |
| Any type with `!`, such as `feat!:` or `fix(web)!:` | 3.0.0 |
| `feat:` | 2.4.0 |
| `fix:`, `perf:`, `revert:` or `Revert "…"` | 2.3.5 |
| Anything else, such as `docs:`, `ci:` or `test:` | No release |

The largest change wins. A pull request whose release notes say `None` doesn't call for a release, unless it is breaking.

## Where the notes come from

Each pull request's `## Release Notes` section goes into the GitHub Release and into `CHANGELOG.md`, which the app shows as What's New.

```markdown
## Release Notes

### Added

- Added a search box to Downloads.

### Fixed

- Fixed the queue disappearing after a restart.
```

- The headings are `### Added`, `### Changed`, `### Fixed`, `### Security` and `### Removed`.
  Text under no heading, or another one, goes where the title's type puts it: `feat` in Added, `fix` in Fixed, anything else in Changed.
- A single `Release note:` line works too.
- Without either, the title is used.
- An entry someone wrote under `[Unreleased]` in `CHANGELOG.md` is kept, and that pull request's own notes are left out.

To see the notes for a version, run `python3 tools/ci/release.py notes X.Y.Z`.

## Choose the version yourself

Set the version in a pull request: change it in every file that `STAMPS` lists in [`tools/ci/release.py`](../tools/ci/release.py), and move `[Unreleased]` to a section for it in `CHANGELOG.md`.
When it merges, the workflow sees a version without a tag and releases it as it is.

## When a release stops

| Stopped at | Do this |
| --- | --- |
| CI on the merge | Fix `main`. The next merge releases both. If the failure was a fluke, rerun the failed job in GitHub Actions. The release starts again when CI passes. |
| Pushing the commit and tag | Check the deploy key below, then choose **Re-run failed jobs** on the Release run. |
| CI on the tag | The tag exists without a release. Rerun the failed job in GitHub Actions, and publishing starts when CI passes. If the code is at fault, fix it: the next merge releases a newer version. |
| Publishing the GitHub Release | Choose **Re-run failed jobs** on the Release run. |

You can also run the workflow by hand from **Actions › Release**.
It releases nothing if there is nothing new, or if CI on `main` has not finished.

## The deploy key

The workflow pushes with `RELEASE_DEPLOY_KEY`, a write deploy key stored in the `release` environment, which only `main` can use.
Pushes with `GITHUB_TOKEN` cannot bypass the `main` ruleset and do not trigger GitHub Actions workflows on the new release tag; pushing with the deploy key does both.

To replace it:

```sh
ssh-keygen -t ed25519 -N "" -C "DownStream release" -f release-key
gh repo deploy-key add release-key.pub --allow-write --title "Release push"
gh secret set RELEASE_DEPLOY_KEY --env release < release-key
rm release-key release-key.pub
```

Then delete the old key under **Settings › Deploy keys**.
GitHub also removes a key added this way if you sign the GitHub CLI out of your account, so replace it then too.
