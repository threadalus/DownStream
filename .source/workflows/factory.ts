import { defineWorkflow, manual, push, setup } from '@tanstack-source/ci'

// Tests the branches the Source factory opens pull requests from, which GitHub Actions never sees.
// GitHub Actions still runs every check once the pull request opens there. See docs/ci-checks.md.

const python = ['pypi.org', 'files.pythonhosted.org', 'github.com', 'release-assets.githubusercontent.com']
const node = ['nodejs.org', 'registry.npmjs.org']

const uv = {
  name: 'Install uv and sync Python packages',
  run: `curl -fsSLo /tmp/uv.whl https://files.pythonhosted.org/packages/a7/96/b45e5b4fe983d24d331b0466184ac7047d2498e666731606322408f5cf09/uv-0.13.12-py3-none-manylinux2014_x86_64.manylinux_2_17_x86_64.whl
echo "b474962e22ab0a1ee00921698763df427e944c166e27b0699c7f87db4dc80f7a  /tmp/uv.whl" | sha256sum -c -
mkdir -p "$HOME/.local/bin"
unzip -qjo /tmp/uv.whl 'uv-*.data/scripts/uv' -d "$HOME/.local/bin"
chmod +x "$HOME/.local/bin/uv"
"$HOME/.local/bin/uv" sync --locked --python 3.13`,
}
const pnpm = {
  name: 'Install pnpm and frontend packages',
  run: `npm install --silent --global --prefix "$HOME/.local" pnpm@12.29.0
export PATH="$HOME/.local/bin:$PATH"
pnpm --dir frontend install --frozen-lockfile`,
}
// Source sets FORCE_COLOR, which puts escape codes in the output the tests compare.
const path = 'unset FORCE_COLOR\nexport PATH="$HOME/.local/bin:$PATH"\n'
// The container's first process doesn't reap orphans, so Tini does. Some tests wait for a killed tool to go.
const tini = {
  name: 'Install Tini',
  run: `curl -fsSL -o "$HOME/.local/bin/tini" https://github.com/krallin/tini/releases/download/v0.19.0/tini-amd64
echo "93dcc18adc78c65a028a84799ecf8ad40c936fdfc5f2a57b1acda5a8117fa82c  $HOME/.local/bin/tini" | sha256sum -c -
chmod +x "$HOME/.local/bin/tini"`,
}
const env = { TZ: 'Australia/Melbourne', UV_NO_SYNC: '1' }

export default defineWorkflow('factory', {
  on: [push({ branches: ['factory/issue-*'] }), manual()],
})
  .job('lint', {
    user: 'nonroot',
    timeoutMinutes: 15,
    egress: [...python, ...node],
    env,
    steps: [
      setup.node({ version: '26.14.0' }),
      uv,
      pnpm,
      { name: 'Frontend checks', run: `${path}pnpm --dir frontend run check` },
      {
        name: 'Python checks',
        run: `${path}uv run ruff check conftest.py hatch_build.py downstream scripts tests tools
uv run ruff format --check --exclude "*.md" conftest.py hatch_build.py downstream scripts tests tools
uv run python tools/ci/check_zero_residue.py
uv run mypy downstream/downloader downstream/web downstream/services
uv run bandit -q -c pyproject.toml -r conftest.py hatch_build.py downstream tools --exclude '*/tests/*' --severity-level medium --confidence-level medium`,
      },
    ],
  })
  .job('test-web', {
    user: 'nonroot',
    timeoutMinutes: 20,
    egress: [...python, ...node],
    env,
    steps: [
      setup.node({ version: '26.14.0' }),
      uv,
      pnpm,
      tini,
      { name: 'Build frontend', run: `${path}pnpm --dir frontend run build` },
      {
        name: 'Unit tests',
        run: `${path}uv run pytest -c pyproject.toml -n auto --dist worksteal tests/web --ignore=tests/web/beta -m "not live and not slow and not process" -q`,
      },
      {
        name: 'Route authorization, unified server and backup secret redaction tests',
        run: `${path}tini -s -- uv run pytest -c pyproject.toml -q tests/test_unified_route_auth_matrix.py tests/test_unified_in_process_runtime.py tests/test_backup_secret_redaction.py`,
      },
    ],
  })
  .job('test-python', {
    user: 'nonroot',
    timeoutMinutes: 20,
    egress: python,
    env,
    steps: [
      uv,
      tini,
      {
        name: 'Install FFmpeg',
        run: `curl -fsSL -o /tmp/ffmpeg.tar.xz https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45/ffmpeg-n8.1.3-1018-g945159fc5b-linux64-gpl-8.1.tar.xz
echo "3bd3f0fbc19de29dc1ab395ca8539cd4f202d6a95be6a7ff7a8e2ddb966f92da  /tmp/ffmpeg.tar.xz" | sha256sum -c -
tar xJf /tmp/ffmpeg.tar.xz -C "$HOME/.local/bin" --strip-components=2 --wildcards '*/bin/ffmpeg' '*/bin/ffprobe'`,
      },
      {
        name: 'Unit tests',
        run: `${path}tini -s -- uv run pytest -c pyproject.toml -n auto --dist loadfile tests/downloader tests/services -m "not live and not slow and not process" -q`,
      },
      {
        name: 'Container packaging and offline process tests',
        run: `${path}uv run pytest -c pyproject.toml -q tests/test_container_packaging.py
tini -s -- uv run pytest -c pyproject.toml tests/downloader -m "process and not slow" -q`,
      },
    ],
  })
