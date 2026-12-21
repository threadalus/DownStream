"""Repository-root pytest setup: isolate tests from user-local downstream config."""

from __future__ import annotations

import atexit
import os
import tempfile

import pytest

from downstream.migration import LEGACY_ENV_ALIASES

# Importing the downloader binds its data and config folders, by default this user's real ones: every test process
# (each xdist worker too) gets temporary ones instead, also passed on to the processes the tests start. A temp or
# downloads folder exported in the shell would still win inside them, and a legacy alias would outlive the reset.
for _name in ("DOWNSTREAM_DATA_DIR", "DOWNSTREAM_CONFIG_DIR", "DOWNSTREAM_TEMP_DIR", "DOWNSTREAM_DOWNLOADS"):
    for _alias in (_name, *LEGACY_ENV_ALIASES[_name]):
        os.environ.pop(_alias, None)
USER_DIRS = tempfile.TemporaryDirectory(prefix="downstream-tests-")
atexit.register(USER_DIRS.cleanup)  # removed when the run ends, without the ResourceWarning of an implicit cleanup
os.environ["DOWNSTREAM_DATA_DIR"] = os.path.join(USER_DIRS.name, "data")
os.environ["DOWNSTREAM_CONFIG_DIR"] = os.path.join(USER_DIRS.name, "config")


def _isolate_downstream_services() -> None:
    """Reset user-local downstream.yaml service directories to built-in services before discovery."""
    from downstream.downloader.core.config import config as downstream_config

    downstream_config.directories.services = [downstream_config.directories.builtin_services]


# Run at import time so subdir conftests cannot trigger service_repo refreshes on user clones
# before pytest invokes pytest_configure.
_isolate_downstream_services()


def pytest_configure(config: pytest.Config) -> None:
    """Keep user-local downstream.yaml service directories out of collection."""
    del config
    _isolate_downstream_services()
