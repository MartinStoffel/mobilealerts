"""Upgrade contract: what existing 2.3.x installations keep across upgrades.

Users update in place. For every UI-configured device, the entity registry
entries must be updated, never recreated: same registry id, entity_id,
unique_id, sensor domain and device, and the user's customizations stay.
Units and state classes must not change, so long-term statistics continue.

CONTRACT below is the hand-checked state that 2.3.2 creates. Never edit it
to make a test pass: a difference means users lose entities, history,
automations or customizations. (Entries are created in 2.3.2's format and
set up with the current code, which is exactly what an upgrade does.)

3.0 moves the devices into one hub entry (migration.py): which config entry
and subentry an entity or device belongs to is the only thing that changes,
and the tests check that it's the hub and the device's subentry.
"""

from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mobile_alerts.const import CONFIG_ENTRY_VERSION, DOMAIN
from tests.registry_helpers import (
    all_devices,
    device_config_entries,
    device_subentries,
    get_device,
)
from tests.setup_helpers import subentry_for

CELSIUS = "°C"
PERCENT = "%"
KMH = "km/h"  # The API reports m/s; HA's metric unit system shows km/h.
DEGREES = "°"
MEASUREMENT = "measurement"

# device_id -> config entry (title, data as 2.3.x stored it) and the entities
# 2.3.2 registers for it: unique_id -> (entity_id, unit, state_class).
CONTRACT: dict[str, dict[str, Any]] = {
    # Entries created by the 2.3.x config flow (model id stored in "model_id")
    "030005AC99E8": {
        "title": "Living Room",
        "data": {"model_id": "MA10200", "phone_id": "ui_devices"},
        "entities": {
            "030005AC99E8t1": (
                "sensor.living_room_temperature_t1",
                CELSIUS,
                MEASUREMENT,
            ),
            "030005AC99E8h": ("sensor.living_room_humidity", PERCENT, MEASUREMENT),
            "030005AC99E8_battery": ("sensor.living_room_battery", None, None),
            "030005AC99E8_last_seen": ("sensor.living_room_last_seen", None, None),
        },
    },
    "107EEEB46F02": {
        "title": "Basement",
        "data": {"model_id": "MA10350", "phone_id": "ui_devices"},
        "entities": {
            "107EEEB46F02t1": ("sensor.basement_temperature_t1", CELSIUS, MEASUREMENT),
            "107EEEB46F02h": ("sensor.basement_humidity", PERCENT, MEASUREMENT),
            # t2 is the water flag on this model: key "water", domain sensor
            "107EEEB46F02water": ("sensor.basement_moisture", None, None),
            "107EEEB46F02_battery": ("sensor.basement_battery", None, None),
            "107EEEB46F02_last_seen": ("sensor.basement_last_seen", None, None),
        },
    },
    "0B0005AC99E6": {
        "title": "Roof Wind",
        "data": {"model_id": "MA10660", "phone_id": "ui_devices"},
        "entities": {
            "0B0005AC99E6ws": ("sensor.roof_wind_wind_speed", KMH, MEASUREMENT),
            "0B0005AC99E6wg": ("sensor.roof_wind_wind_gust", KMH, MEASUREMENT),
            "0B0005AC99E6wd": ("sensor.roof_wind_wind_direction", None, None),
            "0B0005AC99E6wd_degrees": (
                "sensor.roof_wind_wind_direction_degrees",
                DEGREES,
                MEASUREMENT,
            ),
            "0B0005AC99E6_battery": ("sensor.roof_wind_battery", None, None),
            "0B0005AC99E6_last_seen": ("sensor.roof_wind_last_seen", None, None),
        },
    },
    "1200099803A1": {
        "title": "Front Door",
        "data": {"model_id": "MA10800", "phone_id": "ui_devices"},
        "entities": {
            # The contact entity has no name of its own, so it uses the device name
            "1200099803A1w": ("sensor.front_door", None, None),
            "1200099803A1_battery": ("sensor.front_door_battery", None, None),
            "1200099803A1_last_seen": ("sensor.front_door_last_seen", None, None),
        },
    },
    "180005AC99E7": {
        "title": "Freezer Power",
        "data": {"model_id": "MA10870", "phone_id": "ui_devices"},
        "entities": {
            "180005AC99E7t1": (
                "sensor.freezer_power_temperature_t1",
                CELSIUS,
                MEASUREMENT,
            ),
            # t2 is the AC power flag on this model: key "ac_power", domain sensor
            "180005AC99E7ac_power": ("sensor.freezer_power_power", None, None),
            "180005AC99E7_battery": ("sensor.freezer_power_battery", None, None),
            "180005AC99E7_last_seen": ("sensor.freezer_power_last_seen", None, None),
        },
    },
    # Older entry format: model id stored in "type", no "model_id", no "phone_id"
    "090005AC99E2": {
        "title": "Garden",
        "data": {"type": "MA10300"},
        "entities": {
            "090005AC99E2t1": ("sensor.garden_temperature_t1", CELSIUS, MEASUREMENT),
            "090005AC99E2t2": ("sensor.garden_temperature_t2", CELSIUS, MEASUREMENT),
            "090005AC99E2h": ("sensor.garden_humidity", PERCENT, MEASUREMENT),
            "090005AC99E2_battery": ("sensor.garden_battery", None, None),
            "090005AC99E2_last_seen": ("sensor.garden_last_seen", None, None),
        },
    },
    # Oldest entry format: a measurement key stored in "type"
    "090005AC99E1": {
        "title": "Attic",
        "data": {"type": "t1"},
        "entities": {
            "090005AC99E1t1": ("sensor.attic_temperature_t1", CELSIUS, MEASUREMENT),
            "090005AC99E1_battery": ("sensor.attic_battery", None, None),
            "090005AC99E1_last_seen": ("sensor.attic_last_seen", None, None),
        },
    },
}

