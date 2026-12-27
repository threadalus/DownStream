# Error message audit

Issue #151 audited every backend module and browser script that can produce or display an error.
The inventory unit is a function or shared display sink, not a file.
Sites with the same verdict and reason share a row only when every function is named in that row.

## Backend

| Site | Verdict | Reason |
| --- | --- | --- |
| `files.py:no_credentials` | Restructured | The public-message boundary masks URL credentials, sensitive query values, authorization and API-key headers, and cookies. |
| `errors.py:build_error_response` | Restructured | Downloader REST errors keep a credential-redacted message and support `ref`; non-`EngineError` exceptions become a structured JSON failure. |
| `errors.py:EngineError`, `sync_adapter.py:SyncEngine`, `web.py:_engine_for_backend_async` | Restructured | Engine and UI HTTP boundaries identify DownStream or the streaming service, keep safe detail via `no_credentials()`, and map failures to `HTTPBadGateway` or typed codes. |
| `sync.py:send_to` | Restructured | Notification transport failures keep safe delivery detail; unknown internals point to the log instead of reaching the person. |
| `sync.py:inbox_add` | Restructured | Every persisted inbox title and body passes through the credential redactor. |
| `sync.py:notify_series`, `notify`, `send_held`, `deliver` | Restructured | Every immediate, quiet-hours, local-push, and external notification path receives redacted content before storage or delivery. |
| `sync.py:trace`, `EpisodeRun.say` | Restructured | Every text line written to Activity output is redacted before display and persistence. |
| `sync.py:job_cause` | Restructured | A failed worker's Python traceback is reduced to its final provider reason before it reaches Activity, history, or notifications. |
| `sync.py:EpisodeRun.finish` | Restructured | Attempt-card cause and detail are redacted before history persistence. |
| `sync.py:tell_failure`, `run_episodes`, `finishing_loop` | Restructured | Expected and unexpected download/import exceptions converge on the audited output, history, and notification sinks. |
| `push.py:Push.send` | Restructured | Push-service status and safe detail remain visible; HTML and unexpected internals become an actionable message while safe detail stays in the log. |
| `web.py:service_options`, `series_search`, `suggest` | Restructured | Service discovery and search exceptions are redacted before their HTTP response. |
| `web.py:downloader_health`, `health_check` | Restructured | Downloader health-card errors are redacted before JSON serialization and notification reuse. |
| `web.py:state` | Restructured | The page-state response redacts an unavailable DownStream server's exception before JSON serialization. |
| `web.py:cdm_details` | Restructured | CDM detail failures retain the actionable compatibility message or a redacted DownStream reason. |
| `web.py:restart_downstream` | Restructured | Restart failures keep safe server detail and identify DownStream as the failing party. |
| `web.py:list_cookies`, `save_cookies`, `delete_cookies` | Restructured | Cookie-file errors are redacted while preserving the file or requested operation. |
| `web.py:cdm_test`, `cdm_reprovision`, `list_cdm`, `cdm_action` | Restructured | CDM endpoint failures are redacted while retaining the device operation and upstream reason. |
| `web.py:send_offsite` | Restructured | Backup errors are redacted before JSON persistence and notification delivery. |
| `web.py:downstream_yaml`, `allow_proxies` | Restructured | Configuration errors are redacted while retaining the invalid file or proxy action. |
| `web.py:downstream_maintenance`, `cancel_job`, `stop_run`, `stop_job`, `answer_run` | Restructured | Runtime-control failures are redacted while retaining the requested action and DownStream reason. |
| `web.py:probe_series`, `probe` | Restructured | Availability-probe failures are redacted before page JSON and keep the affected series or season context. |
| `web.py:leftover_action`, `push_subscribe` | Restructured | Waiting-download and push-subscription errors are redacted while retaining the requested action. |
| `web.py:setup_restore`, `test_sonarr`, `test_downstream`, `setup` | Restructured | Setup checks identify Sonarr or DownStream, keep safe connection detail, and point back to the supplied settings. |
| `web.py:real_url`, `real_options`, `check_options`, `check_service`, `check_season_pages`, `check_programme_map`, `check_fallback`, `check_ladders`, `check_ladder_name`, `check_backends`, `check_library`, `check_urls`, `check_quiet`, `check_numbering`, `check_audio_accept`, `check_prefer`, `check_proxy_auth`, `check_offsite`, `check_settings`, `json_object`, `limit_of`, `video_override`, `local_dirs`, `terminal`, `same_origin_only`, `room_for_one_more` | Kept | Each request-boundary validator names the rejected setting, value, path, origin, or capacity rule and states the accepted form without exposing stored values. |
| `web.py:save_config`, `hide_series`, `set_language`, `change_password`, `reauth`, `password_required` | Kept | Configuration and account failures identify the operation or missing current password while keeping submitted and stored credentials out of the response. |
| `web.py:setup_found`, `setup_backups`, `login` | Kept | Setup and login failures identify the required authentication or setup state without returning the supplied password. |
| `web.py:backup_data`, `saved_backup` | Kept | Backup validation identifies a wrong password, passphrase requirement, or missing backup so the browser can focus the correct control without returning private backup content. |
| `web.py:test_notification`, `sonarr_health`, `push_test`, `cdm_refusal`, `cdm_state` | Restructured | Notification, Sonarr, push, and CDM status failures retain safe actionable state while upstream exceptions pass through the audited redaction boundary. |
| `web.py:downstream_log`, `unqueue`, `pause_job`, `requeue`, `delete_run`, `clear_runs`, `start_sync`, `download`, `upgrades_action`, `run_diagnostic`, `recent_failures` | Kept | Runtime and job-control failures identify the requested action and current state; shared backend failures are already redacted before these routes expose them. |
| `web.py:specs_of`, `confirm_audio`, `schedule`, `calendar`, `networks`, `episodes`, `library_browse`, `missing`, `episode_ids_of` | Kept | Schedule, Sonarr, catalogue, library, and episode failures name the requested resource or invalid input and give the corrective action. |
| `web.py:v1_download`, `v1_status`, `v1_start_download`, `v1_stop` | Kept | Legacy API failures use the same validated download state and safe error fields as the current routes. |
| `cdm.py:regular`, `describe`, `choose`, `remote_save`, `remote_delete`, `add`, `delete` | Kept | Each validation error names the device, configuration rule, or file and says what must change. |
| `cookies.py:check_name`, `parse`, `from_json`, `normalise`, `path_for`, `save`, `delete` | Kept | Each validation error names the cookie file or service/profile input and gives the corrective action. |
| `offsite.py:decrypt`, `webdav_put`, `s3_put`, `send` | Kept | WebDAV, S3, encryption, and configuration errors identify the remote system and required correction without exposing stored credentials. |
| `options.py:convert`, `from_dl_config`, `to_params` | Kept | Parser failures identify the option, rejected value, and expected type. |

## Browser

The shipped web UI is React in `frontend/src/`. Pre-React scripts (`core.js`, `setup.js`, per-screen `*.js`) are removed; this table names the current client boundary only.

| Site | Verdict | Reason |
| --- | --- | --- |
| `http.ts:createHttpClient` / `execute` | Restructured | Connection failures become `HttpError` with `NO_ANSWER_MESSAGE`; HTTP errors use the server's plain-text `text=` body or the status line; bad JSON becomes `UNREADABLE_ANSWER_MESSAGE`. |
| `http.ts:extractTextError` | Restructured | Uses `text/plain` bodies when present; otherwise exposes HTTP status without treating HTML as message text. |
| Route and screen handlers | Kept | TanStack Query and screen code show the `HttpError` message beside the control that failed; rules live in [Error messages](../error-messages.md). |

## Regression coverage

Failure text is English only. [Error messages](../error-messages.md) is the rule for that text.
Regression tests cover provider and server attribution, safe HTTP detail, credential redaction, empty and HTML responses, persisted attempt failures, and push failures.
