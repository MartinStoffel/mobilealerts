"""Mobile Alerts integration."""

import asyncio
import functools
import logging
from datetime import UTC, datetime
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import ApiError, MobileAlertsApi
from .const import (
    CONF_PHONE_ID,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    MANUAL_URL,
    UI_DEVICES_PHONE_ID,
)
from .coordinator import (
    MobileAlertsConfigEntry,
    MobileAlertsCoordinator,
    RuntimeData,
    async_get_coordinator,
)
from .entries import device_subentries, is_hub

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
    """Set up the hub, or one device of a 2.x device entry.

    Coordinators are set up here, before the platforms: errors raised inside
    a platform are only logged by Home Assistant, so the entry would end up
    loaded without entities and never be retried.
    """
    _LOGGER.debug("Mobile Alerts: async_setup_entry called for %s", entry.entry_id)

    if is_hub(entry):
        await _async_setup_hub(hass, entry)
        return True

    # A 2.x device entry. All of them share one coordinator (one batched API
    # call per poll). They keep working until the migration converts them.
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


async def _async_setup_hub(hass: HomeAssistant, entry: MobileAlertsConfigEntry) -> None:
    """Set up the hub: one coordinator polls all its devices in one request."""
    coordinator = MobileAlertsCoordinator(
        hass, MobileAlertsApi(async_get_clientsession(hass)), config_entry=entry
    )
    for subentry in device_subentries(entry):
        coordinator.add_device(subentry.data[CONF_DEVICE_ID])
    # Raises ConfigEntryNotReady if the API fails: HA retries the setup
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = RuntimeData(coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Devices added, removed or changed: set up again
    entry.async_on_unload(entry.add_update_listener(_async_reload_hub))

    domain_data = hass.data.setdefault(DOMAIN, {})
    if "services_registered" not in domain_data:
        domain_data["services_registered"] = True
        await _register_services(hass)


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


async def _async_reload_hub(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the hub after its devices changed: once for a burst of changes.

    Adding several devices at once (from the phone ID) changes the hub once
    per device, and each change calls this. One reload is enough, and each
    reload reads all devices from the API (rate limit).
    """
    pending: set[str] = hass.data.setdefault(DOMAIN, {}).setdefault(
        "hub_reload_pending", set()
    )
    if entry.entry_id in pending:
        return
    pending.add(entry.entry_id)
    try:
        # The burst's changes are made without a pause (no await): their
        # calls return above. Changes after this get a reload of their own.
        await asyncio.sleep(0)
    finally:
        pending.discard(entry.entry_id)
    _LOGGER.debug("Reloading the hub, its devices changed")
    await hass.config_entries.async_reload(entry.entry_id)


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    _LOGGER.debug("Mobile Alerts: async_reload_entry called for %s", entry.entry_id)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Refuse entries of a newer version; accept 2.x device entries as they are.

    2.x device entries (version 1) keep working as before, next to the hub.
    Converting them into subentries of the hub comes with the migration.
    """
    _LOGGER.debug(
        "Mobile Alerts: async_migrate_entry called, version %s", config_entry.version
    )
    if config_entry.version > CONFIG_ENTRY_VERSION:
        # A downgrade. Home Assistant refuses such entries itself only since
        # 2026.7; older versions ask here, and setting the entry up would
        # misread it (e.g. as an entry of another integration).
        _LOGGER.error(
            "Config entry '%s' has version %s and was made by a newer Mobile "
            "Alerts; this version reads version %s (see Settings > Repairs)",
            config_entry.title,
            config_entry.version,
            CONFIG_ENTRY_VERSION,
        )
        return False
    return True


@callback
def _loaded_coordinators(hass: HomeAssistant) -> dict[str, MobileAlertsCoordinator]:
    """Return the coordinator of every loaded entry, by entry id."""
    coordinators = dict(hass.data.get(DOMAIN, {}).get("coordinators_by_entry", {}))
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED and is_hub(entry):
            coordinators[entry.entry_id] = entry.runtime_data.coordinator
    return coordinators


async def _register_services(hass: HomeAssistant) -> None:
    """Register Mobile Alerts services."""

    async def handle_dump_raw_response(call: ServiceCall) -> dict[str, Any]:
        """Service: Trigger coordinator refresh and return raw API response from all entries.

        Returns data from all Mobile Alerts entries in a single response.
        """
        coordinators_by_entry = _loaded_coordinators(hass)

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