# Customizations a user made in 2.3.2 (applied in the registry before setup)
RENAMED = "107EEEB46F02water"  # new entity_id, name and an area of its own
DISABLED = "0B0005AC99E6wd_degrees"
HIDDEN = "180005AC99E7t1"
WITH_ICON = "1200099803A1w"
WITH_LABEL = "030005AC99E8h"
CUSTOMIZED_DEVICE = "030005AC99E8"  # own name and area


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""


@pytest.fixture
async def entries(hass: HomeAssistant, mock_api):
    """Add one 2.3.2-style config entry per device; unload them at the end."""
    added = {}
    for device_id, spec in CONTRACT.items():
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=1,
            unique_id=device_id,
            title=spec["title"],
            data={"device_id": device_id, "name": spec["title"], **spec["data"]},
        )
        entry.add_to_hass(hass)
        added[device_id] = entry
    yield added
    for entry in added.values():
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


async def _setup_integration(hass: HomeAssistant) -> MockConfigEntry:
    """Start the current code: the migration, then the hub; return the hub."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    (hub,) = hass.config_entries.async_entries(DOMAIN)
    assert hub.version == CONFIG_ENTRY_VERSION
    assert hub.state is ConfigEntryState.LOADED
    return hub


def _assert_in_hub(hass: HomeAssistant, hub: MockConfigEntry) -> None:
    """Every entity and device belongs to the hub's subentry for its device."""
    ent_reg = er.async_get(hass)
    for device_id, spec in CONTRACT.items():
        subentry = subentry_for(hub, device_id)
        assert subentry.title == spec["title"]
        device = get_device(hass, device_id, hub.entry_id)
        assert device_config_entries(device) == {hub.entry_id}, device_id
        assert device_subentries(device, hub.entry_id) == {subentry.subentry_id}
        for unique_id in spec["entities"]:
            entity = ent_reg.async_get(
                ent_reg.async_get_entity_id("sensor", DOMAIN, unique_id)
            )
            assert entity.config_entry_id == hub.entry_id, unique_id
            assert entity.config_subentry_id == subentry.subentry_id, unique_id


