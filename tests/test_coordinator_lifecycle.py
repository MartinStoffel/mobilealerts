"""Lifecycle of the shared coordinator (one per phone id, shared by device entries).

Regression tests for:
- bug 1: the coordinator was bound to the entry that created it; unloading,
  reloading, disabling or renaming that entry froze all other devices.
- bug 2: entries set up in parallel could create several coordinators.
- bug 3: removed devices stayed in the poll; the coordinator never stopped.
- bug 7: API errors during setup left the entry loaded without entities and
  without a retry.
"""

from datetime import timedelta

import pytest
from homeassistant.components.sensor import DATA_COMPONENT as SENSOR_COMPONENT
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.mobile_alerts.const import (
    DOMAIN,
    SCAN_INTERVAL_OVERRIDE_ENV,
    UI_DEVICES_PHONE_ID,
)

THERMOMETER = "090005AC99E1"  # MA10100
THERMO_HYGRO = "090005AC99E2"  # MA10300
CONTACT = "1200099803A1"  # MA10800
MODELS = {THERMOMETER: "MA10100", THERMO_HYGRO: "MA10300", CONTACT: "MA10800"}
TEMPERATURE_ENTITY = {
    THERMOMETER: "sensor.dev_090005ac99e1_temperature_t1",
    THERMO_HYGRO: "sensor.dev_090005ac99e2_temperature_t1",
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""


@pytest.fixture(autouse=True)
def default_poll_interval(monkeypatch):
    """Poll every 10 minutes, whatever the test shell sets."""
    monkeypatch.delenv(SCAN_INTERVAL_OVERRIDE_ENV, raising=False)


@pytest.fixture
async def unload_all(hass: HomeAssistant):
    """Unload every entry at the end, so no coordinator timer lingers."""
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


def _entry(device_id: str) -> MockConfigEntry:
    """A config entry as the 2.3.x config flow creates it."""
    title = f"Dev {device_id}"
    return MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=device_id,
        title=title,
        data={
            "device_id": device_id,
            "name": title,
            "model_id": MODELS[device_id],
            "phone_id": UI_DEVICES_PHONE_ID,
        },
    )


async def _add_one_by_one(hass: HomeAssistant, *device_ids: str) -> list:
    """Add and set up entries in order, so the first one creates the coordinator."""
    entries = []
    for device_id in device_ids:
        entry = _entry(device_id)
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entries.append(entry)
    return entries


async def _poll(hass: HomeAssistant, mock_api) -> list[str] | None:
    """Let one poll interval pass; return the device ids of the poll request."""
    before = len(mock_api.state.requests)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10, seconds=1))
    # Coordinator refreshes run as background tasks
    await hass.async_block_till_done(wait_background_tasks=True)
    new_requests = list(mock_api.state.requests)[before:]
    return new_requests[-1]["deviceids"] if new_requests else None


def _coordinators(hass: HomeAssistant) -> dict:
    return hass.data[DOMAIN].get("coordinators", {})


async def test_parallel_setup_shares_one_coordinator(
    hass: HomeAssistant, mock_api, unload_all
):
    """Entries set up together share one coordinator and one request (bug 2)."""
    entries = [_entry(device_id) for device_id in MODELS]
    for entry in entries:
        entry.add_to_hass(hass)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert len(_coordinators(hass)) == 1
    coordinator = _coordinators(hass)[UI_DEVICES_PHONE_ID]
    by_entry = hass.data[DOMAIN]["coordinators_by_entry"]
    assert all(by_entry[entry.entry_id] is coordinator for entry in entries)
    assert sorted(await _poll(hass, mock_api)) == sorted(MODELS)


@pytest.mark.parametrize("action", ["reload", "disable", "remove"])
async def test_first_entry_gone_others_keep_polling(
    hass: HomeAssistant, mock_api, unload_all, action
):
    """The entry that created the coordinator can go away (bugs 1 and 3)."""
    first, second, third = await _add_one_by_one(hass, *MODELS)

    if action == "reload":
        assert await hass.config_entries.async_reload(first.entry_id)
        expected = [THERMO_HYGRO, CONTACT, THERMOMETER]
    elif action == "disable":
        await hass.config_entries.async_set_disabled_by(
            first.entry_id, ConfigEntryDisabler.USER
        )
        expected = [THERMO_HYGRO, CONTACT]
    else:
        await hass.config_entries.async_remove(first.entry_id)
        expected = [THERMO_HYGRO, CONTACT]
    await hass.async_block_till_done()

    assert await _poll(hass, mock_api) == expected
    state = hass.states.get(TEMPERATURE_ENTITY[THERMO_HYGRO])
    assert state.state not in ("unavailable", "unknown")
    assert second.state is third.state is ConfigEntryState.LOADED


