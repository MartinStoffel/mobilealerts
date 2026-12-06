"""Tests for the coordinator: polled devices and their readings.

Requests go over real HTTP to tests/mock_api_server.py (fixture ``mock_api``).
"""

import dataclasses
import logging
from collections.abc import AsyncGenerator
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from custom_components.mobile_alerts.api import ApiError, MobileAlertsApi
from custom_components.mobile_alerts.const import DOMAIN
from custom_components.mobile_alerts.coordinator import (
    GATEWAY_FRESH,
    PENDING_READINGS,
    MobileAlertsCoordinator,
    async_keep_pending_readings,
    async_take_pending_readings,
)
from custom_components.mobile_alerts.models import SOURCE_CLOUD, SOURCE_GATEWAY, Reading

THERMO_HYGRO = "090005AC99E2"
THERMOMETER = "090005AC99E1"
CONTACT = "1200099803A1"
RAIN = "08CAFE000001"  # no transmit period
UNKNOWN = "FFFFFFFFFFFF"


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, mock_api
) -> AsyncGenerator[MobileAlertsCoordinator]:
    """Coordinator polling the mock server; stopped after the test."""
    api = MobileAlertsApi(async_get_clientsession(hass))
    coordinator = MobileAlertsCoordinator(hass, api)
    yield coordinator
    await coordinator.async_shutdown()


def _offline_coordinator(hass: HomeAssistant) -> MobileAlertsCoordinator:
    """Coordinator for tests that make no request."""
    return MobileAlertsCoordinator(hass, MobileAlertsApi(MagicMock()))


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
# Fetching devices added to the hub
# ---------------------------------------------------------------------------


async def test_fetch_devices_keeps_readings(coordinator, mock_api):
    """async_fetch_devices reads the devices in one request and keeps them."""
    coordinator.add_device(THERMOMETER)
    coordinator.add_device(CONTACT)

    await coordinator.async_fetch_devices([THERMOMETER, CONTACT])

    assert coordinator.get_reading(THERMOMETER).measurement["t1"] is not None
    assert coordinator.get_reading(CONTACT) is not None
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMOMETER, CONTACT]]


async def test_fetch_devices_of_device_removed_meanwhile(coordinator, mock_api):
    """A device removed while it was read gets no reading back."""
    coordinator.add_device(THERMOMETER)
    coordinator.remove_device(THERMOMETER)

    await coordinator.async_fetch_devices([THERMOMETER])

    assert coordinator.get_reading(THERMOMETER) is None


async def test_fetch_devices_keeps_other_readings(coordinator):
    """Fetching some devices doesn't drop readings of other devices."""
    coordinator.add_device(THERMOMETER)
    coordinator.add_device(THERMO_HYGRO)
    await coordinator.async_fetch_devices([THERMOMETER])
    await coordinator.async_fetch_devices([THERMO_HYGRO])

    assert coordinator.get_reading(THERMOMETER) is not None
    assert coordinator.get_reading(THERMO_HYGRO) is not None


async def test_fetch_devices_unknown_device(coordinator, caplog):
    """An id the API doesn't know: no reading, a warning, no exception."""
    coordinator.add_device(UNKNOWN)
    coordinator.add_device(THERMOMETER)
    await coordinator.async_fetch_devices([UNKNOWN, THERMOMETER])

    assert coordinator.get_reading(UNKNOWN) is None
    assert coordinator.get_reading(THERMOMETER) is not None
    assert f"No data returned for device {UNKNOWN}" in caplog.text


async def test_fetch_devices_failure_raises(coordinator, mock_api):
    """A failed request reaches the caller."""
    mock_api.state.mode = "http500"

    with pytest.raises(ApiError, match="HTTP 500"):
        await coordinator.async_fetch_devices([THERMOMETER])


async def test_add_readings(hass: HomeAssistant):
    """Readings of polled devices are added to the others, no listener is
    told; a device that isn't polled (removed meanwhile) gets none."""
    coordinator = _offline_coordinator(hass)
    coordinator.data = {THERMOMETER: _reading(THERMOMETER)}
    coordinator.add_device(CONTACT)
    told = []
    unsubscribe = coordinator.async_add_listener(lambda: told.append(True))

    coordinator.add_readings({CONTACT: _reading(CONTACT), UNKNOWN: _reading(UNKNOWN)})
    coordinator.add_readings({})

    assert set(coordinator.data) == {THERMOMETER, CONTACT}
    assert told == []
    unsubscribe()
    await coordinator.async_shutdown()


