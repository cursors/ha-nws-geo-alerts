"""Fixtures for tests that need the Home Assistant test harness."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow loading custom_components in every HA test."""
    yield
