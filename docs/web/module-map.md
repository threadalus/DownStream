# Web module map

This map gives verified entry points into the two web monoliths. Each citation names a Python file and a top-level symbol in that file. A citation for a class member names the class and then the member. The test in `tests/web/test_module_map.py` parses every citation and checks it against the file AST. The map carries no line numbers, so moving code does not stale it. Rename a cited symbol and that test fails until this map follows.

Read the sibling table first when you plan new code. Put new work in the module that already owns that concern. Add to a monolith only when no sibling owns the work.

## Sibling modules

| Module | Owns | Start here |
| --- | --- | --- |
| `downstream/web/_arr_http.py` | Warm Sonarr and Radarr connections without shared mutable sessions | `downstream/web/_arr_http.py::request` |
| `downstream/web/artwork.py` | The bounded local artwork file cache served to signed-in pages | `downstream/web/artwork.py::serve` |
| `downstream/web/availability.py` | Multi-service availability probing and per-season winner choice | `downstream/web/availability.py::AvailabilityRefreshPlan` |
| `downstream/web/catalogue.py` | Connection-scoped catalogue snapshots for browsing | `downstream/web/catalogue.py::Shelf` |
| `downstream/web/cdm.py` | Downloader CDM device files and per-service CDM routing | `downstream/web/cdm.py::CdmError` |
| `downstream/web/config_store.py` | The locked config store and its immutable snapshots | `downstream/web/config_store.py::ConfigStore` |
| `downstream/web/cookies.py` | Netscape cookie files and browser JSON cookie imports | `downstream/web/cookies.py::CookieError` |
| `downstream/web/coordinator.py` | Job coordinator state and the background loop supervisor | `downstream/web/coordinator.py::JobCoordinator` |
| `downstream/web/display_services.py` | The shared display-service registry for TV and movies | `downstream/web/display_services.py::DisplayService` |
| `downstream/web/eligibility.py` | Provider eligibility shared by series probing and movie search | `downstream/web/eligibility.py::display_name` |
| `downstream/web/episode_cache.py` | Local Sonarr episode lists used for browsing only | `downstream/web/episode_cache.py::Episodes` |
| `downstream/web/files.py` | Whole-file atomic writes and web redaction re-exports | `downstream/web/files.py::read_json` |
| `downstream/web/i18n.py` | Server-side page translations and plural choice | `downstream/web/i18n.py::catalog` |
| `downstream/web/jobs.py` | The durable job store and queue admission records | `downstream/web/jobs.py::JobError` |
| `downstream/web/live.py` | One repeated reading shared by every open live stream | `downstream/web/live.py::Feed` |
| `downstream/web/movies.py` | Radarr movie search, download choice and import | `downstream/web/movies.py::NotNow` |
| `downstream/web/offsite.py` | Encrypted offsite backup transfer to WebDAV and S3 buckets | `downstream/web/offsite.py::encrypt` |
| `downstream/web/options.py` | Downloader options derived for the web page | `downstream/web/options.py::flag_of` |
| `downstream/web/profiles.py` | Quality profile templates, resolution and ranking | `downstream/web/profiles.py::Decision` |
| `downstream/web/push.py` | Web Push subscriptions and delivery for the installed app | `downstream/web/push.py::Push` |
| `downstream/web/quality.py` | Quality ladders, labels and candidate ranking | `downstream/web/quality.py::norm_codec_name` |
| `downstream/web/radarr.py` | The one Radarr instance client used by the web app | `downstream/web/radarr.py::RadarrProtocolError` |
| `downstream/web/recheck.py` | Coordinator-scoped movie and TV availability schedules | `downstream/web/recheck.py::Runner` |
| `downstream/web/servicecheck.py` | The daily per-service check through the downloader HTTP API | `downstream/web/servicecheck.py::BadReply` |
| `downstream/web/sign_in.py` | Shared sign-in error matching for the scheduler and adapter tests | `downstream/web/sign_in.py::LOGIN` |
| `downstream/web/sonarr.py` | The Sonarr v5 client and its unified library cache | `downstream/web/sonarr.py::sonarr_status` |
| `downstream/web/sonarr_events.py` | Durable Sonarr change signals for the web app | `downstream/web/sonarr_events.py::EventQueue` |
| `downstream/web/sources.py` | Multi-service sources and service priority ranking | `downstream/web/sources.py::normalize_priority_list` |
| `downstream/web/state_db.py` | The SQLite WAL state store under the web app | `downstream/web/state_db.py::StateDB` |
| `downstream/web/tracks.py` | Track normalization and default selection for season pages | `downstream/web/tracks.py::build_season_tracks` |

## `downstream/web/web.py` landmarks

### App creation and route tables

