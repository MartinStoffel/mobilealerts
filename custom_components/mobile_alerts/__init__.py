"""Mobile Alerts integration."""

import asyncio
import dataclasses
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .api import ApiError, MobileAlertsApi
from .const import (
    CONF_POLL_CLOUD,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    LEGACY_ENTRY_VERSION,
    MANUAL_URL,
)
from .coordinator import (
    DAMAGED_WINDOW,
    GatewayStatus,
    MobileAlertsConfigEntry,
    MobileAlertsCoordinator,
    RuntimeData,
    async_take_pending_readings,
)
from .entries import device_subentries, gateway_subentries, is_hub
from .gateways import GatewaySettings, async_start_gateway
from .migration import (
    ISSUE_FOREIGN_ENTRY,
    ISSUE_MIGRATION_FAILED,
    adopt_orphans,
    async_migrate_device_entries,
    get_device,
    is_foreign_entry,
    rename_hub,
)
from .models import DeviceConfig
from .restore import ISSUE_NOT_RESTORED, async_get_restorer
from .sensor import entity_unique_ids

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

# Service schemas
DUMP_RAW_RESPONSE_SCHEMA = vol.Schema({})
# The dump action reads the devices again only if the last request is this
# old (rate limit: 3 requests per sensor and minute)
DUMP_MIN_REQUEST_INTERVAL = timedelta(seconds=20)