def _registry_view(hass: HomeAssistant) -> tuple[dict, dict]:
    """Return every user-relevant registry field of our entities and devices."""
    ent_reg = er.async_get(hass)
    entities = {
        entry.unique_id: {
            "id": entry.id,
            "entity_id": entry.entity_id,
            # config_entry_id: the hub after the update, see _assert_in_hub
            "device_id": entry.device_id,
            "name": entry.name,
            "icon": entry.icon,
            "area_id": entry.area_id,
            "disabled_by": entry.disabled_by,
            "hidden_by": entry.hidden_by,
            "labels": set(entry.labels),
            "aliases": entry.aliases,
            # Statistics continue only with the same unit and state class
            "unit_of_measurement": entry.unit_of_measurement,
            "state_class": (entry.capabilities or {}).get("state_class"),
        }
        for entry in ent_reg.entities.values()
        if entry.platform == DOMAIN
    }
    devices = {
        frozenset(device.identifiers): {
            "id": device.id,
            "name": device.name,
            "name_by_user": device.name_by_user,
            "area_id": device.area_id,
            "disabled_by": device.disabled_by,
            "labels": set(device.labels),
            # config entries: the hub after the update, see _assert_in_hub
        }
        for device in all_devices(hass)
        if any(domain == DOMAIN for domain, _ in device.identifiers)
    }
    return entities, devices


async def test_fresh_setup_creates_contract_entities(hass: HomeAssistant, entries):
    """2.3.2-style entries produce exactly the contract entities and devices."""
    hub = await _setup_integration(hass)

    ent_reg = er.async_get(hass)
    actual = {
        entry.unique_id: (
            entry.entity_id,
            entry.unit_of_measurement,
            (entry.capabilities or {}).get("state_class"),
        )
        for entry in ent_reg.entities.values()
        if entry.platform == DOMAIN
    }
    assert actual == {
        unique_id: expected
        for spec in CONTRACT.values()
        for unique_id, expected in spec["entities"].items()
    }

    for device_id, spec in CONTRACT.items():
        device = get_device(hass, device_id, hub.entry_id)
        assert device is not None, device_id
        assert device.identifiers == {(DOMAIN, device_id)}
        assert device.name == spec["title"]
        for unique_id in spec["entities"]:
            entity = ent_reg.async_get(actual[unique_id][0])
            assert entity.device_id == device.id, unique_id
            assert hass.states.get(entity.entity_id) is not None, unique_id
    _assert_in_hub(hass, hub)


async def test_existing_registry_and_customizations_are_kept(
    hass: HomeAssistant, entries
):
    """An installation upgraded from 2.3.2 keeps every registry entry as it was."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    area_living = ar.async_get(hass).async_create("Living room")
    area_basement = ar.async_get(hass).async_create("Basement")
    label = lr.async_get(hass).async_create("Upgrade test")

    # The registry as 2.3.2 left it
    for device_id, spec in CONTRACT.items():
        config_entry = entries[device_id]
        device = dev_reg.async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            name=spec["title"],
            manufacturer="Mobile Alerts",
            serial_number=device_id,
        )
        for unique_id, (entity_id, unit, state_class) in spec["entities"].items():
            ent_reg.async_get_or_create(
                "sensor",
                DOMAIN,
                unique_id,
                suggested_object_id=entity_id.split(".", 1)[1],
                config_entry=config_entry,
                device_id=device.id,
                unit_of_measurement=unit,
                capabilities={"state_class": state_class} if state_class else None,
            )

    # ...plus the user's customizations
    def entity_id(unique_id: str) -> str:
        return ent_reg.async_get_entity_id("sensor", DOMAIN, unique_id)

    ent_reg.async_update_entity(
        entity_id(RENAMED),
        new_entity_id="sensor.basement_water_alarm",
        name="Water alarm",
        # HA 2026.10+ allows an entity area only on entities with their own name
        area_id=area_basement.id,
    )
    ent_reg.async_update_entity(
        entity_id(DISABLED), disabled_by=er.RegistryEntryDisabler.USER
    )
    ent_reg.async_update_entity(entity_id(HIDDEN), hidden_by=er.RegistryEntryHider.USER)
    ent_reg.async_update_entity(entity_id(WITH_ICON), icon="mdi:door")
    ent_reg.async_update_entity(entity_id(WITH_LABEL), labels={label.label_id})
    device = get_device(hass, CUSTOMIZED_DEVICE, entries[CUSTOMIZED_DEVICE].entry_id)
    dev_reg.async_update_device(
        device.id, name_by_user="Wohnzimmer", area_id=area_living.id
    )

    before = _registry_view(hass)
    hub = await _setup_integration(hass)
    after = _registry_view(hass)

    assert after == before
    _assert_in_hub(hass, hub)
    assert hass.states.get("sensor.basement_water_alarm") is not None
    assert hass.states.get(entity_id(DISABLED)) is None
