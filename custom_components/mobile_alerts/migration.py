"""Convert 2.x device entries into devices of the hub (3.0).

Runs in async_setup, before any entry of the integration is set up. Each 2.x
entry (one per device) becomes a subentry of the hub; its device and entities
are moved over, not recreated, so entity IDs, unique IDs, device IDs, names,
areas, labels, disabled/hidden state and history stay. Pattern of core's
waqi integration (2025.11), for both device registry APIs:

- before HA 2026.8 a device has several config entries: add the hub, then
  remove the old entry;
- since HA 2026.8 a device has exactly one: move it (new_config_entry_id).

Order per entry: subentry, entities, device, then the entry itself. A device
moved before its entities would take them with it into the registry's
cleanup (entities of an entry the device no longer belongs to are removed).

The hub is the existing hub, otherwise the oldest enabled 2.x entry, which is
converted in place. A failing entry stays as it is, gets a repair notice and
is tried again at the next start.

The registries are saved some seconds after the config entries. If Home
Assistant stops in between, the entities and devices still point at removed
entries: adopt_orphans() moves them to the hub at the next start, before
Home Assistant's own cleanup would delete them.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Iterable
from types import MappingProxyType
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_MODEL_ID,
    CONF_TYPE,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    HUB_TITLE,
    HUB_UNIQUE_ID,
    LEGACY_ENTRY_VERSION,
    MANUAL_URL,
    OLD_HUB_TITLE,
    SUBENTRY_DEVICE,
)
from .entries import device_subentries, is_hub

_LOGGER = logging.getLogger(__name__)

# Repair issues (texts: "issues" in strings.json); the entry id is appended
ISSUE_FOREIGN_ENTRY = "foreign_config_entry"
ISSUE_MIGRATION_FAILED = "migration_failed"

# What a subentry keeps of a 2.x entry's data (the name becomes its title)
_SUBENTRY_KEYS = (CONF_DEVICE_ID, CONF_MODEL_ID, CONF_TYPE)
# Length of a Mobile Alerts device id, the start of every unique id
_DEVICE_ID_LENGTH = 12


def is_legacy_device_entry(entry: ConfigEntry) -> bool:
    """A device entry of 2.x."""
    return entry.version == LEGACY_ENTRY_VERSION and bool(
        entry.data.get(CONF_DEVICE_ID)
    )


def is_foreign_entry(entry: ConfigEntry) -> bool:
    """A version 1 entry without device id: not ours (e.g. ha_mobilealerts)."""
    return entry.version == LEGACY_ENTRY_VERSION and not entry.data.get(CONF_DEVICE_ID)


async def async_migrate_device_entries(hass: HomeAssistant) -> None:
    """Move the devices of all 2.x entries into the hub."""
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    for entry in entries:
        if is_foreign_entry(entry):
            _async_report_foreign(hass, entry)

    # Enabled entries first, then by age: the oldest enabled one becomes the hub
    legacy = sorted(
        (entry for entry in entries if is_legacy_device_entry(entry)),
        key=lambda entry: (entry.disabled_by is not None, entry.created_at),
    )
    if not legacy:
        return
    hub = next((entry for entry in entries if is_hub(entry)), legacy[0])
    # Disabled entries keep their devices disabled in an enabled hub
    all_disabled = all(entry.disabled_by is not None for entry in [hub, *legacy])
    _LOGGER.info(
        "Converting %d MOBILE-ALERTS device entries into devices of the hub",
        len(legacy),
    )

    for entry in legacy:  # the hub's own entry, if it's one of them, first
        try:
            await _async_migrate_entry(hass, hub, entry, all_disabled)
        except Exception as err:
            _LOGGER.exception(
                "Could not convert the MOBILE-ALERTS entry '%s' into a device of "
                "the hub; it stays as it is and is tried again at the next start",
                entry.title,
            )
            ir.async_create_issue(
                hass,
                DOMAIN,
                f"{ISSUE_MIGRATION_FAILED}_{entry.entry_id}",
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=ISSUE_MIGRATION_FAILED,
                translation_placeholders={
                    "title": entry.title,
                    "error": str(err) or type(err).__name__,
                },
                learn_more_url=f"{MANUAL_URL}#repair-notices",
            )
            if entry is hub:
                return  # no hub for the others; all are tried again next start
        else:
            ir.async_delete_issue(
                hass, DOMAIN, f"{ISSUE_MIGRATION_FAILED}_{entry.entry_id}"
            )


async def _async_migrate_entry(
    hass: HomeAssistant, hub: ConfigEntry, entry: ConfigEntry, all_disabled: bool
) -> None:
    """Move one 2.x entry's device into the hub; convert or remove the entry.

    On failure the entities go back and a new subentry is removed again, so
    the entry is as before: the hub must not load a subentry whose device is
    still elsewhere (HA 2026.8+ would create a second device for it).
    """
    device_id: str = entry.data[CONF_DEVICE_ID]
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    added_subentry: ConfigSubentry | None = None
    moved: list[tuple[str, er.RegistryEntryDisabler | None]] = []

    try:
        subentry = _subentry_for(hub, device_id)
        if subentry is None:
            subentry = added_subentry = ConfigSubentry(
                data=MappingProxyType(
                    {
                        key: entry.data[key]
                        for key in _SUBENTRY_KEYS
                        if key in entry.data
                    }
                ),
                subentry_type=SUBENTRY_DEVICE,
                # The device's name: 2.x named the device after data["name"]
                title=entry.data.get(CONF_NAME) or entry.title,
                unique_id=device_id,
            )
            hass.config_entries.async_add_subentry(hub, subentry)

        device = get_device(dev_reg, device_id, entry.entry_id)
        for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            disabled_by = entity.disabled_by
            if (
                disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY
                and not all_disabled
            ):
                # The registries don't adjust this when an entity changes entries
                disabled_by = (
                    er.RegistryEntryDisabler.DEVICE
                    if device is not None
                    else er.RegistryEntryDisabler.USER
                )
            ent_reg.async_update_entity(
                entity.entity_id,
                config_entry_id=hub.entry_id,
                config_subentry_id=subentry.subentry_id,
                disabled_by=disabled_by,
            )
            moved.append((entity.entity_id, entity.disabled_by))

        if device is not None:
            changes: dict[str, Any] = {}
            if (
                device.disabled_by is dr.DeviceEntryDisabler.CONFIG_ENTRY
                and not all_disabled
            ):
                changes["disabled_by"] = dr.DeviceEntryDisabler.USER
            _move_device(dev_reg, device, entry.entry_id, hub, subentry, changes)
    except Exception:
        for entity_id, disabled_by in moved:
            ent_reg.async_update_entity(
                entity_id,
                config_entry_id=entry.entry_id,
                config_subentry_id=None,
                disabled_by=disabled_by,
            )
        if added_subentry is not None:
            # Also drops the subentry from the device, if it got that far
            hass.config_entries.async_remove_subentry(hub, added_subentry.subentry_id)
        raise

    if entry.entry_id == hub.entry_id:
        hass.config_entries.async_update_entry(
            entry,
            title=HUB_TITLE,
            data={},
            unique_id=HUB_UNIQUE_ID,
            version=CONFIG_ENTRY_VERSION,
        )
    else:
        await hass.config_entries.async_remove(entry.entry_id)
    _LOGGER.debug(
        "Converted '%s' (%s) into a device of the hub", entry.title, device_id
    )


@callback
@callback
def rename_hub(hass: HomeAssistant) -> None:
    """Give the hub its new title (3.1), unless the user gave it another one."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if is_hub(entry) and entry.title == OLD_HUB_TITLE:
            hass.config_entries.async_update_entry(entry, title=HUB_TITLE)