async def test_device_added_after_failed_poll_is_current(hass: HomeAssistant):
    """After a failed poll, a device read since then is current (its entities
    available); the next poll decides again, and removing it ends it."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMOMETER)

    async def fail(device_ids):
        raise ApiError("HTTP 500")

    api.async_fetch = fail
    await coordinator.async_refresh()
    coordinator.add_device(CONTACT)
    coordinator.add_readings({CONTACT: _reading(CONTACT)})

    assert not coordinator.is_current(THERMOMETER)
    assert coordinator.is_current(CONTACT)
    await coordinator.async_refresh()  # fails again
    assert not coordinator.is_current(CONTACT)

    coordinator.add_readings({CONTACT: _reading(CONTACT)})
    coordinator.remove_device(CONTACT)
    coordinator.add_device(CONTACT)
    assert not coordinator.is_current(CONTACT)


async def test_device_added_during_a_poll_keeps_its_reading(hass: HomeAssistant):
    """A poll that started before a device was added doesn't drop its reading,
    and drops the reading of a device removed meanwhile."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMOMETER)
    coordinator.add_device(CONTACT)

    async def fetch(device_ids):
        # Meanwhile, the hub adds a device and removes another
        coordinator.add_device(THERMO_HYGRO)
        coordinator.add_readings({THERMO_HYGRO: _reading(THERMO_HYGRO)})
        coordinator.remove_device(CONTACT)
        return {device_id: _reading(device_id) for device_id in device_ids}

    api.async_fetch = fetch
    await coordinator.async_refresh()

    assert set(coordinator.data) == {THERMOMETER, THERMO_HYGRO}


# ---------------------------------------------------------------------------
# Readings handed over by the add dialog
# ---------------------------------------------------------------------------


async def test_pending_readings_taken_once(hass: HomeAssistant):
    """Handed readings are taken once, only those asked for."""
    now = dt_util.utcnow()
    async_keep_pending_readings(
        hass, [(_reading(THERMOMETER), now), (_reading(CONTACT), now)]
    )

    taken = async_take_pending_readings(hass, [THERMOMETER, UNKNOWN])

    assert list(taken) == [THERMOMETER]
    assert async_take_pending_readings(hass, [THERMOMETER]) == {}
    assert list(async_take_pending_readings(hass, [CONTACT])) == [CONTACT]


async def test_old_pending_readings_dropped(hass: HomeAssistant, freezer):
    """Readings read more than one poll interval ago are not used.

    What counts is when they were read, not when they were handed over
    (the add dialog may stay open for a while).
    """
    read_at = dt_util.utcnow()
    freezer.tick(timedelta(minutes=9))
    async_keep_pending_readings(
        hass,
        [(_reading(THERMOMETER), read_at), (_reading(CONTACT), dt_util.utcnow())],
    )
    freezer.tick(timedelta(minutes=1, seconds=1))

    assert list(async_take_pending_readings(hass, [THERMOMETER, CONTACT])) == [CONTACT]


async def test_unused_pending_readings_dropped(hass: HomeAssistant, freezer):
    """Readings never taken don't pile up: old ones go when new ones come."""
    async_keep_pending_readings(hass, [(_reading(THERMOMETER), dt_util.utcnow())])
    freezer.tick(timedelta(minutes=10, seconds=1))

    async_keep_pending_readings(
        hass,
        [
            (_reading(CONTACT), dt_util.utcnow()),
            (_reading(UNKNOWN), dt_util.utcnow() - timedelta(minutes=11)),
        ],
    )

    assert list(hass.data[DOMAIN][PENDING_READINGS]) == [CONTACT]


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


# ---------------------------------------------------------------------------
# Readings from a gateway (3.1)
# ---------------------------------------------------------------------------

T0 = dt_util.utcnow().replace(microsecond=0)


def _cloud(device_id: str, seconds: int, **values) -> Reading:
    """A cloud reading received seconds after T0."""
    last_seen = T0 + timedelta(seconds=seconds)
    measurement = {"idx": 7, "ts": int(last_seen.timestamp()), "lb": False, **values}
    return Reading(
        device_id=device_id,
        measurement=measurement,
        last_seen=last_seen,
        attributes={"deviceid": device_id, "measurement": measurement},
    )


def _local(device_id: str, seconds: int, **values) -> Reading:
    """A gateway reading received seconds after T0."""
    last_seen = T0 + timedelta(seconds=seconds)
    measurement = {"ts": int(last_seen.timestamp()), **values}
    return Reading(
        device_id=device_id,
        measurement=measurement,
        last_seen=last_seen,
        source=SOURCE_GATEWAY,
        attributes={"deviceid": device_id, "measurement": measurement},
    )


