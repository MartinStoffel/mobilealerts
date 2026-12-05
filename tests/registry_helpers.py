"""Registry helpers that work on every Home Assistant version we support."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.mobile_alerts.const import DOMAIN


def get_device(
    hass: HomeAssistant, device_id: str, config_entry_id: str
) -> dr.DeviceEntry | None:
    """Return our device for a Mobile Alerts device id.

    HA 2026.8 made device identifiers unique per config entry only and
    deprecated async_get_device; older versions lack the replacement.
    """
    dev_reg = dr.async_get(hass)
    identifier = (DOMAIN, device_id)
    if hasattr(dev_reg, "async_get_device_by_identifier"):
        return dev_reg.async_get_device_by_identifier(identifier, config_entry_id)
    return dev_reg.async_get_device(identifiers={identifier})