def adopt_orphans(hass: HomeAssistant) -> None:
    """Attach our entities and devices to the hub where the hub has their device.

    Repairs a migration interrupted before the registries were saved: they
    then point at entries that no longer exist (or at the hub without the
    subentry). Also repairs what HA before 2026.1 does when an entity ID is
    changed: the entity loses its subentry, its device gets a link to the hub
    without one (removed again; a device kept only by that link is removed).
    Does nothing when everything is in place.
    """
    hub = next(
        (entry for entry in hass.config_entries.async_entries(DOMAIN) if is_hub(entry)),
        None,
    )
    if hub is None:
        return
    subentries = {sub.unique_id: sub for sub in device_subentries(hub)}
    existing = {entry.entry_id for entry in hass.config_entries.async_entries()}

    def needs_adopting(entry_id: str | None, subentry_id: str | None) -> bool:
        if entry_id == hub.entry_id:
            return subentry_id is None
        return entry_id is not None and entry_id not in existing

    ent_reg = er.async_get(hass)
    for entity in list(ent_reg.entities.values()):
        if entity.platform != DOMAIN or not needs_adopting(
            entity.config_entry_id, entity.config_subentry_id
        ):
            continue
        if subentry := subentries.get(entity.unique_id[:_DEVICE_ID_LENGTH]):
            _LOGGER.info("Attaching %s to the MOBILE-ALERTS hub", entity.entity_id)
            ent_reg.async_update_entity(
                entity.entity_id,
                config_entry_id=hub.entry_id,
                config_subentry_id=subentry.subentry_id,
            )

    dev_reg = dr.async_get(hass)
    # A device's link to the hub without a subentry. HA before 2026.1 adds it
    # when an entity ID is changed (core #157498); it keeps the device when
    # its subentry is deleted.
    stray_link = (hub.entry_id, None)
    for device in _all_devices(dev_reg):
        device_ids = [value for domain, value in device.identifiers if domain == DOMAIN]
        if not device_ids:
            continue
        owners = _device_owners(device)
        subentry = subentries.get(device_ids[0])
        if subentry is None:
            if owners == {stray_link}:
                _LOGGER.info("Removing device %s, deleted from the hub", device_ids[0])
                dev_reg.async_remove_device(device.id)
            continue
        if stray_link in owners and (hub.entry_id, subentry.subentry_id) in owners:
            dev_reg.async_update_device(
                device.id,
                remove_config_entry_id=hub.entry_id,
                remove_config_subentry_id=None,
            )
            continue
        if any(
            entry_id in existing and not needs_adopting(entry_id, subentry_id)
            for entry_id, subentry_id in owners
        ):
            continue
        _LOGGER.info("Attaching device %s to the MOBILE-ALERTS hub", device_ids[0])
        old_entry_id = next(iter(owners))[0] if owners else hub.entry_id
        _move_device(dev_reg, device, old_entry_id, hub, subentry, {})