@pytest.fixture
async def gateway_coordinator(hass: HomeAssistant):
    """Make a coordinator with THERMO_HYGRO polled and listener calls counted.

    A listener schedules polls: the coordinators are shut down afterwards.
    """
    made: list[MobileAlertsCoordinator] = []

    def make(*readings: Reading):
        coordinator = _offline_coordinator(hass)
        coordinator.add_device(THERMO_HYGRO)
        coordinator.add_readings({r.device_id: r for r in readings})
        calls = []
        coordinator.async_add_listener(lambda: calls.append(1))
        made.append(coordinator)
        return coordinator, calls

    yield make
    for coordinator in made:
        await coordinator.async_shutdown()


async def test_newer_gateway_reading_wins(gateway_coordinator):
    """A newer gateway reading replaces the cloud's; entities hear of it."""
    coordinator, calls = gateway_coordinator(_cloud(THERMO_HYGRO, 0, t1=20.0))

    coordinator.add_gateway_readings([_local(THERMO_HYGRO, 60, t1=21.0)])

    reading = coordinator.get_reading(THERMO_HYGRO)
    assert reading.measurement["t1"] == 21.0
    assert reading.source == SOURCE_GATEWAY
    assert calls == [1]


@pytest.mark.parametrize("seconds", [0, -60])
async def test_older_gateway_reading_ignored(gateway_coordinator, seconds: int):
    """Same time (sent again, or the cloud had it) or older: ignored."""
    coordinator, calls = gateway_coordinator(_cloud(THERMO_HYGRO, 0, t1=20.0))

    coordinator.add_gateway_readings([_local(THERMO_HYGRO, seconds, t1=99.0)])

    assert coordinator.get_reading(THERMO_HYGRO).measurement["t1"] == 20.0
    assert calls == []


async def test_gateway_reading_without_previous(gateway_coordinator):
    """A device without a reading yet takes the gateway's."""
    coordinator, calls = gateway_coordinator()

    coordinator.add_gateway_readings([_local(THERMO_HYGRO, 0, t1=21.0)])

    assert coordinator.get_reading(THERMO_HYGRO).measurement["t1"] == 21.0
    assert calls == [1]


async def test_gateway_readings_in_order(gateway_coordinator):
    """Several messages of a device in one upload: the newest stays."""
    coordinator, calls = gateway_coordinator()

    coordinator.add_gateway_readings(
        [
            _local(THERMO_HYGRO, 0, t1=20.0),
            _local(THERMO_HYGRO, 120, t1=22.0),
            _local(THERMO_HYGRO, 60, t1=21.0),
        ]
    )

    assert coordinator.get_reading(THERMO_HYGRO).measurement["t1"] == 22.0
    assert calls == [1]


async def test_gateway_reading_keeps_values_it_lacks(gateway_coordinator):
    """Values only the cloud has stay; the cloud's bookkeeping doesn't."""
    coordinator, _ = gateway_coordinator(_cloud(THERMO_HYGRO, 0, kp1t=1, kp1c=5))

    coordinator.add_gateway_readings([_local(THERMO_HYGRO, 60, kp1t=2)])

    reading = coordinator.get_reading(THERMO_HYGRO)
    assert reading.measurement == {
        "ts": int((T0 + timedelta(seconds=60)).timestamp()),
        "kp1t": 2,
        "kp1c": 5,
    }
    assert reading.attributes["measurement"] == reading.measurement


async def test_gateway_reading_of_device_not_polled(gateway_coordinator):
    """Sensors the gateway hears but the hub doesn't have: ignored."""
    coordinator, calls = gateway_coordinator()

    coordinator.add_gateway_readings([_local(THERMOMETER, 0, t1=21.0)])

    assert THERMOMETER not in (coordinator.data or {})
    assert calls == []


async def test_poll_keeps_newer_gateway_reading(hass: HomeAssistant):
    """A poll returning an older reading doesn't undo the gateway's."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    coordinator.add_device(THERMOMETER)
    coordinator.add_gateway_readings(
        [_local(THERMO_HYGRO, 60, t1=21.0), _local(THERMOMETER, 60, t1=5.0)]
    )

    async def fetch(device_ids):
        # THERMOMETER not in the answer (the cloud has nothing recent)
        return {THERMO_HYGRO: _cloud(THERMO_HYGRO, 0, t1=20.0)}

    api.async_fetch = fetch
    await coordinator.async_refresh()

    assert coordinator.data[THERMO_HYGRO].measurement["t1"] == 21.0
    assert coordinator.data[THERMOMETER].measurement["t1"] == 5.0


async def test_poll_with_same_reading_takes_the_cloud(hass: HomeAssistant):
    """The cloud's reading of the same message has all values: it wins."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    coordinator.add_gateway_readings([_local(THERMO_HYGRO, 60, t1=21.0)])

    async def fetch(device_ids):
        return {THERMO_HYGRO: _cloud(THERMO_HYGRO, 60, t1=21.0, h=50)}

    api.async_fetch = fetch
    await coordinator.async_refresh()

    assert coordinator.data[THERMO_HYGRO].source != SOURCE_GATEWAY