async def test_rename_reloads_without_freezing_others(
    hass: HomeAssistant, mock_api, unload_all
):
    """Renaming an entry reloads it; the other devices keep polling (bug 1)."""
    first, _ = await _add_one_by_one(hass, THERMOMETER, THERMO_HYGRO)

    hass.config_entries.async_update_entry(first, title="Renamed")
    await hass.async_block_till_done()

    assert await _poll(hass, mock_api) == [THERMO_HYGRO, THERMOMETER]


async def test_disable_and_enable_again(hass: HomeAssistant, mock_api, unload_all):
    """A re-enabled device is polled again."""
    _, second = await _add_one_by_one(hass, THERMOMETER, THERMO_HYGRO)

    await hass.config_entries.async_set_disabled_by(
        second.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert await _poll(hass, mock_api) == [THERMOMETER]

    await hass.config_entries.async_set_disabled_by(second.entry_id, None)
    await hass.async_block_till_done()
    assert await _poll(hass, mock_api) == [THERMOMETER, THERMO_HYGRO]
    assert hass.states.get(TEMPERATURE_ENTITY[THERMO_HYGRO]) is not None


async def test_last_entry_shuts_coordinator_down(
    hass: HomeAssistant, mock_api, unload_all
):
    """Without devices the coordinator stops; a new entry starts a new one (bug 3)."""
    (entry,) = await _add_one_by_one(hass, THERMOMETER)
    old_coordinator = _coordinators(hass)[UI_DEVICES_PHONE_ID]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert _coordinators(hass) == {}
    assert await _poll(hass, mock_api) is None

    await _add_one_by_one(hass, THERMO_HYGRO)
    assert _coordinators(hass)[UI_DEVICES_PHONE_ID] is not old_coordinator
    assert await _poll(hass, mock_api) == [THERMO_HYGRO]


async def test_api_error_during_setup_is_retried(
    hass: HomeAssistant, mock_api, unload_all
):
    """An API error at setup means "retrying setup", then recovery (bug 7)."""
    mock_api.state.mode = "http500"
    entry = _entry(THERMOMETER)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _coordinators(hass) == {}  # Released again
    assert hass.states.get(TEMPERATURE_ENTITY[THERMOMETER]) is None

    mock_api.state.mode = "ok"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(TEMPERATURE_ENTITY[THERMOMETER]) is not None


async def _setup_yaml(hass: HomeAssistant) -> None:
    """Set up a YAML sensor platform now (at startup HA does this from YAML).

    Through the sensor component, because it may already be loaded by a UI
    entry, and then async_setup_component would not set up YAML platforms.
    """
    assert await async_setup_component(hass, "sensor", {})
    await hass.data[SENSOR_COMPONENT].async_setup_platform(
        DOMAIN,
        {
            "platform": DOMAIN,
            "devices": [{"device_id": CONTACT, "name": "Door", "type": "w"}],
        },
    )
    await hass.async_block_till_done()


@pytest.mark.parametrize("yaml_first", [True, False])
async def test_yaml_device_shares_coordinator(
    hass: HomeAssistant, mock_api, unload_all, yaml_first
):
    """YAML devices without phone id join the UI coordinator in any order."""
    if yaml_first:
        await _setup_yaml(hass)
        (entry,) = await _add_one_by_one(hass, THERMOMETER)
    else:
        (entry,) = await _add_one_by_one(hass, THERMOMETER)
        await _setup_yaml(hass)

    assert len(_coordinators(hass)) == 1
    assert sorted(await _poll(hass, mock_api)) == sorted([CONTACT, THERMOMETER])

    # The YAML device keeps the coordinator alive when the UI entry goes
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await _poll(hass, mock_api) == [CONTACT]
