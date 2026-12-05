"""Set up device entries and poll the mock API server in tests."""

from datetime import timedelta

from homeassistant.components.sensor import DATA_COMPONENT as SENSOR_COMPONENT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.mobile_alerts.const import DOMAIN, UI_DEVICES_PHONE_ID


def ui_entry(device_id: str, model_id: str) -> MockConfigEntry:
    """A device config entry as the 2.3.x config flow creates it."""
    title = f"Dev {device_id}"
    return MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=device_id,
        title=title,
        data={
            "device_id": device_id,
            "name": title,
            "model_id": model_id,
            "phone_id": UI_DEVICES_PHONE_ID,
        },
    )


async def setup_one_by_one(
    hass: HomeAssistant, *entries: MockConfigEntry
) -> list[MockConfigEntry]:
    """Add and set up entries in order, so the first one creates the coordinator."""
    for entry in entries:
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return list(entries)


async def setup_yaml(hass: HomeAssistant, devices: list[dict[str, str]]) -> None:
    """Set up a YAML sensor platform now (at startup HA does this from YAML).

    Through the sensor component, because it may already be loaded by a UI
    entry, and then async_setup_component would not set up YAML platforms.
    """
    assert await async_setup_component(hass, "sensor", {})
    await hass.data[SENSOR_COMPONENT].async_setup_platform(
        DOMAIN, {"platform": DOMAIN, "devices": devices}
    )
    await hass.async_block_till_done()


async def poll(hass: HomeAssistant, mock_api) -> list[str] | None:
    """Let one poll interval pass; return the device ids of the poll request."""
    before = len(mock_api.state.requests)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=10, seconds=1))
    # Coordinator refreshes run as background tasks
    await hass.async_block_till_done(wait_background_tasks=True)
    new_requests = list(mock_api.state.requests)[before:]
    return new_requests[-1]["deviceids"] if new_requests else None


def entry_states(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    """Current state of every entity of a config entry."""
    registry = er.async_get(hass)
    return {
        entity.entity_id: hass.states.get(entity.entity_id).state
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def entity_id_for(hass: HomeAssistant, unique_id: str) -> str:
    """Entity id of a Mobile Alerts sensor entity."""
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id is not None, unique_id
    return entity_id
