"""Entity states in Home Assistant: availability, battery, adding a device.

Regression tests, over HTTP against tests/mock_api_server.py, for:
- bug 4: adding a device in the UI replaced the stored readings of all other
  devices with the new device's reading.
- bug 5: entities ignored their own "no value" flag; a device missing from
  the response showed "unknown" instead of unavailable.
- bug 8: the battery sensor always showed "OK".
- bug 9: a configured key that the device doesn't report (YAML type t2 on a
  thermometer with only t1) logged "Invalid value ... unknown" on every poll.
"""

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.mobile_alerts.const import DOMAIN, UI_DEVICES_PHONE_ID
from tests.setup_helpers import (
    entity_id_for,
    entry_states,
    poll,
    setup_one_by_one,
    ui_entry,
)

THERMOMETER = "090005AC99E1"  # MA10100, reports t1 only
THERMO_HYGRO = "090005AC99E2"  # MA10300
ROOM_CLIMATE = "090005AC99E3"  # MA10230


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""


def _unavailable(states: dict[str, str]) -> list[str]:
    return [
        entity_id for entity_id, state in states.items() if state == STATE_UNAVAILABLE
    ]


async def test_device_missing_from_response(hass: HomeAssistant, mock_api, unload_all):
    """Only the missing device's entities go unavailable, and come back (bug 5)."""
    room, other = await setup_one_by_one(
        hass, ui_entry(ROOM_CLIMATE, "MA10230"), ui_entry(THERMO_HYGRO, "MA10300")
    )
    assert not _unavailable(entry_states(hass, room) | entry_states(hass, other))

    mock_api.state.dropped.add(ROOM_CLIMATE)
    await poll(hass, mock_api)

    room_states = entry_states(hass, room)
    assert room_states  # temperature, humidity, battery, last seen
    assert _unavailable(room_states) == list(room_states)
    assert not _unavailable(entry_states(hass, other))

    mock_api.state.dropped.discard(ROOM_CLIMATE)
    await poll(hass, mock_api)

    assert not _unavailable(entry_states(hass, room))


async def test_failed_poll_and_recovery(hass: HomeAssistant, mock_api, unload_all):
    """A failed poll makes all entities unavailable; the next good one fixes it."""
    (entry,) = await setup_one_by_one(hass, ui_entry(THERMO_HYGRO, "MA10300"))

    mock_api.state.mode = "success_false"
    await poll(hass, mock_api)
    states = entry_states(hass, entry)
    assert _unavailable(states) == list(states)

    mock_api.state.mode = "ok"
    await poll(hass, mock_api)
    assert not _unavailable(entry_states(hass, entry))


async def test_low_battery(hass: HomeAssistant, mock_api, unload_all):
    """The battery sensor follows the API's low-battery flag (bug 8)."""
    await setup_one_by_one(hass, ui_entry(ROOM_CLIMATE, "MA10230"))
    battery = entity_id_for(hass, f"{ROOM_CLIMATE}_battery")
    assert hass.states.get(battery).state == "OK"

    mock_api.state.low_battery.add(ROOM_CLIMATE)
    await poll(hass, mock_api)
    assert hass.states.get(battery).state == "Low"

    mock_api.state.low_battery.discard(ROOM_CLIMATE)
    await poll(hass, mock_api)
    assert hass.states.get(battery).state == "OK"


async def test_adding_a_device_keeps_other_readings(
    hass: HomeAssistant, mock_api, unload_all
):
    """Adding a device in the UI leaves the other devices' readings alone (bug 4)."""
    (existing,) = await setup_one_by_one(hass, ui_entry(THERMO_HYGRO, "MA10300"))

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
        data={CONF_DEVICE_ID: ROOM_CLIMATE, CONF_NAME: "Room"},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY

    coordinator = hass.data[DOMAIN]["coordinators"][UI_DEVICES_PHONE_ID]
    assert coordinator.get_reading(THERMO_HYGRO) is not None
    assert coordinator.get_reading(ROOM_CLIMATE) is not None
    # Entities re-read the stored readings, as they do on every update
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert not _unavailable(entry_states(hass, existing))


async def test_yaml_key_the_device_does_not_report(
    hass: HomeAssistant, mock_api, caplog
):
    """YAML type t2 on a thermometer: unavailable, no warning per poll (bug 9)."""
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {
                    "platform": DOMAIN,
                    "devices": [
                        {"device_id": THERMOMETER, "name": "Fake T1", "type": "t1"},
                        {"device_id": THERMOMETER, "name": "Fake T2", "type": "t2"},
                    ],
                }
            ]
        },
    )
    await hass.async_block_till_done()
    t1 = entity_id_for(hass, f"{THERMOMETER}t1")
    t2 = entity_id_for(hass, f"{THERMOMETER}t2")

    for _ in range(2):
        await poll(hass, mock_api)
        assert hass.states.get(t1).state != STATE_UNAVAILABLE
        assert hass.states.get(t2).state == STATE_UNAVAILABLE

    assert "Invalid value" not in caplog.text