def _subentry_for(hub: ConfigEntry, device_id: str) -> ConfigSubentry | None:
    return next(
        (sub for sub in device_subentries(hub) if sub.unique_id == device_id), None
    )


@callback
def _async_report_foreign(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Explain an entry of another integration in Repairs; leave it as it is."""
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


# ---------------------------------------------------------------------------
# Device registry, both APIs (see the module docstring)
# ---------------------------------------------------------------------------


def _moves_devices(dev_reg: dr.DeviceRegistry) -> bool:
    """HA 2026.8+: a device belongs to one entry and is moved."""
    return (
        "new_config_entry_id"
        in inspect.signature(dev_reg.async_update_device).parameters
    )


def get_device(
    dev_reg: dr.DeviceRegistry, device_id: str, config_entry_id: str
) -> dr.DeviceEntry | None:
    """The device of a Mobile Alerts device ID, of this config entry (2026.8+)."""
    identifier = (DOMAIN, device_id)
    if hasattr(dev_reg, "async_get_device_by_identifier"):  # HA 2026.8+
        return dev_reg.async_get_device_by_identifier(identifier, config_entry_id)
    return dev_reg.async_get_device(identifiers={identifier})


def _all_devices(dev_reg: dr.DeviceRegistry) -> Iterable[dr.DeviceEntry]:
    devices = list(dev_reg.devices)
    if devices and isinstance(devices[0], str):  # before HA 2026.10: device ids
        return [dev_reg.devices[device_id] for device_id in devices]
    return devices


def _device_owners(device: dr.DeviceEntry) -> set[tuple[str, str | None]]:
    """(config entry, subentry) pairs the device belongs to."""
    if hasattr(device, "config_entry_id"):  # HA 2026.8+: exactly one
        return {(device.config_entry_id, device.config_subentry_id)}
    return {
        (entry_id, subentry_id)
        for entry_id, subentry_ids in device.config_entries_subentries.items()
        for subentry_id in subentry_ids
    }


def _move_device(
    dev_reg: dr.DeviceRegistry,
    device: dr.DeviceEntry,
    old_entry_id: str,
    hub: ConfigEntry,
    subentry: ConfigSubentry,
    changes: dict[str, Any],
) -> None:
    """Give the device to the hub's subentry, away from its old entry."""
    if _moves_devices(dev_reg):
        dev_reg.async_update_device(
            device.id,
            new_config_entry_id=hub.entry_id,
            new_config_subentry_id=subentry.subentry_id,
            **changes,
        )
        return
    dev_reg.async_update_device(
        device.id,
        add_config_entry_id=hub.entry_id,
        add_config_subentry_id=subentry.subentry_id,
        **changes,
    )
    if old_entry_id != hub.entry_id:
        dev_reg.async_update_device(device.id, remove_config_entry_id=old_entry_id)
    else:
        # The hub converted in place: drop the device's link to the entry itself
        dev_reg.async_update_device(
            device.id,
            remove_config_entry_id=hub.entry_id,
            remove_config_subentry_id=None,
        )
