"""Tests for the hub entry at runtime: its devices, polling, YAML next to it."""

import logging
from types import MappingProxyType
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.mobile_alerts.const import DOMAIN, SUBENTRY_DEVICE
from custom_components.mobile_alerts.coordinator import (
    MobileAlertsCoordinator,
    async_keep_pending_readings,
)
from custom_components.mobile_alerts.models import Reading
from tests.registry_helpers import device_subentries, get_device
from tests.setup_helpers import (
    entity_id_for,
    hub_entry,
    poll,
    setup_hub,
    setup_yaml,
    subentry_for,
)

ROOM_CLIMATE = "090005AC99E3"  # MA10230
PRESSURE = "090005AC99E4"  # MA10238
WIND = "0B0005AC99E6"  # MA10660
WATER = "107EEEB46F02"  # MA10300 or MA10350


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


def _track_unavailable(hass: HomeAssistant) -> list[str]:
    """Entities that become unavailable from now on (a reload does that too)."""
    unavailable: list[str] = []

    @callback
    def _changed(event: Event) -> None:
        new_state = event.data["new_state"]
        if new_state is not None and new_state.state == STATE_UNAVAILABLE:
            unavailable.append(new_state.entity_id)

    hass.bus.async_listen(EVENT_STATE_CHANGED, _changed)
    return unavailable


def _device(device_id: str, model_id: str) -> ConfigSubentry:
    return ConfigSubentry(
        data=MappingProxyType({"device_id": device_id, "model_id": model_id}),
        subentry_type=SUBENTRY_DEVICE,
        title=f"Dev {device_id}",
        unique_id=device_id,
    )