`downstream/web/web.py::build_app` creates the aiohttp application. `downstream/web/web.py::main` is the process entry point. `downstream/web/web.py::UI_ROUTES` holds the page and UI API routes. `downstream/web/web.py::V1_ROUTES` holds the version 1 API routes. `downstream/web/web.py::_build_app_lifecycle` wires startup and cleanup for an explicit coordinator. `downstream/web/web.py::register_background_loops` registers the default background loops on a coordinator.

### Auth, same-origin and security headers

`downstream/web/web.py::same_origin_only` rejects cross-origin writes. `downstream/web/web.py::password_required` gates routes on a signed-in session. `downstream/web/web.py::security_headers` sets response security headers. `downstream/web/web.py::_csp_header` builds the Content-Security-Policy value those headers send.

### Frontend build and asset serving

`downstream/web/web.py::require_frontend_dist` fails fast when the frontend build is missing. `downstream/web/web.py::FrontendBuildMissingError` is that failure. `downstream/web/web.py::_load_dist_bundle` renders the cached page shell. `downstream/web/web.py::index` serves the page at the root route. `downstream/web/web.py::static_file` serves files from the static tree named by `downstream/web/web.py::STATIC`. `downstream/web/web.py::dist_asset` serves built frontend assets. `downstream/web/web.py::page_cache` holds the cached page data those handlers share.

### Live updates over SSE

`downstream/web/web.py::runs_live` is the server-sent events stream for running downloads. `downstream/web/web.py::live_cards` builds the payload that stream pushes. `downstream/web/live.py::Feed` reads it once for all open pages. `downstream/web/web.py::state` returns the page snapshot that clients poll for the rest of the queue. Every state change behind `state` or `runs_live` must invalidate the cache that feeds it in the same change.

### API route groups

`downstream/web/web.py::v1_status` reports version 1 API status. `downstream/web/web.py::start_sync` starts a sync from the HTTP API. `downstream/web/web.py::run_sync_http` runs a sync request to completion. `downstream/web/web.py::v1_downloads` lists version 1 downloads. `downstream/web/web.py::v1_start_download` admits a version 1 download request. `downstream/web/web.py::download` handles the page download request. `downstream/web/web.py::direct_download` handles a direct download request. `downstream/web/web.py::save_config` saves posted settings. `downstream/web/web.py::write_config` writes config through the config store. `downstream/web/web.py::read_config` reads config back. `downstream/web/web.py::public_config` shapes config for the page without secrets.

### Background loops and shutdown

`downstream/web/web.py::_BACKGROUND_LOOPS` names every default background loop and its handler. `downstream/web/web.py::run_automatic_syncs` drives automatic syncs. `downstream/web/web.py::watch_releases` watches for due releases. `downstream/web/web.py::watch_health` runs periodic health checks. `downstream/web/web.py::watch_updates` polls for DownStream releases. `downstream/web/web.py::watch_sonarr_events` consumes Sonarr change events. `downstream/web/web.py::watch_queue` reconciles the queue on the coordinator. `downstream/web/web.py::flush_networks_on_cleanup` flushes pending network lookups during cleanup. `downstream/web/coordinator.py::LoopSupervisor` owns loop start and stop. `downstream/web/coordinator.py::LoopSupervisor.stop` stops every registered loop. `downstream/web/coordinator.py::JobCoordinator.background_lifecycle` wires coordinator startup and cleanup when the app starts and shuts down.

## `downstream/web/sync.py` landmarks

### Coordinator and engine state

`downstream/web/sync.py::COORDINATOR` is the default job coordinator for the process. `downstream/web/sync.py::CONFIG_STORE` is the default config store. `downstream/web/sync.py::ENGINE` is the default downloader engine bridge. `downstream/web/sync.py::DATA` is the resolved data directory. `downstream/web/sync.py::load_settings` reads settings for a sync run. `downstream/web/sync.py::apply_settings` applies settings to the running process.

### Sonarr and engine bridges

`downstream/web/sync.py::sonarr_series` reads series through the Sonarr bridge. `downstream/web/sync.py::all_services` lists every service the sync can use. `downstream/web/sync.py::_sonarr_client` returns the active Sonarr client. `downstream/web/sync.py::sonarr_get` makes a Sonarr GET through the bridge. `downstream/web/radarr.py::radarr_movies` reads movies through the Radarr client the web app owns.

### Queue and EpisodeRun lifecycle

`downstream/web/sync.py::EpisodeRun` tracks one episode run from claim to finish. `downstream/web/sync.py::EpisodeRun.active` marks a run that still owns work. `downstream/web/sync.py::EpisodeRun.finish` ends a run and records its outcome. `downstream/web/sync.py::EpisodeRun.save` persists the run card. `downstream/web/sync.py::JobFailed` reports a failed job to its caller. `downstream/web/sync.py::save_queue` persists the waiting queue. `downstream/web/sync.py::run_episodes` runs the episodes of one job. `downstream/web/sync.py::run_job` runs one queued job.

