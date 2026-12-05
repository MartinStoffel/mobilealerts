"""Mobile Alerts integration."""

import functools
import logging
from datetime import UTC, datetime
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.typing import ConfigType

from .api import ApiError
from .const import CONF_PHONE_ID, DOMAIN, UI_DEVICES_PHONE_ID
from .coordinator import MobileAlertsCoordinator, async_get_coordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

# Service schemas
DUMP_RAW_RESPONSE_SCHEMA = vol.Schema({})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Mobile Alerts component from YAML configuration."""
    _LOGGER.debug("Mobile Alerts: async_setup called")

    # Initialize domain data
    hass.data.setdefault(DOMAIN, {})

    # Store YAML config if present
    if DOMAIN in config:
        yaml_config = config[DOMAIN]
        hass.data[DOMAIN]["yaml_config"] = yaml_config
        _LOGGER.info(
            "Mobile Alerts: YAML configuration found. "
            "Please use the UI to configure devices manually or wait for migration feature."
        )
    else:
        _LOGGER.debug("Mobile Alerts: No YAML configuration found")

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up one Mobile Alerts device from a config entry.

    All UI devices share one coordinator (one batched API call per poll).
    It is set up here, before the platforms: errors raised inside a platform
    are only logged by Home Assistant, so the entry would end up loaded
    without entities and never be retried.
    """
    _LOGGER.debug("Mobile Alerts: async_setup_entry called for %s", entry.entry_id)

    device_id = entry.data.get(CONF_DEVICE_ID)
    if not device_id:
        _LOGGER.error(
            "Config entry '%s' has no device id and can't be set up", entry.title
        )
        return False

    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data.setdefault("entries", {})[entry.entry_id] = entry

    phone_id = entry.data.get(CONF_PHONE_ID) or UI_DEVICES_PHONE_ID
    coordinator = await async_get_coordinator(hass, phone_id)
    coordinator.api.add_device(device_id)
    domain_data.setdefault("coordinators_by_entry", {})[entry.entry_id] = coordinator
    # Registered before the first request: HA also runs it when setup fails
    entry.async_on_unload(
        functools.partial(
            _async_release_device, hass, entry.entry_id, phone_id, device_id
        )
    )

    try:
        await coordinator.api.fetch_device(device_id)
    except ApiError as err:
        raise ConfigEntryNotReady(f"Mobile Alerts API: {err}") from err

    # Forward to platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Listen for config entry updates
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    # Register services (only once per integration)
    if "services_registered" not in domain_data:
        domain_data["services_registered"] = True
        await _register_services(hass)

    return True


async def _async_release_device(
    hass: HomeAssistant, entry_id: str, phone_id: str, device_id: str
) -> None:
    """Undo async_setup_entry for one device.

    The device is no longer polled (unless YAML also configures it), and the
    coordinator is shut down once no device uses it any more.
    """
    domain_data = hass.data[DOMAIN]
    coordinator: MobileAlertsCoordinator = domain_data["coordinators_by_entry"].pop(
        entry_id
    )
    if device_id not in domain_data.get("yaml_device_ids", {}).get(phone_id, set()):
        coordinator.api.remove_device(device_id)
    if coordinator.api.device_ids:
        return
    if domain_data.get("coordinators", {}).get(phone_id) is coordinator:
        del domain_data["coordinators"][phone_id]
    await coordinator.async_shutdown()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.debug("Mobile Alerts: async_unload_entry called for %s", entry.entry_id)

    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        hass.data[DOMAIN]["entries"].pop(entry.entry_id, None)

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    _LOGGER.debug("Mobile Alerts: async_reload_entry called for %s", entry.entry_id)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate an old config entry to a new version."""
    _LOGGER.debug(
        "Mobile Alerts: async_migrate_entry called, version %s", config_entry.version
    )

    # No migration needed yet
    return True


async def _register_services(hass: HomeAssistant) -> None:
    """Register Mobile Alerts services."""

    async def handle_dump_raw_response(call: ServiceCall) -> dict[str, Any]:
        """Service: Trigger coordinator refresh and return raw API response from all entries.

        Returns data from all Mobile Alerts entries in a single response.
        """
        coordinators_by_entry = hass.data[DOMAIN].get("coordinators_by_entry", {})

        if not coordinators_by_entry:
            return {
                "success": False,
                "error": "No Mobile Alerts entries found",
            }

        # Trigger refresh and collect data from all entries
        results = {}
        for entry_id, coordinator in coordinators_by_entry.items():
            await coordinator.async_request_refresh()
            results[entry_id] = coordinator.data

        return {
            "success": True,
            "timestamp": datetime.now(UTC).isoformat(),
            "entries_count": len(results),
            "data": results,
        }

    hass.services.async_register(
        DOMAIN,
        "dump_raw_response",
        handle_dump_raw_response,
        schema=DUMP_RAW_RESPONSE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    _LOGGER.debug("Mobile Alerts: Services registered")
