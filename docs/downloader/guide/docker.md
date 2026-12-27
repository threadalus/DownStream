# Running in Docker

The repository ships a `Dockerfile` and `docker-compose.yml` for the unified DownStream
image (web UI, Sonarr scheduler, and embedded downloader) on port `8788`.

Follow [Deploying DownStream](../../DEPLOYMENT.md) for Compose setup, environment variables,
private `/config` mounts, and health checks.

Standalone `downstream-dl serve` (outside Compose) still defaults to port `8786`. See the
[REST API authentication](../dev/rest-api/authentication.md) guide for that mode.
