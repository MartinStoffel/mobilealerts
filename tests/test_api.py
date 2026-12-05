"""Tests for the Mobile Alerts API client.

HTTP behaviour is tested over real HTTP against tests/mock_api_server.py
(fixture ``mock_api``), using Home Assistant's shared client session.
"""

import logging
import re
from unittest.mock import MagicMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobile_alerts.api import ApiError, MobileAlertsApi

THERMO_HYGRO = "090005AC99E2"
THERMOMETER = "090005AC99E1"
CONTACT = "1200099803A1"
UNKNOWN = "FFFFFFFFFFFF"


@pytest.fixture
async def api(hass: HomeAssistant, mock_api) -> MobileAlertsApi:
    """API client talking to the mock server."""
    return MobileAlertsApi("123456789", async_get_clientsession(hass))


def _offline_api() -> MobileAlertsApi:
    """API client for tests that make no request."""
    return MobileAlertsApi("123456789", MagicMock())


# ---------------------------------------------------------------------------
# Device list and readings (no requests)
# ---------------------------------------------------------------------------


def test_add_and_remove_devices():
    """add_device ignores duplicates; remove_device forgets the device."""
    api = _offline_api()

    api.add_device(THERMOMETER)
    api.add_device(THERMO_HYGRO)
    api.add_device(THERMOMETER)
    assert api.device_ids == [THERMOMETER, THERMO_HYGRO]

    api.remove_device(THERMOMETER)
    api.remove_device(UNKNOWN)
    assert api.device_ids == [THERMO_HYGRO]


def test_device_ids_is_a_copy():
    """Callers can't change the polled devices through device_ids."""
    api = _offline_api()
    api.add_device(THERMOMETER)

    api.device_ids.append(UNKNOWN)

    assert api.device_ids == [THERMOMETER]


def test_get_reading_before_any_data():
    """No data yet: None."""
    api = _offline_api()
    api.add_device(THERMOMETER)

    assert api.get_reading(THERMOMETER) is None


def test_get_reading_after_data_loaded(fake_device_ids, mock_api_response):
    """Readings are looked up by device id."""
    api = _offline_api()
    api._data = mock_api_response["devices"]

    reading = api.get_reading(fake_device_ids[1])

    assert reading["deviceid"] == fake_device_ids[1]
    assert "t1" in reading["measurement"]
    assert "h" in reading["measurement"]


def test_missing_device_is_logged_at_debug_only(mock_api_response, caplog):
    """Devices missing from a response are normal and must not flood the log."""
    api = _offline_api()
    api._data = mock_api_response["devices"]

    with caplog.at_level(logging.DEBUG):
        assert api.get_reading(UNKNOWN) is None

    assert UNKNOWN in caplog.text
    assert all(record.levelno == logging.DEBUG for record in caplog.records)


def test_remove_device_drops_its_reading(fake_device_ids, mock_api_response):
    """A removed device's last reading is gone, the others stay."""
    api = _offline_api()
    api._data = mock_api_response["devices"]

    api.remove_device(fake_device_ids[0])

    assert api.get_reading(fake_device_ids[0]) is None
    assert api.get_reading(fake_device_ids[1]) is not None


# ---------------------------------------------------------------------------
# Requests (mock server)
# ---------------------------------------------------------------------------


async def test_fetch_device_keeps_reading(api, mock_api):
    """fetch_device stores the reading without adding the device to polling."""
    await api.fetch_device(THERMOMETER)

    assert api.get_reading(THERMOMETER)["measurement"]["t1"] is not None
    assert api.device_ids == []
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMOMETER]]


async def test_fetch_device_keeps_other_readings(api):
    """Fetching one device doesn't drop readings of other devices."""
    await api.fetch_device(THERMOMETER)
    await api.fetch_device(THERMO_HYGRO)
    await api.fetch_device(THERMOMETER)

    assert api.get_reading(THERMOMETER) is not None
    assert api.get_reading(THERMO_HYGRO) is not None


async def test_fetch_device_unknown_device(api):
    """An id the API doesn't know: no reading, no exception."""
    await api.fetch_device(UNKNOWN)

    assert api.get_reading(UNKNOWN) is None