async def test_poll_drops_old_gateway_reading(hass: HomeAssistant, freezer):
    """A gateway reading the cloud doesn't have stays while it's recent."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    coordinator.add_gateway_readings([_seen_ago(THERMO_HYGRO, timedelta(0))])

    async def fetch(device_ids):
        return {}

    api.async_fetch = fetch
    # Type 09: sends every 3.5 minutes, so recent for 21 minutes
    freezer.tick(timedelta(minutes=21) - timedelta(seconds=1))
    await coordinator.async_refresh()
    assert THERMO_HYGRO in coordinator.data
    freezer.tick(timedelta(seconds=1))
    await coordinator.async_refresh()
    assert THERMO_HYGRO not in coordinator.data


async def test_poll_never_takes_an_older_reading(hass: HomeAssistant, freezer):
    """However long ago a gateway sent its reading, an older one doesn't win.

    With forwarding off, the cloud keeps what it had before.
    """
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    newer = _seen_ago(THERMO_HYGRO, timedelta(0))
    older = dataclasses.replace(
        newer, last_seen=newer.last_seen - timedelta(hours=1), source=SOURCE_CLOUD
    )
    coordinator.add_gateway_readings([newer])
    freezer.tick(GATEWAY_FRESH * 2)

    async def fetch(device_ids):
        return {THERMO_HYGRO: older}

    api.async_fetch = fetch
    await coordinator.async_refresh()

    assert coordinator.data[THERMO_HYGRO] is newer


async def test_poll_keeps_event_sensor_reading(hass: HomeAssistant, freezer):
    """A sensor without a transmit period keeps the gateway's last reading.

    A rain gauge sends rarely while it's dry: its total mustn't fall back to
    an older value (that would count the rain twice in the statistics), nor
    disappear because the cloud has nothing recent.
    """
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(RAIN)
    heard = dataclasses.replace(
        _seen_ago(RAIN, timedelta(0)), measurement={"r": 38.7, "rf": 150}
    )
    coordinator.add_gateway_readings([heard])
    answers = [
        {
            RAIN: dataclasses.replace(
                heard,
                last_seen=heard.last_seen - timedelta(days=1),
                measurement={"r": 36.1, "rf": 140},
                source=SOURCE_CLOUD,
            )
        },
        {},
    ]

    async def fetch(device_ids):
        return answers.pop(0)

    api.async_fetch = fetch
    freezer.tick(timedelta(days=2))
    await coordinator.async_refresh()
    assert coordinator.data[RAIN] is heard
    await coordinator.async_refresh()
    assert coordinator.data[RAIN] is heard
    assert coordinator.is_current(RAIN)


async def test_heard_device_current_after_failed_poll(hass: HomeAssistant, freezer):
    """A device a gateway heard lately stays available when polls fail."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    coordinator.add_device(THERMOMETER)

    async def fail(device_ids):
        raise ApiError("HTTP 500")

    api.async_fetch = fail
    coordinator.add_gateway_readings([_local(THERMO_HYGRO, 0, t1=21.0)])
    await coordinator.async_refresh()

    assert coordinator.is_current(THERMO_HYGRO)
    assert not coordinator.is_current(THERMOMETER)
    freezer.tick(GATEWAY_FRESH - timedelta(seconds=1))
    assert coordinator.is_current(THERMO_HYGRO)
    freezer.tick(timedelta(seconds=1))
    assert not coordinator.is_current(THERMO_HYGRO)


async def test_removed_device_not_heard(hass: HomeAssistant):
    """Removing a device forgets that a gateway heard it."""
    api = MagicMock()
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)

    async def fail(device_ids):
        raise ApiError("HTTP 500")

    api.async_fetch = fail
    coordinator.add_gateway_readings([_local(THERMO_HYGRO, 0, t1=21.0)])
    await coordinator.async_refresh()
    coordinator.remove_device(THERMO_HYGRO)
    coordinator.add_device(THERMO_HYGRO)

    assert not coordinator.is_current(THERMO_HYGRO)


# --- Cloud polling off (only gateways) ---------------------------------------


def _seen_ago(device_id: str, age: timedelta) -> Reading:
    return Reading(
        device_id=device_id,
        measurement={"t1": 20.0},
        last_seen=dt_util.utcnow() - age,
        source=SOURCE_GATEWAY,
    )


