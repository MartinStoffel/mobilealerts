"""Registry helpers that work on every Home Assistant version we support.

HA 2026.8 gave each device a single config entry (``config_entry_id``) and
made device identifiers unique per config entry only; HA 2026.10 turned
``device_registry.devices`` into a view that yields the devices themselves.
The old APIs raise in tests on new versions; the new ones don't exist on old
versions.
"""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.mobile_alerts.const import DOMAIN


def get_device(
    hass: HomeAssistant, device_id: str, config_entry_id: str
) -> dr.DeviceEntry | None:
    """Return our device for a Mobile Alerts device id."""
    dev_reg = dr.async_get(hass)
    identifier = (DOMAIN, device_id)
    if hasattr(dev_reg, "async_get_device_by_identifier"):
        return dev_reg.async_get_device_by_identifier(identifier, config_entry_id)
    return dev_reg.async_get_device(identifiers={identifier})


def all_devices(hass: HomeAssistant) -> list[dr.DeviceEntry]:
    """Return every device in the registry."""
    dev_reg = dr.async_get(hass)
    devices = list(dev_reg.devices)
    if devices and isinstance(devices[0], str):  # Before 2026.10: device ids
        return [dev_reg.async_get(device_id) for device_id in devices]
    return devices


def device_config_entries(device: dr.DeviceEntry) -> set[str]:
    """Return the config entries a device belongs to."""
    if hasattr(device, "config_entry_id"):  # 2026.8+: exactly one
        return {device.config_entry_id}
    return set(device.config_entries)


def device_subentries(device: dr.DeviceEntry, config_entry_id: str) -> set[str | None]:
    """Return the subentries of a config entry that a device belongs to."""
    if hasattr(device, "config_subentry_id"):  # 2026.8+: exactly one
        if device.config_entry_id != config_entry_id:
            return set()
        return {device.config_subentry_id}
    return set(device.config_entries_subentries.get(config_entry_id, set()))
