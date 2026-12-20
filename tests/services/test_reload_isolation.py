"""A service reload may replace classes only for the test that requested it."""

from importlib import import_module

import pytest

import downstream.services as providers
from downstream.downloader.core import services
from downstream.services.PMTP import pairing


@pytest.fixture(scope="module")
def collected_provider():
    # The module fixture outlives the function fixtures that isolate the reload.
    package = providers.PMTP
    registered = services.MODULES.get("PMTP")
    yield
    assert providers.PMTP is package
    assert import_module("downstream.services.PMTP") is package
    assert import_module("downstream.services.PMTP.pairing") is pairing
    assert services.MODULES.get("PMTP") is registered


def test_real_reload_replaces_the_package_and_its_helpers(collected_provider):
    assert services.reload_services({"PMTP"}) == []
    assert services.MODULES["PMTP"] is providers.PMTP.PMTP
    assert providers.PMTP.pairing.DevicePairing is not pairing.DevicePairing
