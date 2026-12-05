"""Tests for the polling interval and its testing override."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.const import (
    MIN_SCAN_INTERVAL_SECONDS,
    SCAN_INTERVAL_OVERRIDE_ENV,
    scan_interval_seconds,
)
from custom_components.mobile_alerts.coordinator import MobileAlertsCoordinator


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        (None, 600),
        ("", 600),
        ("30", 30),
        ("5", MIN_SCAN_INTERVAL_SECONDS),
        ("not-a-number", 600),
    ],
)
def test_scan_interval_seconds(monkeypatch, env_value, expected):
    """Default is 10 minutes; the override is honoured with a lower bound."""
    if env_value is None:
        monkeypatch.delenv(SCAN_INTERVAL_OVERRIDE_ENV, raising=False)
    else:
        monkeypatch.setenv(SCAN_INTERVAL_OVERRIDE_ENV, env_value)

    assert scan_interval_seconds() == expected


async def test_coordinator_uses_default_interval(hass, monkeypatch):
    """Without the override the coordinator polls every 10 minutes."""
    monkeypatch.delenv(SCAN_INTERVAL_OVERRIDE_ENV, raising=False)

    coordinator = MobileAlertsCoordinator(
        hass, MobileAlertsApi("ui_devices", MagicMock())
    )

    assert coordinator.update_interval == timedelta(minutes=10)


async def test_coordinator_uses_override(hass, monkeypatch, caplog):
    """The override changes the interval and is logged as a warning."""
    monkeypatch.setenv(SCAN_INTERVAL_OVERRIDE_ENV, "30")

    coordinator = MobileAlertsCoordinator(
        hass, MobileAlertsApi("ui_devices", MagicMock())
    )

    assert coordinator.update_interval == timedelta(seconds=30)
    assert SCAN_INTERVAL_OVERRIDE_ENV in caplog.text
