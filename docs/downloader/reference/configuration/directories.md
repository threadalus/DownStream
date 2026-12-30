# Directories { #directories }

The `directories` config key is a **dict** mapping directory names to filesystem paths.
downstream honours only the names listed below. A handful are **protected** and you cannot
move them, and downstream silently ignores an override of one. `<data>` is the user data
directory and `<config>` is the user config directory. Package defaults sit under
`downstream/downloader`. Every user-settable path goes through `Path(...).expanduser()`,
so `~` works.

```yaml title="downstream.yaml"
directories:
  downloads: ~/Media/downstream
  temp: /mnt/fast-scratch/downstream-temp
  wvds: ~/.downstream/WVDs
  prds: ~/.downstream/PRDs
```

| Key | Type | Default | Overridable | Purpose |
|-----|------|---------|:-----------:|---------|
| `downloads` | path | `<data>/downloads` | Yes | Default output directory for finished files. `DOWNSTREAM_DOWNLOADS` wins when set. |
| `temp` | path | `<data>/temp` | Yes | Temporary working files during download/decrypt/mux. `DOWNSTREAM_TEMP_DIR` wins when set. |
| `cache` | path | `<data>/cache` | Yes | Generic cache, title cache, and the update-check store. |
| `cookies` | path | `<config>/Cookies` if that folder exists, else `<data>/cookies` | Yes | Per-service cookie files (and VPN cookie files). |
| `logs` | path | `<data>/logs` | Yes | Log files. |
| `exports` | path | `<data>/exports` | Yes | Export JSON files. |
| `wvds` | path | `<config>/WVDs` if that folder exists, else `<data>/WVDs` | Yes | WVD files (Widevine devices, `.wvd`). |
| `prds` | path | `<config>/PRDs` if that folder exists, else `<data>/PRDs` | Yes | PRD files (PlayReady devices, `.prd`). |
| `plugins` | path | `<data>/plugins` | Yes | DRM plugins: zip files or folders (see [DRM plugins](../../guide/drm-and-cdm.md#drm-plugins)). |
| `dcsl` | path | `<data>/DCSL` | Yes | DCSL data. |
| `commands` | path | `downstream/downloader/commands` | Yes | CLI command modules. |
| `services` | list \| path | `[downstream/services]` | Yes | Service search paths and/or remote repo specs (see below). |
| `vaults` | path | `downstream/downloader/vaults` | Yes | Vault backend modules. |
| `fonts` | path | downloader package `fonts` folder | Yes | Font folders used when muxing. |
| `user_configs` | path | user config directory | No protected | User config directory. |
| `data` | path | user data directory | No protected | Base for the data subdirectories above. |
| `core_dir` | path | `downstream/downloader/core` | No protected | Package core. |
| `namespace_dir` | path | `downstream/downloader` | No protected | Downloader package root. |
| `app_dirs` | - | - | No protected | Reserved former directory setting; overrides are ignored. |

!!! note "The `services` directory is special"
    `services` may be a **list**, and each entry can be either a local directory or a
    **repository spec**: a git URL (`https://...`, `ssh://...`, `git@...`, or anything ending in
    `.git`) or `owner/repo` shorthand. downstream clones and updates repo specs automatically,
    and uses plain paths as they are. **List order is priority**: the first source to define a
    service tag wins.

    ```yaml
    directories:
      services:
        - you/your-services                 # cloned from GitHub
        - https://example.com/private.git@stable
        - ~/my-services                      # local, lowest priority
    ```

!!! info "How git-backed service repos are handled"
    downstream's use of git is **read-only on the remote**: it only ever does a shallow
    `clone`, `fetch`, `pull`, and a local `reset`. **downstream never pushes anything**. Your
    existing git credential helper authenticates private repos, and downstream stores no
    tokens of its own. Clones live under `<first-local-services-dir>/_repos/<host>__<owner>__<repo>/`
    or `<data>/services_repos/<host>__<owner>__<repo>/` if no local override is set. After
    the first clone downstream re-pulls **at most once every 24 h**, so it does not touch the
    network on every run.

!!! info "How messages name a service repo"
    An address can hold a password or a token, so logs, errors and the API show only
    `host/owner/repo`, and only when the address is `owner/repo`, `git@host:owner/repo` or an
    `https://`, `http://` or `ssh://` address with exactly an owner and a repo. Any other address,
    such as one with a `?` or a subgroup, shows as `(address hidden)`, and Git's own error is
    hidden with it. An `@branch` with a `/` in it hides the address too.

!!! warning "Automatic and manual refresh behave differently"
    The **automatic** 24 h-TTL refresh that happens during a normal `dl`/`search` run
    **refuses to refresh and exits** (naming the repo) if that clone has
    uncommitted changes to tracked files or unpushed local commits. Untracked files (new
    service folders, `__pycache__`), Python bytecode (`.pyc`, `.pyo`, also when the repo
    commits it) and `.DS_Store` never block it. The **manual**
    `downstream-dl util refresh-services` command instead **hard-resets** the clone to upstream,
    discarding any local edits.

    If Git has forgotten the old upstream commit, DownStream cannot tell it apart from an
    unpushed commit. In each clone, inspect `git status` and `git log '@{u}..HEAD'`.
    Back up the whole clone, including `.git`, before you decide. To recover only one repo,
    move its folder outside the services directories. Reload the configuration or restart
    DownStream. Keep the old folder until you have recovered your work. Manual refresh
    resets **all** configured repos.

    A configuration reload also refreshes a clone that is due, and only moves it **forward**. If
    upstream rewrote its history, so that its newest commit does not descend from the one in the
    clone, downstream keeps the clone as it is and logs a warning, which names the clone by its
    services and commit. Run `refresh-services` to move the clone to the
    current upstream commit. For a tag, the command uses the tag in `directories.services`,
    even if you chose an older tag or the maintainer moved it. If the tag no longer exists
    upstream, DownStream reports the failure and keeps the previous commit.

    Use one branch or tag per repository in `directories.services`. An address with new
    credentials or an optional `.git` suffix still names the same repo. You can also name
    the default branch explicitly alongside an unpinned entry if the clone records that default.
    DownStream skips conflicting entries. If Git cannot check a clone, DownStream warns
    and keeps using the existing copy.

    If DownStream reports a different checkout, move that clone out of `_repos/` or
    `services_repos/`. Reload the configuration or restart DownStream to clone the version
    in `downstream.yaml`. A service refresh alone still uses the server's previous settings.
    Keep the old folder until you have saved your work.

    Set `services_repo_force: true` to make the automatic 24 h refresh behave like
    `refresh-services`. When a refresh is due, the run fetches and hard-resets every clone,
    discarding local edits. If the fetch or reset fails, DownStream keeps using the existing
    copy and waits 24 hours before trying automatically again. You can run
    `downstream-dl util refresh-services` to retry sooner. If Git is missing, the next run
    tries again. Use this setting on unattended hosts where nobody edits the clones by hand.

    ```yaml
    services_repo_force: true
    ```

!!! info "Refresh inside `serve`"
    A running server does not restart to pick up a refresh. Both the periodic refresh
    (`serve.services_refresh_interval`, see [serve](services.md#serve)) and the manual
    `POST /api/maintenance/refresh-services` endpoint hard-reset the clones and then re-import
    only the services that changed. A service with a running or queued download job keeps its
    current code until that job finishes, then swaps; `GET /api/services` marks it with
    `pending_update` in the meantime. If DownStream cannot read a service after the repository
    syncs, it reports the folder error and keeps that service’s previous code running.
    Other changed services in the same repository can still reload. The next refresh retries
    skipped changes even when the repository has no new commits.

!!! warning "Read-only installs and reinstalls"
    If the services directory lives inside the installed package, a reinstall can delete the
    `_repos` clones. They are re-cloned on next use. On **read-only installs** you must
    point `services` at a writable path, or cloning will fail.

## Filenames { #filenames }

The `filenames` config key is a **dict** of templated file/name patterns. downstream uses
each value verbatim (no path processing). It fills in braced fields like `{time}` and
`{service}` at runtime.

| Key | Type | Default | Notes |
|-----|------|---------|-------|
| `log` | str | `"downstream_{name}_{time}.log"` | Written under `directories.logs`. |
| `debug_log` | str | `"downstream_debug_{service}_{time}.jsonl"` | Structured debug log, under `directories.logs`. |
| `config` | str | `"config.yaml"` | Per-service config file, under that service's directory. |
| `root_config` | str | `"downstream.yaml"` | The main config filename itself. |
| `chapters` | str | `"Chapters_{title}_{random}.txt"` | Under `directories.temp`. |
| `subtitle` | str | `"Subtitle_{id}_{language}.srt"` | Under `directories.temp`. |
