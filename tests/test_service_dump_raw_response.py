"""Tests for the dump_raw_response action: the hub's devices as the API sent them."""

from datetime import datetime, timedelta

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mobile_alerts import _register_services
from custom_components.mobile_alerts.const import DOMAIN
from tests.setup_helpers import setup_hub

THERMOMETER = "090005AC99E1"  # MA10100
THERMO_HYGRO = "090005AC99E2"  # MA10300


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


async def _dump(hass: HomeAssistant) -> dict:
    return await hass.services.async_call(
        DOMAIN, "dump_raw_response", {}, blocking=True, return_response=True
    )


async def test_dump_returns_api_fields(hass: HomeAssistant, mock_api, freezer):
    """Per device the fields of the API response, read again in one request."""
    entry = await setup_hub(hass, (THERMOMETER, "MA10100"), (THERMO_HYGRO, "MA10300"))
    freezer.tick(timedelta(seconds=21))
    mock_api.state.requests.clear()

    response = await _dump(hass)

    assert len(mock_api.state.requests) == 1
    assert response["success"] is True
    assert response["entries_count"] == 1
    devices = response["data"][entry.entry_id]["devices"]
    assert [device["deviceid"] for device in devices] == [THERMOMETER, THERMO_HYGRO]
    assert {"lastseen", "lowbattery", "measurement"} <= set(devices[1])
    assert devices[1]["measurement"]["h"] is not None
    assert datetime.fromisoformat(response["timestamp"]) is not None


async def test_dump_waits_for_the_new_readings(hass: HomeAssistant, mock_api, freezer):
    """Called again 21 s later: the response has the new readings, not the
    ones from before (a debounced refresh would return before reading)."""
    await setup_hub(hass, (THERMOMETER, "MA10100"))
    freezer.tick(timedelta(seconds=21))
    first = await _dump(hass)
    freezer.tick(timedelta(seconds=21))

    second = await _dump(hass)

    (first_device,) = next(iter(first["data"].values()))["devices"]
    (second_device,) = next(iter(second["data"].values()))["devices"]
    assert second_device["measurement"]["idx"] > first_device["measurement"]["idx"]


async def test_dump_right_after_a_request(hass: HomeAssistant, mock_api, freezer):
    """Within 20 s of the last request: no new request (rate limit), the
    readings of that request."""
    await setup_hub(hass, (THERMOMETER, "MA10100"))
    freezer.tick(timedelta(seconds=19))
    mock_api.state.requests.clear()

    response = await _dump(hass)

    assert len(mock_api.state.requests) == 0
    assert response["success"] is True
    assert len(next(iter(response["data"].values()))["devices"]) == 1


async def test_dump_without_loaded_hub(hass: HomeAssistant, mock_api):
    """No hub loaded: an error message, no request."""
    entry = await setup_hub(hass, (THERMOMETER, "MA10100"))
    await hass.config_entries.async_unload(entry.entry_id)
    mock_api.state.requests.clear()

    response = await _dump(hass)

    assert response["success"] is False
    assert "No MOBILE-ALERTS entries found" in response["error"]
    assert len(mock_api.state.requests) == 0


async def test_dump_without_entries(hass: HomeAssistant):
    """No entries at all: an error message."""
    await _register_services(hass)

    response = await _dump(hass)

    assert response["success"] is False
    assert "No MOBILE-ALERTS entries found" in response["error"]
