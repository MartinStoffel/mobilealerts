"""Where devices are configured: the hub, old device entries, YAML.

The hub (version 2) holds UI devices as subentries. Until the migration
(3.0) converts them, version 1 entries each hold one device. YAML devices
are registered by the sensor platform when it sets them up.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback

from .const import CONFIG_ENTRY_VERSION, DOMAIN, SUBENTRY_DEVICE, SUBENTRY_GATEWAY


def is_hub(entry: ConfigEntry) -> bool:
    """Return whether an entry is the hub (and not a 2.x device entry)."""
    return entry.version == CONFIG_ENTRY_VERSION


def device_subentries(entry: ConfigEntry) -> list[ConfigSubentry]:
    """Return the device subentries of the hub."""
    return [
        subentry
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_DEVICE
    ]


def gateway_subentries(entry: ConfigEntry) -> list[ConfigSubentry]:
    """Return the gateway subentries of the hub (3.1)."""
    return [
        subentry
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_GATEWAY
    ]


@callback
def ui_device_ids(hass: HomeAssistant) -> set[str]:
    """Return the devices configured in the UI: hub subentries, 2.x entries.

    All entries count, loaded or not: a disabled entry still owns its
    devices and entities.
    """
    device_ids: set[str] = set()
    for entry in hass.config_entries.async_entries(DOMAIN):
        if is_hub(entry):
            device_ids.update(
                subentry.data[CONF_DEVICE_ID] for subentry in device_subentries(entry)
            )
        elif device_id := entry.data.get(CONF_DEVICE_ID):
            device_ids.add(device_id)
    return device_ids


@callback
def yaml_device_ids(hass: HomeAssistant) -> set[str]:
    """Return the devices set up from configuration.yaml."""
    by_phone_id: dict[str, set[str]] = hass.data.get(DOMAIN, {}).get(
        "yaml_device_ids", {}
    )
    return set().union(*by_phone_id.values())