# Repair issues (texts: "issues" in strings.json); more in migration.py and
# restore.py
ISSUE_NEWER_ENTRIES = "newer_config_entries"
ISSUE_PORT_IN_USE = "proxy_port_in_use"  # one per gateway
ISSUE_DAMAGED_DATA = "gateway_damaged_data"  # one per gateway
__all__ = [
    "ISSUE_DAMAGED_DATA",
    "ISSUE_FOREIGN_ENTRY",
    "ISSUE_MIGRATION_FAILED",
    "ISSUE_NEWER_ENTRIES",
    "ISSUE_NOT_RESTORED",
    "ISSUE_PORT_IN_USE",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Mobile Alerts component from YAML configuration."""
    _LOGGER.debug("Mobile Alerts: async_setup called")

    # Initialize domain data
    hass.data.setdefault(DOMAIN, {})
    # Runs before any entry is set up, so also when they all fail to load
    _async_check_newer_entries(hass)
    # 2.x device entries become devices of the hub before anything loads
    await async_migrate_device_entries(hass)
    rename_hub(hass)
    adopt_orphans(hass)
    # Gateways removed while the hub wasn't loaded, or not restored before
    # Home Assistant stopped
    restorer = await async_get_restorer(hass)
    await restorer.async_restore_removed(_all_gateway_ids(hass))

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
    """Set up the hub.

    The coordinator is set up here, before the platforms: errors raised
    inside a platform are only logged by Home Assistant, so the entry would
    end up loaded without entities and never be retried.
    """
    _LOGGER.debug("Mobile Alerts: async_setup_entry called for %s", entry.entry_id)
    if not is_hub(entry):
        # Version 1 entries never get here: async_migrate_entry refuses them
        raise ConfigEntryError(f"Unexpected config entry version {entry.version}")
    await _async_setup_hub(hass, entry)
    return True


async def _async_setup_hub(hass: HomeAssistant, entry: MobileAlertsConfigEntry) -> None:
    """Set up the hub: one coordinator polls all its devices in one request."""
    coordinator = MobileAlertsCoordinator(
        hass, MobileAlertsApi(async_get_clientsession(hass)), config_entry=entry
    )
    devices = _configured_devices(entry)
    gateways = _configured_gateways(entry)
    for cfg in devices.values():
        coordinator.add_device(cfg.device_id)
    pending = async_take_pending_readings(hass, coordinator.device_ids)
    if pending and pending.keys() == set(coordinator.device_ids):
        # A new hub: the add dialog has just read all its devices
        coordinator.async_set_updated_data(pending)
    elif gateways:
        if not entry.options.get(CONF_POLL_CLOUD, True) and not any(
            settings.forward for settings in gateways.values()
        ):
            # Only the gateways count, and the cloud gets nothing from them:
            # it has nothing new (and may not be reachable at all). The
            # devices wait for their next message.
            coordinator.async_set_updated_data({})
        else:
            # The gateways' data doesn't need the cloud: if it fails, the
            # hub starts anyway and reads it again at the next update
            await coordinator.async_refresh()
    else:
        # Raises ConfigEntryNotReady if the API fails: HA retries the setup
        await coordinator.async_config_entry_first_refresh()
    runtime = RuntimeData(coordinator=coordinator, devices=devices)
    entry.runtime_data = runtime
    entry.async_on_unload(lambda: _stop_gateways(hass, runtime))
    runtime.gateways = gateways
    restorer = await async_get_restorer(hass)
    for settings in gateways.values():
        restorer.async_track(settings)
    # Removed while the hub wasn't loaded
    await restorer.async_restore_removed(_all_gateway_ids(hass))
    for subentry_id, settings in runtime.gateways.items():
        await _async_start_gateway(hass, runtime, subentry_id, settings)
    await _async_apply_polling(entry, runtime)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Devices added, removed or changed
    entry.async_on_unload(entry.add_update_listener(_async_hub_changed))
    if (
        _configured_devices(entry) != devices
        or _configured_gateways(entry) != runtime.gateways
    ):
        # Changed while setting up, before the listener was there: what is
        # polled and what has entities may differ. Rare, so start over.
        _LOGGER.debug("Reloading the hub: its devices changed while it was set up")
        hass.config_entries.async_schedule_reload(entry.entry_id)

    domain_data = hass.data.setdefault(DOMAIN, {})
    if "services_registered" not in domain_data:
        domain_data["services_registered"] = True
        await _register_services(hass)


def _configured_devices(entry: ConfigEntry) -> dict[str, DeviceConfig]:
    """The hub's devices, by subentry id."""
    return {
        subentry.subentry_id: DeviceConfig.from_subentry(subentry.data, subentry.title)
        for subentry in device_subentries(entry)
    }


def _configured_gateways(entry: ConfigEntry) -> dict[str, GatewaySettings]:
    """The hub's gateways, by subentry id."""
    return {
        subentry.subentry_id: GatewaySettings.from_data(subentry.data)
        for subentry in gateway_subentries(entry)
    }


@callback
def _all_gateway_ids(hass: HomeAssistant) -> set[str]:
    """The gateways of all hubs, loaded or not."""
    return {
        settings.gateway_id
        for entry in hass.config_entries.async_entries(DOMAIN)
        if is_hub(entry)
        for settings in _configured_gateways(entry).values()
    }


async def _async_start_gateway(
    hass: HomeAssistant,
    runtime: RuntimeData,
    subentry_id: str,
    settings: GatewaySettings,
) -> None:
    """Take a gateway's uploads; cloud polling goes on if that fails."""
    restorer = await async_get_restorer(hass)
    status = runtime.status_of(settings.gateway_id)
    try:
        stop = await async_start_gateway(
            hass,
            settings,
            runtime.coordinator.add_gateway_readings,
            on_upload=status.uploaded,
            on_answer=status.answered,
            on_contact=lambda address: restorer.async_seen(
                settings.gateway_id, address
            ),
            on_heard=lambda packets: runtime.heard.add(settings.gateway_id, packets),
            on_checked=lambda valid: _messages_checked(hass, settings, status, valid),
        )
    except OSError as err:
        if runtime.gateways.get(subentry_id) != settings:
            return  # removed, changed or unloaded meanwhile: no notice
        _LOGGER.error(
            "Can't take the data of gateway %s: port %d can't be used (%s). Its "
            "data reaches neither Home Assistant nor the cloud until the port is "
            "free and Mobile Alerts is reloaded (see Settings > Repairs)",
            settings.gateway_id,
            settings.proxy_port,
            err,
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_PORT_IN_USE}_{settings.gateway_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_PORT_IN_USE,
            translation_placeholders={
                "gateway": settings.serial,
                "port": str(settings.proxy_port),
                "error": str(err),
            },
            learn_more_url=f"{MANUAL_URL}#repair-notices",
        )
        return
    # Notices of this gateway are gone: removed with the gateway's last stop
    # (unload, change, removal)
    if runtime.gateways.get(subentry_id) != settings:
        stop()  # removed, changed or unloaded meanwhile
        return
    runtime.gateway_stops[subentry_id] = stop


@callback
def _messages_checked(
    hass: HomeAssistant,
    settings: GatewaySettings,
    status: GatewayStatus,
    valid: list[bool],
) -> None:
    """A repair notice while the gateway sends damaged data."""
    if not status.checked(valid):
        return
    issue_id = f"{ISSUE_DAMAGED_DATA}_{settings.gateway_id}"
    if not status.sends_damaged:
        _LOGGER.info("Gateway %s sends valid data again", settings.gateway_id)
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    _LOGGER.warning(
        "Gateway %s sends damaged data: most of its last %d messages fail the "
        "checksum or have an impossible time. Neither Home Assistant nor the "
        "cloud can use them (see Settings > Repairs)",
        settings.gateway_id,
        DAMAGED_WINDOW,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_DAMAGED_DATA,
        translation_placeholders={"gateway": settings.serial},
        learn_more_url=f"{MANUAL_URL}#repair-notices",
    )


@callback
def _delete_gateway_issues(hass: HomeAssistant, gateway_id: str) -> None:
    """The notices of a gateway that stops (unload, change, removal)."""
    for issue in (ISSUE_PORT_IN_USE, ISSUE_DAMAGED_DATA):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{gateway_id}")


@callback
def _stop_gateways(hass: HomeAssistant, runtime: RuntimeData) -> None:
    """Stop taking the gateways' uploads (the hub unloads)."""
    for settings in runtime.gateways.values():
        _delete_gateway_issues(hass, settings.gateway_id)
    runtime.gateways = {}
    for stop in runtime.gateway_stops.values():
        stop()
    runtime.gateway_stops.clear()


async def _async_gateways_changed(
    hass: HomeAssistant, entry: MobileAlertsConfigEntry, runtime: RuntimeData
) -> None:
    """Start and stop gateways added to or removed from the hub, no reload.

    A removed gateway gets its original proxy setting back (restore.py); its
    uploads are forwarded until then.
    """
    before = runtime.gateways
    after = _configured_gateways(entry)
    if after == before:
        return
    runtime.gateways = after
    restorer = await async_get_restorer(hass)
    for subentry_id, settings in before.items():
        if after.get(subentry_id) == settings:
            continue
        stop = runtime.gateway_stops.pop(subentry_id, None)
        _delete_gateway_issues(hass, settings.gateway_id)
        if subentry_id not in after:
            _LOGGER.debug("Gateway %s removed from the hub", settings.gateway_id)
            # Its uploads are forwarded from now on, without a gap
            await restorer.async_restore(settings)
        if stop is not None:
            stop()
    for subentry_id, settings in after.items():
        if before.get(subentry_id) != settings:
            _LOGGER.debug("Gateway %s added to the hub", settings.gateway_id)
            restorer.async_track(settings)
            await _async_start_gateway(hass, runtime, subentry_id, settings)
            subentry = entry.subentries.get(subentry_id)  # gone meanwhile: None
            if subentry_id not in before and subentry and runtime.add_gateway_entities:
                runtime.add_gateway_entities(subentry)


async def _async_apply_polling(
    entry: MobileAlertsConfigEntry, runtime: RuntimeData
) -> None:
    """Read the cloud at every update, unless the option is off.

    Off counts only while a gateway runs: without one, the cloud is the only
    source.
    """
    wanted = entry.options.get(CONF_POLL_CLOUD, True)
    polling = wanted or not runtime.gateway_stops
    if polling == runtime.coordinator.polling:
        return
    if not polling:
        _LOGGER.info(
            "Not reading the cloud at every update any more: the gateways "
            "update the readings"
        )
    elif wanted:
        _LOGGER.info("Reading the cloud at every update again")
    else:
        _LOGGER.warning(
            "Reading the cloud at every update again, although that's turned "
            "off: no gateway is running"
        )
    await runtime.coordinator.async_set_polling(polling)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.debug("Mobile Alerts: async_unload_entry called for %s", entry.entry_id)

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Give the hub's gateways their original setting back; remove repairs.

    Also gateways removed from it while it was disabled. Home Assistant has
    taken the entry off its list already.
    """
    if is_hub(entry):
        restorer = await async_get_restorer(hass)
        for settings in _configured_gateways(entry).values():
            _delete_gateway_issues(hass, settings.gateway_id)
            await restorer.async_restore(settings)
        await restorer.async_restore_removed(_all_gateway_ids(hass))
    for issue in (ISSUE_FOREIGN_ENTRY, ISSUE_MIGRATION_FAILED):
        ir.async_delete_issue(hass, DOMAIN, f"{issue}_{entry.entry_id}")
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


async def _async_hub_changed(
    hass: HomeAssistant, entry: MobileAlertsConfigEntry
) -> None:
    """Apply changes of the hub's devices, without a reload where possible.

    A reload reads all devices from the API again (rate limit: 3 requests per
    sensor and minute), and their entities are unavailable meanwhile. So:

    - added: polled from now on; their entities are added with the readings
      the add dialog fetched, else with one request for the new devices
    - removed: no longer polled (Home Assistant removes their entities)
    - renamed: the device is renamed
    - another model: the entities of the old model that the new one doesn't
      have are deleted, then reload
    - another device ID: reload

    Gateways added or removed are started or stopped (no reload either);
    the options (poll the cloud) apply at once.

    Adding several devices at once changes the hub once per device; each
    change calls this, and the first call sees all of them.
    """
    # Home Assistant starts this right away, within the change (eager task).
    # The changes of a burst are made without a pause: wait for the rest.
    await asyncio.sleep(0)
    if entry.state is not ConfigEntryState.LOADED:
        return
    runtime = entry.runtime_data
    await _async_gateways_changed(hass, entry, runtime)
    if entry.state is not ConfigEntryState.LOADED or entry.runtime_data is not runtime:
        return
    await _async_apply_polling(entry, runtime)
    if entry.state is not ConfigEntryState.LOADED or entry.runtime_data is not runtime:
        return
    before = runtime.devices
    after = _configured_devices(entry)
    if after == before:
        return  # nothing about devices, or done by an earlier call
    runtime.devices = after

    added = {sid: cfg for sid, cfg in after.items() if sid not in before}
    removed = [cfg for sid, cfg in before.items() if sid not in after]
    kept = [(before[sid], cfg) for sid, cfg in after.items() if sid in before]
    replaced = {cfg.device_id for cfg in removed} & {
        cfg.device_id for cfg in added.values()
    }
    changed = [
        (old, new)
        for old, new in kept
        if dataclasses.replace(old, name=new.name) != new
    ]
    if replaced or changed or runtime.add_device_entities is None:
        for old, new in changed:
            if old.device_id == new.device_id:
                _remove_entities_of_old_model(
                    hass, entry, runtime.coordinator, old, new
                )
        _LOGGER.debug("Reloading the hub: the entities of a device change")
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return

    for old, new in kept:
        if old.name != new.name:
            _rename_device(hass, entry, new)
    for cfg in removed:
        _LOGGER.debug("Device %s removed from the hub", cfg.device_id)
        runtime.coordinator.remove_device(cfg.device_id)
    if added:
        await _async_add_devices(hass, entry, runtime, added)


async def _async_add_devices(
    hass: HomeAssistant,
    entry: MobileAlertsConfigEntry,
    runtime: RuntimeData,
    added: dict[str, DeviceConfig],
) -> None:
    """Poll devices added to the hub and add their entities."""
    coordinator = runtime.coordinator
    device_ids = [cfg.device_id for cfg in added.values()]
    for device_id in device_ids:
        coordinator.add_device(device_id)
    readings = async_take_pending_readings(hass, device_ids)
    # Before the request below: a poll ending meanwhile has fresher readings
    coordinator.add_readings(readings)
    if missing := [device_id for device_id in device_ids if device_id not in readings]:
        try:
            await coordinator.async_fetch_devices(missing)
        except ApiError as err:
            _LOGGER.warning(
                "Could not read the new devices %s now (%s); their entities are "
                "unavailable until the next update",
                ", ".join(missing),
                err,
            )
        except Exception:
            # Their entities must be added anyway: later changes take these
            # devices as set up
            _LOGGER.exception(
                "Unexpected error reading the new devices %s", ", ".join(missing)
            )

    # The hub may have been reloaded, or a device removed, meanwhile
    if entry.state is not ConfigEntryState.LOADED or entry.runtime_data is not runtime:
        return
    assert runtime.add_device_entities is not None
    for subentry_id, cfg in added.items():
        if (subentry := entry.subentries.get(subentry_id)) is not None:
            _LOGGER.debug("Device %s added to the hub", cfg.device_id)
            runtime.add_device_entities(subentry)


@callback
def _remove_entities_of_old_model(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: MobileAlertsCoordinator,
    old: DeviceConfig,
    new: DeviceConfig,
) -> None:
    """Delete the entities a device had with its old model and not with the new.

    Only those: entities left over from other versions are not touched.
    """
    ent_reg = er.async_get(hass)
    gone = entity_unique_ids(coordinator, old) - entity_unique_ids(coordinator, new)
    for unique_id in sorted(gone):
        entity_id = ent_reg.async_get_entity_id("sensor", DOMAIN, unique_id)
        entity = ent_reg.async_get(entity_id) if entity_id else None
        if entity is not None and entity.config_entry_id == entry.entry_id:
            _LOGGER.info(
                "Deleting %s: device %s has no such value with model %s",
                entity.entity_id,
                new.device_id,
                new.model_id,
            )
            ent_reg.async_remove(entity.entity_id)


@callback
def _rename_device(hass: HomeAssistant, entry: ConfigEntry, cfg: DeviceConfig) -> None:
    """Give a device its new name; entity names follow."""
    dev_reg = dr.async_get(hass)
    if (device := get_device(dev_reg, cfg.device_id, entry.entry_id)) is not None:
        dev_reg.async_update_device(device.id, name=cfg.name)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Refuse entries of a newer version and 2.x entries left over.

    2.x device entries (version 1) are converted into devices of the hub in
    async_setup, before entries load. One still here couldn't be converted
    (repair notice; tried again at the next start), or isn't ours (foreign
    entry, repair notice).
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
    if is_foreign_entry(config_entry):
        _LOGGER.error(
            "Config entry '%s' has no device id: not created by this integration "
            "(see Settings > Repairs)",
            config_entry.title,
        )
        return False
    if config_entry.version == LEGACY_ENTRY_VERSION:
        _LOGGER.error(
            "Config entry '%s' (Mobile Alerts 2.x) was not converted into a "
            "device of the hub (see Settings > Repairs)",
            config_entry.title,
        )
        return False
    return True


@callback
def _loaded_coordinators(hass: HomeAssistant) -> dict[str, MobileAlertsCoordinator]:
    """Return the coordinator of the loaded hub, by entry id."""
    return {
        entry.entry_id: entry.runtime_data.coordinator
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED and is_hub(entry)
    }


async def _register_services(hass: HomeAssistant) -> None:
    """Register Mobile Alerts services."""

    async def handle_dump_raw_response(call: ServiceCall) -> dict[str, Any]:
        """Read the hub's devices and return what the API sent for each.

        The readings are at most DUMP_MIN_REQUEST_INTERVAL old: a request
        just made isn't repeated.
        """
        coordinators_by_entry = _loaded_coordinators(hass)

        if not coordinators_by_entry:
            return {
                "success": False,
                "error": "No Mobile Alerts entries found",
            }

        # Read again, unless the last request was just now (rate limit)
        oldest = dt_util.utcnow() - DUMP_MIN_REQUEST_INTERVAL
        for coordinator in coordinators_by_entry.values():
            if coordinator.last_request is None or coordinator.last_request < oldest:
                await coordinator.async_refresh()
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