def _requests_since(mock_api, before: int) -> list[list[str]]:
    return [r["deviceids"] for r in list(mock_api.state.requests)[before:]]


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
    """Removing a subentry removes its entities and device; it's not polled.

    No reload, no request.
    """
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))
    coordinator = entry.runtime_data.coordinator
    entity_id = entity_id_for(hass, f"{WIND}ws")
    unavailable = _track_unavailable(hass)
    before = len(mock_api.state.requests)

    hass.config_entries.async_remove_subentry(
        entry, subentry_for(entry, WIND).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert er.async_get(hass).async_get(entity_id) is None
    assert hass.states.get(entity_id) is None
    assert get_device(hass, WIND, entry.entry_id) is None
    assert _requests_since(mock_api, before) == []
    assert entry.runtime_data.coordinator is coordinator
    assert unavailable == []
    assert await poll(hass, mock_api) == [ROOM_CLIMATE]
    assert hass.states.get(entity_id_for(hass, f"{ROOM_CLIMATE}t1")).state != (
        "unavailable"
    )


async def test_add_device_without_reload(hass: HomeAssistant, mock_api):
    """A device added without the dialog's reading: one request for it alone.

    The other devices keep their values, and from then on all are polled.
    """
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    coordinator = entry.runtime_data.coordinator
    unavailable = _track_unavailable(hass)
    before = len(mock_api.state.requests)

    hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _requests_since(mock_api, before) == [[WIND]]
    entity = er.async_get(hass).async_get(entity_id_for(hass, f"{WIND}ws"))
    assert entity.config_subentry_id == subentry_for(entry, WIND).subentry_id
    assert hass.states.get(entity.entity_id).state != "unavailable"
    assert entry.runtime_data.coordinator is coordinator
    assert unavailable == []
    assert await poll(hass, mock_api) == [ROOM_CLIMATE, WIND]


async def test_add_several_devices_at_once(hass: HomeAssistant, mock_api):
    """Devices added one right after the other: one request reads them."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    before = len(mock_api.state.requests)

    hass.config_entries.async_add_subentry(entry, _device(PRESSURE, "MA10238"))
    hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _requests_since(mock_api, before) == [[PRESSURE, WIND]]
    for unique_id in (f"{PRESSURE}ap", f"{WIND}ws"):
        assert hass.states.get(entity_id_for(hass, unique_id)).state != "unavailable"


async def test_add_device_when_cloud_fails(hass: HomeAssistant, mock_api, caplog):
    """The new device can't be read: its entities are there, unavailable
    until the next poll; the other devices keep their values."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    mock_api.state.mode = "http500"

    hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert f"Could not read the new devices {WIND} now" in caplog.text
    wind = entity_id_for(hass, f"{WIND}ws")
    assert hass.states.get(wind).state == "unavailable"
    assert (
        hass.states.get(entity_id_for(hass, f"{ROOM_CLIMATE}t1")).state != "unavailable"
    )
    mock_api.state.mode = "ok"
    assert await poll(hass, mock_api) == [ROOM_CLIMATE, WIND]
    assert hass.states.get(wind).state != "unavailable"


async def test_add_device_unexpected_error(hass: HomeAssistant, mock_api, caplog):
    """An unexpected error reading the new device: its entities are added
    anyway, unavailable until the next poll."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    with patch.object(
        MobileAlertsCoordinator, "async_fetch_devices", side_effect=KeyError("x")
    ):
        hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert f"Unexpected error reading the new devices {WIND}" in caplog.text
    wind = entity_id_for(hass, f"{WIND}ws")
    assert hass.states.get(wind).state == "unavailable"
    assert await poll(hass, mock_api) == [ROOM_CLIMATE, WIND]
    assert hass.states.get(wind).state != "unavailable"


async def test_dialog_readings_kept_before_the_request(hass: HomeAssistant, mock_api):
    """Devices with and without the dialog's reading added at once: the
    dialog's readings are kept before the others are requested, so a poll
    ending meanwhile isn't overwritten with them."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    coordinator = entry.runtime_data.coordinator
    handed = Reading(device_id=PRESSURE, measurement={"t1": 20.0, "h": 50, "ap": 1000})
    async_keep_pending_readings(hass, [(handed, dt_util.utcnow())])
    original = MobileAlertsCoordinator.async_fetch_devices
    seen_when_requesting = []

    async def fetch(self, device_ids):
        seen_when_requesting.append(self.get_reading(PRESSURE))
        await original(self, device_ids)

    with patch.object(MobileAlertsCoordinator, "async_fetch_devices", fetch):
        hass.config_entries.async_add_subentry(entry, _device(PRESSURE, "MA10238"))
        hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
        await hass.async_block_till_done(wait_background_tasks=True)

    assert seen_when_requesting == [handed]
    assert coordinator.get_reading(PRESSURE) is handed
    assert coordinator.get_reading(WIND) is not None


async def test_device_added_while_hub_sets_up(hass: HomeAssistant, mock_api, caplog):
    """A device added while the hub waits for the cloud at setup (before its
    listener exists): the hub starts over, and the device is polled once."""
    entry = hub_entry((ROOM_CLIMATE, "MA10230"))
    entry.add_to_hass(hass)
    original = MobileAlertsCoordinator.async_config_entry_first_refresh
    added = []

    async def first_refresh(self):
        if not added:
            added.append(True)
            hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
        await original(self)

    with patch.object(
        MobileAlertsCoordinator, "async_config_entry_first_refresh", first_refresh
    ):
        # Returns before the hub is loaded again: the reload has begun
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator.device_ids == [ROOM_CLIMATE, WIND]
    assert hass.states.get(entity_id_for(hass, f"{WIND}ws")).state != "unavailable"
    # A later change doesn't add its entities a second time
    hass.config_entries.async_update_subentry(
        entry, subentry_for(entry, ROOM_CLIMATE), title="Kitchen"
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "already exists" not in caplog.text
    assert await poll(hass, mock_api) == [ROOM_CLIMATE, WIND]


async def test_rename_device(hass: HomeAssistant, mock_api):
    """A new name renames the device and its entities; no request, no reload."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    coordinator = entry.runtime_data.coordinator
    entity_id = entity_id_for(hass, f"{ROOM_CLIMATE}t1")
    before = len(mock_api.state.requests)

    hass.config_entries.async_update_subentry(
        entry, subentry_for(entry, ROOM_CLIMATE), title="Kitchen"
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert get_device(hass, ROOM_CLIMATE, entry.entry_id).name == "Kitchen"
    assert hass.states.get(entity_id).name.startswith("Kitchen ")
    assert entity_id == entity_id_for(hass, f"{ROOM_CLIMATE}t1")  # kept
    assert _requests_since(mock_api, before) == []
    assert entry.runtime_data.coordinator is coordinator


async def test_rename_keeps_name_given_in_device_settings(
    hass: HomeAssistant, mock_api
):
    """A name the user gave the device in its settings stays in front."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    device = get_device(hass, ROOM_CLIMATE, entry.entry_id)
    dr.async_get(hass).async_update_device(device.id, name_by_user="Mine")

    hass.config_entries.async_update_subentry(
        entry, subentry_for(entry, ROOM_CLIMATE), title="Kitchen"
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    device = get_device(hass, ROOM_CLIMATE, entry.entry_id)
    assert (device.name_by_user, device.name) == ("Mine", "Kitchen")
    state = hass.states.get(entity_id_for(hass, f"{ROOM_CLIMATE}t1"))
    assert state.name.startswith("Mine ")


async def test_model_change_reloads(hass: HomeAssistant, mock_api):
    """Another model means other entities: the hub reloads."""
    entry = await setup_hub(hass, (WATER, "MA10300"))
    coordinator = entry.runtime_data.coordinator

    hass.config_entries.async_update_subentry(
        entry,
        subentry_for(entry, WATER),
        data={"device_id": WATER, "model_id": "MA10350"},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.coordinator is not coordinator
    assert hass.states.get(entity_id_for(hass, f"{WATER}water")).state != (
        "unavailable"
    )


async def test_model_change_deletes_entities_of_old_model(
    hass: HomeAssistant, mock_api
):
    """Entities the new model doesn't have are deleted; entities left over
    from elsewhere, and those both models have, stay."""
    entry = await setup_hub(hass, (WATER, "MA10300"))
    registry = er.async_get(hass)
    t2 = entity_id_for(hass, f"{WATER}t2")
    t1 = entity_id_for(hass, f"{WATER}t1")
    leftover = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{WATER}old",
        config_entry=entry,
        config_subentry_id=subentry_for(entry, WATER).subentry_id,
    )

    hass.config_entries.async_update_subentry(
        entry,
        subentry_for(entry, WATER),
        data={"device_id": WATER, "model_id": "MA10350"},
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert registry.async_get(t2) is None
    assert hass.states.get(t2) is None
    assert entity_id_for(hass, f"{WATER}t1") == t1
    assert registry.async_get(leftover.entity_id) is not None
    assert hass.states.get(entity_id_for(hass, f"{WATER}water")).state != (
        "unavailable"
    )


async def test_device_added_after_failed_poll(hass: HomeAssistant, mock_api):
    """The last poll failed, then a device is added with fresh readings: it
    shows them; the others stay unavailable until the next good poll."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    room = entity_id_for(hass, f"{ROOM_CLIMATE}t1")
    mock_api.state.mode = "http500"
    await poll(hass, mock_api)
    assert hass.states.get(room).state == "unavailable"
    mock_api.state.mode = "ok"

    hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    wind = entity_id_for(hass, f"{WIND}ws")
    assert hass.states.get(wind).state != "unavailable"
    assert hass.states.get(room).state == "unavailable"
    await poll(hass, mock_api)
    assert hass.states.get(room).state != "unavailable"
    assert hass.states.get(wind).state != "unavailable"


async def test_device_removed_and_added_again_at_once(hass: HomeAssistant, mock_api):
    """Removed and added again in one go: the hub reloads, the device works."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))
    coordinator = entry.runtime_data.coordinator

    hass.config_entries.async_remove_subentry(
        entry, subentry_for(entry, WIND).subentry_id
    )
    hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.coordinator is not coordinator
    entity = er.async_get(hass).async_get(entity_id_for(hass, f"{WIND}ws"))
    assert entity.config_subentry_id == subentry_for(entry, WIND).subentry_id
    assert hass.states.get(entity.entity_id).state != "unavailable"


async def test_device_removed_then_added_again(hass: HomeAssistant, mock_api):
    """Removed, and later added again: back with its entity IDs, no reload."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"), (WIND, "MA10660"))
    coordinator = entry.runtime_data.coordinator
    entity_id = entity_id_for(hass, f"{WIND}ws")
    hass.config_entries.async_remove_subentry(
        entry, subentry_for(entry, WIND).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    hass.config_entries.async_add_subentry(entry, _device(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_id_for(hass, f"{WIND}ws") == entity_id
    entity = er.async_get(hass).async_get(entity_id)
    assert entity.config_subentry_id == subentry_for(entry, WIND).subentry_id
    assert hass.states.get(entity_id).state != "unavailable"
    assert entry.runtime_data.coordinator is coordinator


async def test_other_hub_changes_change_nothing(hass: HomeAssistant, mock_api):
    """Changes that aren't about devices (e.g. the hub's title): nothing."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    coordinator = entry.runtime_data.coordinator
    before = len(mock_api.state.requests)

    hass.config_entries.async_update_entry(entry, title="My sensors")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert _requests_since(mock_api, before) == []
    assert entry.runtime_data.coordinator is coordinator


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


async def test_yaml_polls_on_without_the_hub(hass: HomeAssistant, mock_api):
    """YAML devices have their own coordinator: unloading the hub doesn't stop it."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    await setup_yaml(hass, [{"device_id": PRESSURE, "name": "Yaml", "type": "ap"}])

    await hass.config_entries.async_unload(entry.entry_id)

    assert await poll(hass, mock_api) == [PRESSURE]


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
