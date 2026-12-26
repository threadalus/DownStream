"""One test file under ``--dist loadfile`` runs without workers (repository-root conftest.py)."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
HERE = "tests/web/test_single_file_xdist.py"


@pytest.mark.parametrize(
    "dist, args, workers",
    [
        ("loadfile", [HERE], 0),
        ("loadfile", [f"{HERE}::test_a", f"{HERE}::test_b"], 0),
        ("loadfile", [HERE, "tests/web/test_modules.py"], 2),
        ("loadfile", ["tests/web"], 2),
        ("worksteal", [HERE], 2),
    ],
)
def test_only_one_file_under_loadfile_drops_the_workers(request, dist, args, workers):
    drop_workers = next(
        plugin._drop_workers_for_one_file
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None) == str(ROOT / "conftest.py")
    )
    option = SimpleNamespace(dist=dist, numprocesses=2)

    drop_workers(SimpleNamespace(option=option, args=args, invocation_params=SimpleNamespace(dir=ROOT)))

    assert option.numprocesses == workers


def test_xdist_starts_no_workers_for_one_file():
    """End to end: the hook has to run before xdist turns ``-n`` into workers."""
    command = [sys.executable, "-m", "pytest", "-c", "pyproject.toml", "-n", "2", "--dist", "loadfile"]
    done = subprocess.run(
        [*command, f"{HERE}::test_only_one_file_under_loadfile_drops_the_workers"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "5 passed" in done.stdout
    assert "workers [" not in done.stdout
