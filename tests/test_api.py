"""Tests for the Mobile Alerts API client.

HTTP behaviour is tested over real HTTP against tests/mock_api_server.py
(fixture ``mock_api``), using Home Assistant's shared client session. The
client keeps no state: the coordinator owns the device list and readings
(tests/test_coordinator.py).
"""

import re

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mobile_alerts.api import (
    ApiError,
    MobileAlertsApi,
    RateLimitError,
)
from custom_components.mobile_alerts.models import SOURCE_CLOUD, Reading

THERMO_HYGRO = "090005AC99E2"
THERMOMETER = "090005AC99E1"
CONTACT = "1200099803A1"
UNKNOWN = "FFFFFFFFFFFF"


@pytest.fixture
async def api(hass: HomeAssistant, mock_api) -> MobileAlertsApi:
    """API client talking to the mock server."""
    return MobileAlertsApi("123456789", async_get_clientsession(hass))


async def test_fetch_returns_readings_by_device_id(api, mock_api):
    """All devices go into one request; readings come back keyed by id."""
    readings = await api.async_fetch([THERMOMETER, CONTACT])

    assert list(readings) == [THERMOMETER, CONTACT]
    reading = readings[THERMOMETER]
    assert isinstance(reading, Reading)
    assert reading.device_id == THERMOMETER
    assert reading.source == SOURCE_CLOUD
    assert reading.measurement["t1"] is not None
    assert reading.last_seen is not None
    assert reading.attributes["deviceid"] == THERMOMETER
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMOMETER, CONTACT]]


async def test_fetch_accepts_any_iterable(api, mock_api):
    """Device ids can come from a set or a generator, not only a list."""
    readings = await api.async_fetch(iter([THERMO_HYGRO]))

    assert list(readings) == [THERMO_HYGRO]


async def test_fetch_leaves_out_unknown_devices(api, mock_api):
    """An id the API doesn't return has no reading; no exception."""
    readings = await api.async_fetch([THERMOMETER, UNKNOWN])

    assert list(readings) == [THERMOMETER]


async def test_fetch_without_devices_makes_no_request(api, mock_api):
    """Nothing to fetch: no request, no readings."""
    assert await api.async_fetch([]) == {}
    assert len(mock_api.state.requests) == 0


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("http400", "HTTP 400"),  # the issue #54 symptom
        ("http500", "HTTP 500"),
        ("success_false", "API error 99: Mock error (mode success_false)"),
    ],
)
async def test_api_failures_raise_api_error(api, mock_api, mode, message):
    """Every kind of failure raises ApiError, so the update counts as failed."""
    mock_api.state.mode = mode

    with pytest.raises(ApiError, match=re.escape(message)):
        await api.async_fetch([THERMOMETER])


async def test_rate_limit_raises_rate_limit_error(api, mock_api):
    """HTTP 429 has its own error (an ApiError), so it can be explained."""
    mock_api.state.mode = "http429"

    with pytest.raises(RateLimitError, match="HTTP 429"):
        await api.async_fetch([THERMOMETER])
    assert issubclass(RateLimitError, ApiError)


async def test_timeout_raises_api_error(api, mock_api, monkeypatch):
    """A request that takes too long is given up."""
    monkeypatch.setattr(MobileAlertsApi, "REQUEST_TIMEOUT", 0.05)
    mock_api.timeout_delay = 1
    mock_api.state.mode = "timeout"

    with pytest.raises(ApiError, match="Connection timeout"):
        await api.async_fetch([THERMOMETER])


# ---------------------------------------------------------------------------
# Regression tests for issue #54
# ---------------------------------------------------------------------------
# The Mobile Alerts ``lastmeasurement`` endpoint returns HTTP 400 for some
# accounts when both ``phoneid`` and ``deviceids`` are sent (issue #54). The
# integration must therefore omit ``phoneid`` from the measurement requests
# while still attaching it to discovery requests. These tests guard the
# payload shape so a future change cannot accidentally re-introduce the bug.


async def test_measurement_requests_do_not_send_phoneid(api, mock_api):
    """async_fetch never sends phoneid (issue #54)."""
    await api.async_fetch([THERMOMETER])
    await api.async_fetch([THERMOMETER, THERMO_HYGRO])

    assert [r["phoneid"] for r in mock_api.state.requests] == [None, None]


async def test_ui_devices_sentinel_is_not_sent(hass: HomeAssistant, mock_api):
    """The "ui_devices" placeholder never reaches the wire."""
    api = MobileAlertsApi("ui_devices", async_get_clientsession(hass))

    await api.async_fetch([THERMOMETER])

    assert mock_api.state.requests[0]["phoneid"] is None


async def test_discover_devices_still_sends_phoneid(api, mock_api):
    """Discovery keeps using phoneid; only lastmeasurement is affected."""
    await api.discover_devices()

    request = mock_api.state.requests[0]
    assert request["phoneid"] == "123456789"
    assert request["deviceids"] == []
