"""Static and unit checks for Phase 5 container packaging artifacts (#58)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest
import yaml

from tools.ci import verify_container_runtime as vcr
from tools.ci.runtime_assets import verify_runtime_assets

ROOT = Path(__file__).resolve().parents[1]


def test_dockerfile_pins_sha256_media_tools_non_root_and_healthcheck() -> None:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"FROM node:26\.14\.0-trixie-slim@sha256:([0-9a-f]{64}) AS frontend-builder", text) is not None, (
        "Missing pinned node:26.14.0-trixie-slim@sha256 digest for stage frontend-builder"
    )
    assert "COPY pyproject.toml uv.lock hatch_build.py" in text
    assert "COPY --from=frontend-builder /src/downstream/web/dist ./downstream/web/dist" in text
    for stage in ("media-tools", "builder", "runtime"):
        match = re.search(rf"FROM python:3\.13-slim-trixie@sha256:([0-9a-f]{{64}}) AS {stage}", text)
        assert match is not None, f"Missing pinned python:3.13-slim-trixie@sha256 digest for stage {stage}"
    # Pinned uv digest + SHA-256 checksums for all four media binaries.
    assert "ghcr.io/astral-sh/uv:0.13.12@sha256:" in text
    for arg in ("SHAKA_SHA256=", "DOVI_SHA256=", "HDR10PLUS_SHA256=", "BENTO4_SHA256="):
        match = re.search(rf"{arg}([0-9a-f]{{64}})", text)
        assert match is not None, f"Missing 64-hex SHA-256 pin for {arg}"
    assert "sha256sum -c -" in text
    # Runtime packages required for media processing, remote service repos, PID 1 reaping, and Melbourne tzdata.
    for pkg in ("ca-certificates", "ffmpeg", "git", "libmediainfo0v5", "mkvtoolnix", "tini", "tzdata"):
        assert pkg in text, f"Missing runtime apt package {pkg}"
    # Non-root user, read-only friendly bytecode env, healthcheck, and tini PID 1 entrypoint.
    assert "UV_PYTHON_PREFERENCE=only-system" in text
    assert "DOWNSTREAM_DOWNLOADS=/downloads" in text
    assert "USER 1000:1000" in text
    assert "PYTHONDONTWRITEBYTECODE=1" in text
    assert "TZ=Australia/Melbourne" in text
    assert "HEALTHCHECK" in text and "/health" in text
    assert 'ENTRYPOINT ["/usr/bin/tini", "-s", "--", "downstream"]' in text
    # Keep per-commit metadata after expensive runtime layers so BuildKit cache hits stay valid across commits.
    runtime_active = "\n".join(
        line
        for line in text.split("AS runtime", 1)[1].splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )
    assert runtime_active.index("ARG APT_CACHE_EPOCH") < runtime_active.index("apt-get install")
    assert "${APT_CACHE_EPOCH}" in runtime_active.split("apt-get install", 1)[0]
    assert runtime_active.index("apt-get install") < runtime_active.index("ARG SOURCE_REVISION")
    assert runtime_active.index("COPY --from=media-tools") < runtime_active.index("ARG SOURCE_REVISION")
    assert runtime_active.index("COPY --from=builder") < runtime_active.index("ARG SOURCE_REVISION")


def test_dockerignore_uses_allowlist_and_excludes_secrets_and_cdms() -> None:
    lines = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines[0] == "*", ".dockerignore must be allowlist-first starting with '*'"
    for allowed in (
        "!pyproject.toml",
        "!uv.lock",
        "!hatch_build.py",
        "!frontend/",
        "!frontend/**",
        "!downstream/",
        "!downstream/**",
        "!CHANGELOG.md",
    ):
        assert allowed in lines, f"Missing allowlist entry {allowed}"
    allow_all_idx = max(i for i, line in enumerate(lines) if line in ("!downstream/**", "!frontend/**"))
    for denied in (
        "frontend/node_modules/",
        "downstream/web/dist/",
        "**/*.wvd",
        "**/*.prd",
        "**/*.env",
        "**/*.pem",
        "**/*.key",
        "**/Cookies/",
        "**/downstream.yaml",
    ):
        assert denied in lines, f"Missing secret/private exclusion {denied}"
        assert lines.index(denied) > allow_all_idx, (
            f"Secret/private exclusion {denied!r} must appear AFTER '!downstream/**' and '!frontend/**' in .dockerignore"
        )


def test_compose_and_env_example_have_no_secrets_or_private_ips() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    svc = compose["services"]["downstream"]
    assert svc["image"] == "ghcr.io/threadalus/downstream:latest"
    assert svc["user"] == "${PUID:-1000}:${PGID:-1000}"
    assert svc["init"] is True
    assert svc["read_only"] is True
    tmpfs_entries = [str(entry) for entry in (svc.get("tmpfs") or [])]
    tmp_mounts = [entry for entry in tmpfs_entries if entry == "/tmp" or entry.startswith("/tmp:")]
    assert tmp_mounts, "docker-compose.yml must mount /tmp as tmpfs"
    tmp_opts = set(tmp_mounts[0].split(":", 1)[1].split(",")) if ":" in tmp_mounts[0] else set()
    assert {"noexec", "nosuid"}.issubset(tmp_opts), f"/tmp tmpfs mount must include noexec,nosuid (got {tmp_mounts[0]})"
    assert svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in (svc.get("security_opt") or [])
    log_opts = (svc.get("logging") or {}).get("options") or {}
    assert log_opts.get("max-size") and log_opts.get("max-file")
    assert svc["ports"] == ["${BIND_HOST:-127.0.0.1}:${PORT:-8788}:8788"], "Compose port must bind loopback by default"
    env_map = svc["environment"]
    assert env_map["HOME"] == "/data"
    assert env_map["DOWNSTREAM_CONFIG_DIR"] == "/config"
    assert env_map["DOWNSTREAM_DATA_DIR"] == "/data"
    assert env_map["DOWNSTREAM_DOWNLOADS"] == "/downloads"
    assert env_map["DOWNLOADS"] == "/downloads"

    for fname in ("docker-compose.yml", ".env.example", "Dockerfile", "docs/DEPLOYMENT.md"):
        content = (ROOT / fname).read_text(encoding="utf-8")
        assert not vcr.PRIVATE_IP_RE.search(content), f"Private IP found in {fname}"

    env_lines = [
        line.strip()
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    env_dict = dict(line.split("=", 1) for line in env_lines)
    assert env_dict["SONARR_API_KEY"] == ""
    assert env_dict["SETUP_TOKEN"] == ""


def test_verify_container_runtime_expected_services_match_wheel_manifest() -> None:
    from tools.ci import check_wheel_manifest, constants, verify_wheel_runtime

    disk_services = {
        p.name for p in (ROOT / "downstream" / "services").iterdir() if p.is_dir() and not p.name.startswith("_")
    }
    assert vcr.EXPECTED_SERVICES is constants.EXPECTED_SERVICES
    assert check_wheel_manifest.EXPECTED_SERVICES is constants.EXPECTED_SERVICES
    assert verify_wheel_runtime.EXPECTED_SERVICES is constants.EXPECTED_SERVICES
    assert set(constants.EXPECTED_SERVICES) == disk_services
    assert len(constants.EXPECTED_SERVICES) == 14


@pytest.mark.parametrize("artifact", ["wheel", "container"])
def test_runtime_verifiers_import_standalone(tmp_path, artifact):
    script = ROOT / "tools" / "ci" / f"verify_{artifact}_runtime.py"
    result = subprocess.run(
        [sys.executable, "-E", "-S", str(script), "--help"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert script.name in result.stdout


@pytest.fixture
def vite_responses():
    return {
        "http://localhost/": (
            200,
            b'DownStream<script type="module" src="/assets/index-ab.js"></script>'
            b'<link rel="stylesheet" crossorigin href="/assets/index-cd.css">',
        ),
        "http://localhost/assets/index-ab.js": (200, b"j" * 501),
        "http://localhost/assets/index-cd.css": (200, b"c" * 101),
        "http://localhost/assets/stale-nonexistent.js": (404, b""),
    }


@pytest.mark.parametrize("artifact", ["wheel", "container"])
@pytest.mark.parametrize("stale_code", [404, 200, 500])
def test_runtime_assets_require_stale_404(vite_responses, artifact, stale_code):
    calls = []

    def get(url):
        calls.append(url)
        if url.endswith("stale-nonexistent.js"):
            if artifact == "wheel" and stale_code >= 400:
                raise urllib.error.HTTPError(url, stale_code, "error", {}, None)
            return stale_code, b""
        return vite_responses[url]

    if stale_code == 404:
        verify_runtime_assets("http://localhost", get, artifact=artifact)
    else:
        with pytest.raises(AssertionError, match=f"Expected 404 .*{stale_code}"):
            verify_runtime_assets("http://localhost", get, artifact=artifact)
    assert calls == list(vite_responses)


@pytest.mark.parametrize(
    ("path", "code", "body", "message"),
    [
        ("/", 200, b"Sign in", "Unexpected"),
        ("/", 200, b"DownStream", "Missing Vite entry script"),
        ("/", 200, b'DownStream<script src="/assets/app.js"></script>', "Missing Vite entry stylesheet"),
        ("/assets/index-ab.js", 200, b"j" * 500, "index-ab.js"),
        ("/assets/index-cd.css", 200, b"c" * 100, "index-cd.css"),
        ("/assets/index-ab.js", 404, b"j" * 501, "HTTP 404"),
        ("/assets/index-cd.css", 500, b"c" * 101, "HTTP 500"),
    ],
)
def test_runtime_assets_reject_missing_or_invalid_bundle(vite_responses, path, code, body, message):
    vite_responses["http://localhost" + path] = (code, body)
    with pytest.raises(AssertionError, match=message):
        verify_runtime_assets("http://localhost", vite_responses.__getitem__, artifact="container")


def test_verify_wheel_runtime_terminate_process_tree_posix_and_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    import signal

    from tools.ci import verify_wheel_runtime as vwr

    # POSIX clean-exit path: SIGTERM followed by SIGKILL to the process group so descendants cannot outlive parent.
    posix_signals: list[tuple[int, int]] = []

    class FakePosixCleanProc:
        pid = 4321
        exited = False

        def poll(self) -> int | None:
            return 0 if self.exited else None

        def wait(self, timeout: float | None = None) -> int:
            self.exited = True
            return 0

    monkeypatch.setattr(vwr.os, "name", "posix")
    monkeypatch.setattr(vwr.os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(vwr.os, "killpg", lambda pgid, sig: posix_signals.append((pgid, sig)), raising=False)
    vwr.terminate_process_tree(FakePosixCleanProc())  # type: ignore[arg-type]
    assert posix_signals == [(4321, signal.SIGTERM), (4321, signal.SIGKILL)]

    # POSIX timeout path: SIGTERM times out -> SIGKILL + final wait.
    posix_signals.clear()
    waits: list[float] = []

    class FakePosixTimeoutProc:
        pid = 4322

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            waits.append(timeout or 0)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired(["downstream"], timeout or 0)
            return 0

    vwr.terminate_process_tree(FakePosixTimeoutProc())  # type: ignore[arg-type]
    assert posix_signals == [(4322, signal.SIGTERM), (4322, signal.SIGKILL)]
    assert waits == [10, 5]

    # POSIX already-exited parent: still sends SIGKILL to proc.pid group so surviving descendants die.
    posix_signals.clear()

    class FakePosixExitedParent:
        pid = 4323

        def poll(self) -> int:
            return 0

    monkeypatch.setattr(vwr.os, "getpgid", lambda _pid: (_ for _ in ()).throw(ProcessLookupError()), raising=False)
    vwr.terminate_process_tree(FakePosixExitedParent())  # type: ignore[arg-type]
    assert posix_signals == [(4323, signal.SIGKILL)]

    # Windows clean-exit path: taskkill /T runs while parent is alive so descendants are terminated too.
    win_clean_events: list[object] = []

    class FakeWinCleanProc:
        pid = 9875

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            win_clean_events.append(("wait", timeout))
            return 0

    monkeypatch.setattr(vwr.os, "name", "nt")
    monkeypatch.setattr(
        vwr.subprocess,
        "run",
        lambda cmd, **_kw: (win_clean_events.append(cmd), subprocess.CompletedProcess(cmd, 0))[1],
    )
    vwr.terminate_process_tree(FakeWinCleanProc())  # type: ignore[arg-type]
    assert win_clean_events == [["taskkill", "/T", "/PID", "9875"], ("wait", 10)]

    # Windows timeout path: taskkill /T times out -> escalates to taskkill /F /T + kill().
    win_events: list[object] = []

    class FakeWinTimeoutProc:
        pid = 9876

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            win_events.append("kill")

        def wait(self, timeout: float | None = None) -> int:
            win_events.append(("wait", timeout))
            if win_events.count(("wait", 10)) == 1 and "kill" not in win_events:
                raise subprocess.TimeoutExpired(["downstream"], timeout or 0)
            return 0

    monkeypatch.setattr(
        vwr.subprocess,
        "run",
        lambda cmd, **_kw: (win_events.append(cmd), subprocess.CompletedProcess(cmd, 0))[1],
    )
    vwr.terminate_process_tree(FakeWinTimeoutProc())  # type: ignore[arg-type]
    assert win_events == [
        ["taskkill", "/T", "/PID", "9876"],
        ("wait", 10),
        ["taskkill", "/F", "/T", "/PID", "9876"],
        "kill",
        ("wait", 5),
    ]


def test_dev_scripts_reference_current_paths_and_keep_offline_mode_offline() -> None:
    import scripts.fetch_manifest_corpus as corpus

    assert corpus.OUT == ROOT / "tests" / "downloader" / "fixtures" / "manifests"
    assert corpus.OUT.is_dir()

    for name in ("bench_suite.sh", "bench_suite.ps1"):
        text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "tests/downloader/test_downloader_leaks.py" in text
        assert "tests/test_downloader_leaks.py" not in text
        assert "npx --yes fast-cli" not in text
        assert "skipped in offline mode" in text
        assert "--offline" in text


def test_ci_only_the_publish_job_has_packages_write() -> None:
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert ci["permissions"] == {"contents": "read"}
    jobs = ci["jobs"]
    smoke_job = jobs["docker-build-and-smoke"]
    assert smoke_job["permissions"] == {"contents": "read"}

    publish_job = jobs["docker-publish"]
    assert publish_job["permissions"] == {"contents": "read", "packages": "write"}
    assert publish_job["concurrency"] == {
        "group": "ghcr-publish-${{ github.ref }}",
        "cancel-in-progress": False,
    }
    assert publish_job["needs"] == ["lint-and-security", "test-unit", "test-playwright"]
    assert "github.event_name == 'push'" in publish_job["if"]
    assert "github.ref == 'refs/heads/main'" in publish_job["if"]
    assert "startsWith(github.ref, 'refs/tags/v')" in publish_job["if"]
    assert "!contains(needs.*.result, 'failure')" in publish_job["if"]
    assert "!contains(needs.*.result, 'cancelled')" in publish_job["if"]

    publish_steps = json.dumps(publish_job["steps"])
    assert "docker/login-action" in publish_steps
    assert "secrets.GITHUB_TOKEN" in publish_steps
    for gate_job in ("lint-and-security", "docker-publish"):
        validate = next(
            (s for s in jobs[gate_job]["steps"] if "git merge-base --is-ancestor" in str(s.get("run", ""))),
            None,
        )
        assert validate is not None, f"{gate_job} missing release-tag validation step"
        assert validate["if"] == "startsWith(github.ref, 'refs/tags/v')"
        gate_script = validate["run"]
        assert 'if ! [[ "${version}" =~ ${semver_re} ]] || (( ${#version} > 128 )); then' in gate_script
        assert 'if ! git merge-base --is-ancestor "${GITHUB_SHA}" refs/remotes/origin/main; then' in gate_script
        assert gate_script.count("exit 1") >= 2

    for name, job in jobs.items():
        checkout = next((s for s in job["steps"] if "actions/checkout" in str(s.get("uses", ""))), None)
        assert checkout is not None, f"{name} missing checkout step"
        assert (checkout.get("with") or {}).get("persist-credentials") is False, (
            f"{name} checkout must set persist-credentials: false"
        )
        if name != "docker-publish":
            assert "packages" not in (job.get("permissions") or {}), f"{name} must not grant packages permission"
            assert "docker/login-action" not in json.dumps(job), f"{name} must not log in to GHCR"


def test_private_ip_regex_controls() -> None:
    for private in ("10.0.0.1", "192.168.1.1", "172.16.0.1", "172.31.255.255"):
        assert vcr.PRIVATE_IP_RE.search(f"http://{private}:8788"), f"Expected match for {private}"
    for public in ("172.15.0.1", "172.32.0.1", "8.8.8.8", "127.0.0.1"):
        assert not vcr.PRIVATE_IP_RE.search(f"http://{public}:8788"), f"Unexpected match for {public}"


def _valid_image_inspect() -> dict:
    return {
        "Id": "sha256:0123456789abcdef",
        "Os": "linux",
        "Architecture": "amd64",
        "Config": {
            "User": "1000:1000",
            "Healthcheck": {"Test": ["CMD-SHELL", "python -c 'pass'"]},
            "Env": ["HOME=/data", "TZ=Australia/Melbourne"],
        },
    }


def test_inspect_image_metadata_accepts_valid_image(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = [_valid_image_inspect()]
    monkeypatch.setattr(
        vcr,
        "_run_docker",
        lambda _args, **_kw: subprocess.CompletedProcess(["docker"], 0, stdout=json.dumps(payload), stderr=""),
    )
    info = vcr.inspect_image_metadata("downstream-ci:smoke")
    assert info["Architecture"] == "amd64"


@pytest.mark.parametrize(
    ("mutate", "expected_fragment"),
    [
        (lambda info: info.__setitem__("Os", "windows"), "Expected linux OS"),
        (lambda info: info.__setitem__("Architecture", "arm64"), "Expected amd64 architecture"),
        (lambda info: info["Config"].__setitem__("User", "0:0"), "Expected non-root default USER"),
        (lambda info: info["Config"].__setitem__("User", "root"), "Expected non-root default USER"),
        (lambda info: info["Config"].__setitem__("User", ""), "Expected non-root default USER"),
        (lambda info: info["Config"].pop("Healthcheck"), "Missing HEALTHCHECK"),
        (
            lambda info: info["Config"]["Env"].append("SONARR_API_KEY=leaked-key"),
            "Secret env var SONARR_API_KEY",
        ),
        (
            lambda info: info["Config"]["Env"].append("SETUP_TOKEN=leaked-token"),
            "Secret env var SETUP_TOKEN",
        ),
        (
            lambda info: info["Config"]["Env"].append("DOWNSTREAM_DL_API_KEY=leaked-secret"),
            "Secret env var DOWNSTREAM_DL_API_KEY",
        ),
        (
            lambda info: info["Config"]["Env"].append("SONARR_URL=http://192.168.1.50:8989"),
            "Private IP address leaked",
        ),
    ],
)
def test_inspect_image_metadata_rejects_invalid_images(
    monkeypatch: pytest.MonkeyPatch, mutate, expected_fragment: str
) -> None:
    info = _valid_image_inspect()
    mutate(info)
    monkeypatch.setattr(
        vcr,
        "_run_docker",
        lambda _args, **_kw: subprocess.CompletedProcess(["docker"], 0, stdout=json.dumps([info]), stderr=""),
    )
    with pytest.raises(AssertionError, match=expected_fragment):
        vcr.inspect_image_metadata("downstream-ci:smoke")