### Automatic sync, selection and recheck

`downstream/web/sync.py::sync` is the main sync entry point for managed series. `downstream/web/sync.py::automatic_episodes` chooses episodes for automatic download. `downstream/web/sync.py::chosen_episodes` applies user choice to that selection. `downstream/web/sync.py::missing_episodes` finds managed episodes with no usable file. `downstream/web/sync.py::selection_for_series` ranks sources for one series. `downstream/web/sync.py::wanted_automatically` tests whether an episode wants automatic download. `downstream/web/web.py::start_recheck` starts a recheck from the HTTP API. `downstream/web/web.py::watch_rechecks` runs due rechecks in the background.

### State persistence

`downstream/web/sync.py::CONFIG_FILE` names the config file path setting. `downstream/web/sync.py::QUEUE_FILE` names the persisted queue file. `downstream/web/sync.py::JOBS_FILE` names the persisted jobs file. `downstream/web/sync.py::AUTHENTICATION_FILE` names the persisted authentication state file. `downstream/web/state_db.py::StateDB` owns the SQLite store behind the newer state files. `downstream/web/jobs.py::JobStoreError` reports a job store failure to its caller.

## Shared lock and cache boundaries

Hold a lock only to read or change the state that lock guards. Do blocking I/O, network requests and subprocess calls after you release the lock. A call that waits on another service while holding a shared lock stalls every other holder of that lock.

| Lock | Guards |
| --- | --- |
| `downstream/web/web.py::CONFIG_LOCK` | Config writes through the config store |
| `downstream/web/web.py::_json_cache_lock` | `downstream/web/web.py::_json_cache` |
| `downstream/web/web.py::UNIT_SEEN_LOCK` | `downstream/web/web.py::UNIT_SEEN` and `downstream/web/web.py::SECRET_SEEN` |
| `downstream/web/web.py::burst_runs_lock` | `downstream/web/web.py::burst_runs` |
| `downstream/web/web.py::cdm_tests_lock` | CDM test records |
| `downstream/web/web.py::_quality_stamp_lock` | Quality stamp keys |
| `downstream/web/web.py::_DEFERRED_LOCK` | Deferred retry records |
| `downstream/web/web.py::_unwritable_lock` | `downstream/web/web.py::_unwritable_cache` |
| `downstream/web/web.py::_NEWS_LOCK` | News seen file (`downstream/web/web.py::NEWS_FILE`) |
| `downstream/web/web.py::_LOOP_EXECUTORS_LOCK` | Per-loop executor registry (`downstream/web/web.py::_LOOP_EXECUTORS`) |
| `downstream/web/web.py::_DEFAULT_APP_LOCK` | Default process app instance (`downstream/web/web.py::_DEFAULT_APP`) |
| `downstream/web/sync.py::jobs_lock` | Queue membership on the coordinator |
| `downstream/web/coordinator.py::JobCoordinator` | Download capacity reservations (`capacity_lock`) |
| `downstream/web/sync.py::authentication_lock` | Authentication observations and setups |
| `downstream/web/sync.py::authentication_sessions_lock` | Per-session authentication lock table (`downstream/web/sync.py::authentication_session_locks`) |
| `downstream/web/sync.py::_sonarr_series_lock` | Settings snapshot and Sonarr series cache |
| `downstream/web/sync.py::work_claimed_lock` | Active download work folder claims (`downstream/web/sync.py::work_claimed`) |
| `downstream/web/sync.py::title_matches_lock` | Cached title match results (`downstream/web/sync.py::title_matches`) |
| `downstream/web/sync.py::sent_lock` | Sent notification records |
| `downstream/web/sync.py::seen_lock` | Seen release records |
| `downstream/web/sync.py::warned_lock` | Persisted warning records |
| `downstream/web/sync.py::held_lock` | Held release bursts (`downstream/web/sync.py::held_bursts`) |
| `downstream/web/sync.py::IMPORT_LOCK` | Sonarr imports of finished downloads |
| `downstream/web/sync.py::PUBLISH_LOCKS_GUARD` | `downstream/web/sync.py::PUBLISH_LOCKS` |

Pair every cache write with the mutation that changes what the cache serves. Call `downstream/web/web.py::_invalidate_json_cache` when cached JSON goes stale. Call `downstream/web/web.py::clear_sonarr_series_cache` when the Sonarr series cache goes stale. Call `downstream/web/web.py::clear_unwritable_cache` when the unwritable-file cache goes stale. Drop the cached page in `downstream/web/web.py::page_cache` when the page shell changes. A read path that serves a stale cache after a mutation reports old state as current state.