async def test_fetch_data_polls_all_devices_in_one_request(api, mock_api):
    """All added devices go into one request; the response is returned."""
    api.add_device(THERMOMETER)
    api.add_device(CONTACT)

    result = await api.fetch_data()

    assert [d["deviceid"] for d in result["devices"]] == [THERMOMETER, CONTACT]
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMOMETER, CONTACT]]


async def test_fetch_data_without_devices_makes_no_request(api, mock_api):
    """Nothing to poll: no request, no data."""
    assert await api.fetch_data() is None
    assert len(mock_api.state.requests) == 0


async def test_fetch_data_after_remove_device(api, mock_api):
    """A removed device is no longer requested."""
    api.add_device(THERMOMETER)
    api.add_device(CONTACT)
    await api.fetch_data()

    api.remove_device(THERMOMETER)
    result = await api.fetch_data()

    assert [d["deviceid"] for d in result["devices"]] == [CONTACT]
    assert mock_api.state.requests[-1]["deviceids"] == [CONTACT]


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("http400", "HTTP 400"),  # the issue #54 symptom
        ("http500", "HTTP 500"),
        ("http429", "HTTP 429"),
        ("success_false", "API error 99: Mock error (mode success_false)"),
    ],
)
async def test_api_failures_raise_api_error(api, mock_api, mode, message):
    """Every kind of failure raises ApiError, so the update counts as failed."""
    api.add_device(THERMOMETER)
    mock_api.state.mode = mode

    with pytest.raises(ApiError, match=re.escape(message)):
        await api.fetch_data()
    with pytest.raises(ApiError, match=re.escape(message)):
        await api.fetch_device(THERMOMETER)


async def test_timeout_raises_api_error(api, mock_api, monkeypatch):
    """A request that takes too long is given up."""
    monkeypatch.setattr(MobileAlertsApi, "REQUEST_TIMEOUT", 0.05)
    mock_api.timeout_delay = 1
    mock_api.state.mode = "timeout"
    api.add_device(THERMOMETER)

    with pytest.raises(ApiError, match="Connection timeout"):
        await api.fetch_data()


async def test_failure_keeps_last_reading_until_next_success(api, mock_api):
    """A failed poll doesn't erase data; the next good poll replaces it."""
    api.add_device(THERMOMETER)
    await api.fetch_data()
    mock_api.state.mode = "http500"

    with pytest.raises(ApiError):
        await api.fetch_data()

    assert api.get_reading(THERMOMETER) is not None
    mock_api.state.mode = "ok"
    assert (await api.fetch_data())["devices"][0]["deviceid"] == THERMOMETER


# ---------------------------------------------------------------------------
# Regression tests for issue #54
# ---------------------------------------------------------------------------
# The Mobile Alerts ``lastmeasurement`` endpoint returns HTTP 400 for some
# accounts when both ``phoneid`` and ``deviceids`` are sent (issue #54). The
# integration must therefore omit ``phoneid`` from the measurement requests
# while still attaching it to discovery requests. These tests guard the
# payload shape so a future change cannot accidentally re-introduce the bug.


async def test_measurement_requests_do_not_send_phoneid(api, mock_api):
    """fetch_device and fetch_data never send phoneid (issue #54)."""
    api.add_device(THERMOMETER)
    api.add_device(THERMO_HYGRO)

    await api.fetch_device(THERMOMETER)
    await api.fetch_data()

    assert [r["phoneid"] for r in mock_api.state.requests] == [None, None]


async def test_ui_devices_sentinel_is_not_sent(hass: HomeAssistant, mock_api):
    """The "ui_devices" placeholder never reaches the wire."""
    api = MobileAlertsApi("ui_devices", async_get_clientsession(hass))

    await api.fetch_device(THERMOMETER)

    assert mock_api.state.requests[0]["phoneid"] is None


async def test_discover_devices_still_sends_phoneid(api, mock_api):
    """Discovery keeps using phoneid; only lastmeasurement is affected."""
    await api.discover_devices()

    request = mock_api.state.requests[0]
    assert request["phoneid"] == "123456789"
    assert request["deviceids"] == []
