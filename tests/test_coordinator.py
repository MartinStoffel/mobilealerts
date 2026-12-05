"""Tests for the coordinator: polled devices and their readings.

Requests go over real HTTP to tests/mock_api_server.py (fixture ``mock_api``).
"""

import logging
from collections.abc import AsyncGenerator
from unittest.mock import MagicMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobile_alerts.api import ApiError, MobileAlertsApi
from custom_components.mobile_alerts.coordinator import MobileAlertsCoordinator
from custom_components.mobile_alerts.models import Reading

THERMO_HYGRO = "090005AC99E2"
THERMOMETER = "090005AC99E1"
CONTACT = "1200099803A1"
UNKNOWN = "FFFFFFFFFFFF"


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, mock_api
) -> AsyncGenerator[MobileAlertsCoordinator]:
    """Coordinator polling the mock server; stopped after the test."""
    api = MobileAlertsApi("123456789", async_get_clientsession(hass))
    coordinator = MobileAlertsCoordinator(hass, api)
    yield coordinator
    await coordinator.async_shutdown()


def _offline_coordinator(hass: HomeAssistant) -> MobileAlertsCoordinator:
    """Coordinator for tests that make no request."""
    return MobileAlertsCoordinator(hass, MobileAlertsApi("123456789", MagicMock()))


def _reading(device_id: str) -> Reading:
    return Reading(device_id=device_id, measurement={"t1": 20.0})


# ---------------------------------------------------------------------------
# Device list and readings (no requests)
# ---------------------------------------------------------------------------


async def test_add_and_remove_devices(hass: HomeAssistant):
    """add_device ignores duplicates; remove_device forgets the device."""
    coordinator = _offline_coordinator(hass)

    coordinator.add_device(THERMOMETER)
    coordinator.add_device(THERMO_HYGRO)
    coordinator.add_device(THERMOMETER)
    assert coordinator.device_ids == [THERMOMETER, THERMO_HYGRO]

    coordinator.remove_device(THERMOMETER)
    coordinator.remove_device(UNKNOWN)
    assert coordinator.device_ids == [THERMO_HYGRO]


async def test_device_ids_is_a_copy(hass: HomeAssistant):
    """Callers can't change the polled devices through device_ids."""
    coordinator = _offline_coordinator(hass)
    coordinator.add_device(THERMOMETER)

    coordinator.device_ids.append(UNKNOWN)

    assert coordinator.device_ids == [THERMOMETER]


async def test_get_reading_before_any_data(hass: HomeAssistant):
    """No data yet: None."""
    coordinator = _offline_coordinator(hass)
    coordinator.add_device(THERMOMETER)

    assert coordinator.get_reading(THERMOMETER) is None


async def test_missing_device_is_logged_at_debug_only(hass: HomeAssistant, caplog):
    """Devices missing from a response are normal and must not flood the log."""
    coordinator = _offline_coordinator(hass)
    coordinator.data = {THERMOMETER: _reading(THERMOMETER)}

    with caplog.at_level(logging.DEBUG):
        assert coordinator.get_reading(UNKNOWN) is None

    records = [r for r in caplog.records if UNKNOWN in r.getMessage()]
    assert records
    assert all(record.levelno == logging.DEBUG for record in records)


async def test_remove_device_drops_its_reading(hass: HomeAssistant):
    """A removed device's last reading is gone, the others stay."""
    coordinator = _offline_coordinator(hass)
    coordinator.data = {
        THERMOMETER: _reading(THERMOMETER),
        CONTACT: _reading(CONTACT),
    }

    coordinator.remove_device(THERMOMETER)

    assert coordinator.get_reading(THERMOMETER) is None
    assert coordinator.get_reading(CONTACT) is not None


# ---------------------------------------------------------------------------
# Fetching one device (setup of a device entry)
# ---------------------------------------------------------------------------


async def test_fetch_device_keeps_reading(coordinator, mock_api):
    """async_fetch_device stores the reading without adding it to polling."""
    await coordinator.async_fetch_device(THERMOMETER)

    assert coordinator.get_reading(THERMOMETER).measurement["t1"] is not None
    assert coordinator.device_ids == []
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMOMETER]]


async def test_fetch_device_keeps_other_readings(coordinator):
    """Fetching one device doesn't drop readings of other devices."""
    await coordinator.async_fetch_device(THERMOMETER)
    await coordinator.async_fetch_device(THERMO_HYGRO)
    await coordinator.async_fetch_device(THERMOMETER)

    assert coordinator.get_reading(THERMOMETER) is not None
    assert coordinator.get_reading(THERMO_HYGRO) is not None


async def test_fetch_device_unknown_device(coordinator, caplog):
    """An id the API doesn't know: no reading, a warning, no exception."""
    await coordinator.async_fetch_device(UNKNOWN)

    assert coordinator.get_reading(UNKNOWN) is None
    assert f"No data returned for device {UNKNOWN}" in caplog.text


async def test_fetch_device_failure_raises(coordinator, mock_api):
    """A failed request reaches the caller (entry setup: retry later)."""
    mock_api.state.mode = "http500"

    with pytest.raises(ApiError, match="HTTP 500"):
        await coordinator.async_fetch_device(THERMOMETER)


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


async def test_poll_fetches_all_devices_in_one_request(coordinator, mock_api):
    """All added devices go into one request; data holds their readings."""
    coordinator.add_device(THERMOMETER)
    coordinator.add_device(CONTACT)

    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert list(coordinator.data) == [THERMOMETER, CONTACT]
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMOMETER, CONTACT]]


async def test_poll_without_devices_makes_no_request(coordinator, mock_api):
    """Nothing to poll: no request, empty data."""
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data == {}
    assert len(mock_api.state.requests) == 0


async def test_poll_after_remove_device(coordinator, mock_api):
    """A removed device is no longer requested."""
    coordinator.add_device(THERMOMETER)
    coordinator.add_device(CONTACT)
    await coordinator.async_refresh()

    coordinator.remove_device(THERMOMETER)
    await coordinator.async_refresh()

    assert list(coordinator.data) == [CONTACT]
    assert mock_api.state.requests[-1]["deviceids"] == [CONTACT]


async def test_poll_drops_device_missing_from_response(coordinator, mock_api):
    """A device the API leaves out has no reading until it's back."""
    coordinator.add_device(THERMOMETER)
    coordinator.add_device(CONTACT)
    await coordinator.async_refresh()

    mock_api.state.dropped.add(CONTACT)
    await coordinator.async_refresh()
    assert coordinator.get_reading(CONTACT) is None
    assert coordinator.get_reading(THERMOMETER) is not None

    mock_api.state.dropped.clear()
    await coordinator.async_refresh()
    assert coordinator.get_reading(CONTACT) is not None


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("http500", "Error communicating with API: HTTP 500"),
        ("success_false", "Error communicating with API: API error 99"),
        ("http429", "rate limit reached (HTTP 429)"),
    ],
)
async def test_poll_failure_keeps_last_reading(
    coordinator, mock_api, caplog, mode, message
):
    """A failed poll counts as failed (entities unavailable) and keeps the
    last readings; the next good poll replaces them."""
    coordinator.add_device(THERMOMETER)
    await coordinator.async_refresh()
    mock_api.state.mode = mode

    await coordinator.async_refresh()

    assert not coordinator.last_update_success
    assert message in caplog.text
    assert coordinator.get_reading(THERMOMETER) is not None
    mock_api.state.mode = "ok"
    await coordinator.async_refresh()
    assert coordinator.last_update_success
