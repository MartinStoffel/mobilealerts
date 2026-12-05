"""Tests for the hub entry at runtime: its devices, polling, YAML next to it."""

import logging
from types import MappingProxyType

import pytest
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.mobile_alerts.const import DOMAIN, SUBENTRY_DEVICE
from tests.registry_helpers import device_subentries, get_device
from tests.setup_helpers import (
    entity_id_for,
    hub_entry,
    poll,
    setup_hub,
    setup_one_by_one,
    setup_yaml,
    subentry_for,
    ui_entry,
)

ROOM_CLIMATE = "090005AC99E3"  # MA10230
PRESSURE = "090005AC99E4"  # MA10238
WIND = "0B0005AC99E6"  # MA10660


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


async def test_entities_belong_to_their_subentry(hass: HomeAssistant, mock_api):
    """Each device's entities and device registry entry hang on its subentry."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))
    registry = er.async_get(hass)

    for device_id, unique_ids in (
        (ROOM_CLIMATE, ["t1", "h", "_battery", "_last_seen"]),
        (WIND, ["ws", "wg", "wd", "wd_degrees", "_battery", "_last_seen"]),
    ):
        subentry_id = subentry_for(entry, device_id).subentry_id
        device = get_device(hass, device_id, entry.entry_id)
        assert device is not None
        assert device_subentries(device, entry.entry_id) == {subentry_id}
        assert device.name == f"Dev {device_id}"
        for suffix in unique_ids:
            entity = registry.async_get(entity_id_for(hass, device_id + suffix))
            assert entity.config_entry_id == entry.entry_id
            assert entity.config_subentry_id == subentry_id
            assert entity.device_id == device.id
            assert hass.states.get(entity.entity_id).state != "unavailable"


async def test_one_request_per_poll(hass: HomeAssistant, mock_api):
    """All devices of the hub are read in one request."""
    await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))
    assert len(mock_api.state.requests) == 1  # setup

    assert await poll(hass, mock_api) == [ROOM_CLIMATE, WIND]
    assert len(mock_api.state.requests) == 2


async def test_hub_without_devices(hass: HomeAssistant, mock_api):
    """A hub whose devices were all removed loads and makes no requests."""
    entry = await setup_hub(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert await poll(hass, mock_api) is None


async def test_remove_device(hass: HomeAssistant, mock_api):
    """Removing a subentry removes its entities and device; it's not polled."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))
    entity_id = entity_id_for(hass, f"{WIND}ws")

    hass.config_entries.async_remove_subentry(
        entry, subentry_for(entry, WIND).subentry_id
    )
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(entity_id) is None
    assert get_device(hass, WIND, entry.entry_id) is None
    assert await poll(hass, mock_api) == [ROOM_CLIMATE]
    assert hass.states.get(entity_id_for(hass, f"{ROOM_CLIMATE}t1")).state != (
        "unavailable"
    )


async def test_burst_of_changes_reloads_once(hass: HomeAssistant, mock_api):
    """Devices added one right after the other: one reload reads them all."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    before = len(mock_api.state.requests)

    for device_id, model_id in ((PRESSURE, "MA10238"), (WIND, "MA10660")):
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data=MappingProxyType({"device_id": device_id, "model_id": model_id}),
                subentry_type=SUBENTRY_DEVICE,
                title=f"Dev {device_id}",
                unique_id=device_id,
            ),
        )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert [r["deviceids"] for r in list(mock_api.state.requests)[before:]] == [
        [ROOM_CLIMATE, PRESSURE, WIND]
    ]
    assert hass.states.get(entity_id_for(hass, f"{WIND}ws")).state != "unavailable"

    # A later change gets its own reload
    hass.config_entries.async_remove_subentry(
        entry, subentry_for(entry, PRESSURE).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_api.state.requests[-1]["deviceids"] == [ROOM_CLIMATE, WIND]
    assert len(mock_api.state.requests) == before + 2


async def test_setup_retried_when_cloud_fails(hass: HomeAssistant, mock_api):
    """No answer at setup: HA retries, and the hub recovers by itself."""
    mock_api.state.mode = "http500"
    entry = hub_entry((ROOM_CLIMATE, "MA10230"))
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY

    mock_api.state.mode = "ok"
    await poll(hass, mock_api)  # the retry is due within 10 minutes

    assert entry.state is ConfigEntryState.LOADED


async def test_unload_stops_polling(hass: HomeAssistant, mock_api):
    """An unloaded (e.g. disabled) hub polls no more."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    await hass.config_entries.async_unload(entry.entry_id)

    assert await poll(hass, mock_api) is None


async def test_old_device_entries_next_to_hub(hass: HomeAssistant, mock_api):
    """2.x device entries keep their own coordinator until the migration."""
    (old,) = await setup_one_by_one(hass, ui_entry(PRESSURE, "MA10238"))
    hub = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    assert old.state is ConfigEntryState.LOADED
    assert hub.state is ConfigEntryState.LOADED
    for unique_id in (f"{PRESSURE}t1", f"{ROOM_CLIMATE}t1"):
        assert hass.states.get(entity_id_for(hass, unique_id)).state != "unavailable"


async def test_yaml_skips_hub_devices(hass: HomeAssistant, mock_api, caplog):
    """A device in the hub and in YAML: the hub wins, the YAML item is skipped."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    with caplog.at_level(logging.WARNING):
        await setup_yaml(
            hass, [{"device_id": ROOM_CLIMATE, "name": "Yaml", "type": "t1"}]
        )

    assert "configured in both YAML" in caplog.text
    assert "does not generate unique IDs" not in caplog.text
    entity = er.async_get(hass).async_get(entity_id_for(hass, f"{ROOM_CLIMATE}t1"))
    assert entity.config_entry_id == entry.entry_id


async def test_moving_from_yaml_keeps_entity_ids(hass: HomeAssistant, mock_api):
    """A device removed from YAML and added to the hub keeps its entity IDs."""
    registry = er.async_get(hass)
    # What a YAML entity leaves behind once it's removed from YAML
    yaml_entity = registry.async_get_or_create(
        "sensor", DOMAIN, f"{ROOM_CLIMATE}t1", suggested_object_id="temperature_t1"
    )
    assert yaml_entity.config_entry_id is None

    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    entity = registry.async_get(yaml_entity.entity_id)
    assert entity.entity_id == "sensor.temperature_t1"
    assert entity.config_entry_id == entry.entry_id
    assert entity.config_subentry_id == subentry_for(entry, ROOM_CLIMATE).subentry_id
    assert hass.states.get(entity.entity_id).state != "unavailable"


async def test_dump_raw_response_includes_hub(hass: HomeAssistant, mock_api):
    """The dump action returns the hub's devices."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))

    response = await hass.services.async_call(
        DOMAIN, "dump_raw_response", {}, blocking=True, return_response=True
    )

    assert response["success"] is True
    devices = response["data"][entry.entry_id]["devices"]
    assert [device["deviceid"] for device in devices] == [ROOM_CLIMATE, WIND]
