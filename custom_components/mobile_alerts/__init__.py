"""Mobile Alerts integration."""

import functools
import logging
from datetime import UTC, datetime
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .api import ApiError
from .const import (
    CONF_PHONE_ID,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    MANUAL_URL,
    UI_DEVICES_PHONE_ID,
)
from .coordinator import MobileAlertsCoordinator, async_get_coordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

# Service schemas
DUMP_RAW_RESPONSE_SCHEMA = vol.Schema({})

# Repair issues (texts: "issues" in strings.json)
ISSUE_NEWER_ENTRIES = "newer_config_entries"
ISSUE_FOREIGN_ENTRY = "foreign_config_entry"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Mobile Alerts component from YAML configuration."""
    _LOGGER.debug("Mobile Alerts: async_setup called")

    # Initialize domain data
    hass.data.setdefault(DOMAIN, {})
    # Runs before any entry is set up, so also when they all fail to load
    _async_check_newer_entries(hass)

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
        # Not one of ours: e.g. a gateway entry of ha_mobilealerts, which uses
        # the same domain. Explain in Repairs, leave the entry as it is.
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_FOREIGN_ENTRY}_{entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_FOREIGN_ENTRY,
            translation_placeholders={"title": entry.title or entry.entry_id},
            learn_more_url=f"{MANUAL_URL}#repair-notices",
        )
        raise ConfigEntryError(
            "Entry has no device id: not created by this integration "
            "(see Settings > Repairs)"
        )

    domain_data = hass.data.setdefault(DOMAIN, {})

    phone_id = entry.data.get(CONF_PHONE_ID) or UI_DEVICES_PHONE_ID
    coordinator = await async_get_coordinator(hass, phone_id)
    coordinator.add_device(device_id)
    domain_data.setdefault("coordinators_by_entry", {})[entry.entry_id] = coordinator
    # Registered before the first request: HA also runs it when setup fails
    entry.async_on_unload(
        functools.partial(
            _async_release_device, hass, entry.entry_id, phone_id, device_id
        )
    )

    try:
        await coordinator.async_fetch_device(device_id)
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
        coordinator.remove_device(device_id)
    if coordinator.device_ids:
        return
    if domain_data.get("coordinators", {}).get(phone_id) is coordinator:
        del domain_data["coordinators"][phone_id]
    await coordinator.async_shutdown()


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.debug("Mobile Alerts: async_unload_entry called for %s", entry.entry_id)

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the repair issues about a deleted entry."""
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_FOREIGN_ENTRY}_{entry.entry_id}")
    if entry.version > CONFIG_ENTRY_VERSION:
        _async_check_newer_entries(hass, removed_entry_id=entry.entry_id)


@callback
def _async_check_newer_entries(
    hass: HomeAssistant, removed_entry_id: str | None = None
) -> None:
    """Raise a repair issue for entries of a newer version (a downgrade).

    Home Assistant itself refuses to set up such entries ("Migration error")
    before async_setup_entry runs, without saying what to do.
    """
    newer = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.version > CONFIG_ENTRY_VERSION and entry.entry_id != removed_entry_id
    ]
    if not newer:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_NEWER_ENTRIES)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_NEWER_ENTRIES,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_NEWER_ENTRIES,
        translation_placeholders={"entries": ", ".join(e.title for e in newer)},
        learn_more_url=f"{MANUAL_URL}#repair-notices",
    )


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

        # Entries share coordinators: refresh each one once (one API request)
        for coordinator in dict.fromkeys(coordinators_by_entry.values()):
            await coordinator.async_request_refresh()
        # Same shape as the API response: {"devices": [...]}
        results = {
            entry_id: {
                "devices": [
                    dict(reading.attributes)
                    for reading in (coordinator.data or {}).values()
                ]
            }
            for entry_id, coordinator in coordinators_by_entry.items()
        }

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