async def test_polling_off_fetches_nothing(hass: HomeAssistant):
    """Polling off: updates keep the readings and refresh the entities."""
    api = MagicMock()
    fetched = []

    async def fetch(device_ids):
        fetched.append(device_ids)
        return {THERMO_HYGRO: _cloud(THERMO_HYGRO, 0, t1=20.0)}

    api.async_fetch = fetch
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    await coordinator.async_refresh()
    calls = []
    coordinator.async_add_listener(lambda: calls.append(1))

    await coordinator.async_set_polling(False)
    assert calls == [1]  # availability follows the new rule at once
    await coordinator.async_refresh()

    assert not coordinator.polling
    assert len(fetched) == 1
    assert coordinator.data[THERMO_HYGRO].measurement["t1"] == 20.0
    assert calls == [1, 1]
    await coordinator.async_shutdown()


async def test_polling_on_again_reads_at_once(hass: HomeAssistant):
    api = MagicMock()
    fetched = []

    async def fetch(device_ids):
        fetched.append(device_ids)
        return {}

    api.async_fetch = fetch
    coordinator = MobileAlertsCoordinator(hass, api)
    coordinator.add_device(THERMO_HYGRO)
    await coordinator.async_set_polling(True)  # no change: no request
    await coordinator.async_set_polling(False)
    await coordinator.async_set_polling(False)
    assert fetched == []

    await coordinator.async_set_polling(True)

    assert coordinator.polling
    assert fetched == [[THERMO_HYGRO]]
    await coordinator.async_shutdown()


@pytest.mark.parametrize(
    ("device_id", "fresh_for"),
    [
        (THERMO_HYGRO, timedelta(minutes=21)),  # type 09: 6 x 3.5 minutes
        ("030005AC99E2", timedelta(minutes=42)),  # type 03: 6 x 7 minutes
        ("120005AC99E2", timedelta(minutes=60)),  # type 12: 6 x 10 minutes
    ],
)
async def test_polling_off_current_while_recent(
    hass: HomeAssistant, freezer, device_id: str, fresh_for: timedelta
):
    """Polling off: current for 6 transmit periods of the sensor type."""
    coordinator = _offline_coordinator(hass)
    coordinator.add_device(device_id)
    coordinator.add_gateway_readings([_seen_ago(device_id, timedelta(0))])
    await coordinator.async_set_polling(False)

    freezer.tick(fresh_for - timedelta(seconds=1))
    assert coordinator.is_current(device_id)
    freezer.tick(timedelta(seconds=1))
    assert not coordinator.is_current(device_id)


@pytest.mark.parametrize(
    "device_id", [UNKNOWN, "100005AC99E2", "080005AC99E2", "150005AC99E2"]
)
async def test_polling_off_event_sensors_stay_current(
    hass: HomeAssistant, device_id: str
):
    """Sensors that send only on events (or of unknown type) don't expire.

    Also the rain sensor: a real one's messages while dry were days apart.
    """
    coordinator = _offline_coordinator(hass)
    coordinator.add_device(device_id)
    coordinator.add_readings({device_id: _seen_ago(device_id, timedelta(days=30))})
    await coordinator.async_set_polling(False)

    assert coordinator.is_current(device_id)


async def test_polling_off_ignores_failed_poll(hass: HomeAssistant, freezer):
    """Polling off: the reading's age counts, not a failed cloud read."""
    api = MagicMock()

    async def fail(device_ids):
        raise ApiError("HTTP 500")

    api.async_fetch = fail
    coordinator = MobileAlertsCoordinator(hass, api)
    device_id = "030005AC99E2"  # type 03: 6 x 7 minutes
    coordinator.add_device(device_id)
    coordinator.add_device(THERMOMETER)
    await coordinator.async_refresh()
    coordinator.add_gateway_readings([_seen_ago(device_id, timedelta(0))])
    freezer.tick(timedelta(minutes=25))
    assert not coordinator.is_current(device_id)  # polling: heard > 20 min ago

    await coordinator.async_set_polling(False)

    assert coordinator.is_current(device_id)
    assert not coordinator.is_current(THERMOMETER)  # no reading at all


async def test_polling_off_reading_without_time(hass: HomeAssistant):
    coordinator = _offline_coordinator(hass)
    coordinator.add_device(THERMO_HYGRO)
    coordinator.add_readings({THERMO_HYGRO: _reading(THERMO_HYGRO)})
    await coordinator.async_set_polling(False)

    assert coordinator.is_current(THERMO_HYGRO)
