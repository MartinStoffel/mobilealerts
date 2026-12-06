"""Tests for converting 2.x device entries into devices of the hub (migration.py).

The registry is filled like 2.3.x left it; starting the integration runs the
migration. What users keep (entity IDs, customizations, history) across the
whole contract: tests/test_upgrade_contract.py.
"""

from datetime import timedelta
from types import MappingProxyType
from unittest.mock import patch

import pytest
from homeassistant.config_entries import (
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigSubentry,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mobile_alerts import migration
from custom_components.mobile_alerts.const import (
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    HUB_TITLE,
    HUB_UNIQUE_ID,
)
from tests.registry_helpers import (
    device_config_entries,
    device_subentries,
    get_device,
)
from tests.setup_helpers import hub_entry, subentry_for, ui_entry

THERMOMETER = "090005AC99E1"  # MA10100: t1
THERMO_HYGRO = "090005AC99E2"  # MA10300: t1, t2, h
ROOM_CLIMATE = "090005AC99E3"  # MA10230: t1, h

KEYS = {THERMOMETER: ["t1"], THERMO_HYGRO: ["t1", "h"], ROOM_CLIMATE: ["t1", "h"]}
FAILED_ISSUE = "migration_failed"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


def _entry(device_id: str, model: str, age_days: int, **kwargs) -> MockConfigEntry:
    """A 2.x entry created age_days ago."""
    entry = ui_entry(device_id, model)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=entry.unique_id,
        title=entry.title,
        data=dict(entry.data),
        **kwargs,
    )
    object.__setattr__(entry, "created_at", dt_util.utcnow() - timedelta(days=age_days))
    return entry


def _register(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    """The device and entities 2.3.x registered for the entry."""
    device_id = entry.data["device_id"]
    disabled = entry.disabled_by is not None
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, device_id)},
        name=entry.data["name"],
        manufacturer="Mobile Alerts",
    )
    if disabled:
        device = dr.async_get(hass).async_update_device(
            device.id, disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY
        )
    for key in [*KEYS[device_id], "_battery"]:
        er.async_get(hass).async_get_or_create(
            "sensor",
            DOMAIN,
            f"{device_id}{key}",
            config_entry=entry,
            device_id=device.id,
            disabled_by=er.RegistryEntryDisabler.CONFIG_ENTRY if disabled else None,
        )
    return device


async def _start(hass: HomeAssistant, *entries: MockConfigEntry) -> MockConfigEntry:
    """Add the 2.x entries with their registry, start the integration; the hub."""
    for entry in entries:
        entry.add_to_hass(hass)
        _register(hass, entry)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    return _hub(hass)


def _hub(hass: HomeAssistant) -> MockConfigEntry:
    (hub,) = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.version == CONFIG_ENTRY_VERSION
    ]
    return hub


def _entity(hass: HomeAssistant, unique_id: str) -> er.RegistryEntry:
    registry = er.async_get(hass)
    return registry.async_get(registry.async_get_entity_id("sensor", DOMAIN, unique_id))


def _assert_moved(hass: HomeAssistant, hub: MockConfigEntry, device_id: str) -> None:
    """Device and entities belong to the hub's subentry for the device."""
    subentry = subentry_for(hub, device_id)
    device = get_device(hass, device_id, hub.entry_id)
    assert device_config_entries(device) == {hub.entry_id}
    assert device_subentries(device, hub.entry_id) == {subentry.subentry_id}
    for key in [*KEYS[device_id], "_battery"]:
        entity = _entity(hass, f"{device_id}{key}")
        assert entity.config_entry_id == hub.entry_id
        assert entity.config_subentry_id == subentry.subentry_id
        assert entity.device_id == device.id


def _registry_state(hass: HomeAssistant) -> tuple:
    entities = sorted(
        (e.entity_id, e.config_entry_id, e.config_subentry_id, e.disabled_by)
        for e in er.async_get(hass).entities.values()
        if e.platform == DOMAIN
    )
    entries = sorted(
        (e.entry_id, e.version, e.title, tuple(e.subentries))
        for e in hass.config_entries.async_entries(DOMAIN)
    )
    return entities, entries


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


async def test_entries_become_devices_of_the_hub(hass: HomeAssistant, mock_api):
    """The oldest entry becomes the hub, the others are removed; nothing is lost."""
    oldest = _entry(THERMO_HYGRO, "MA10300", age_days=30)
    middle = _entry(ROOM_CLIMATE, "MA10230", age_days=20)
    newest = _entry(THERMOMETER, "MA10100", age_days=10)
    devices = {}
    for entry in (newest, oldest, middle):
        entry.add_to_hass(hass)
        devices[entry.data["device_id"]] = _register(hass, entry).id
    entity_ids = {
        e.unique_id: e.entity_id for e in er.async_get(hass).entities.values()
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    (hub,) = hass.config_entries.async_entries(DOMAIN)
    assert hub.entry_id == oldest.entry_id
    assert hub.version == CONFIG_ENTRY_VERSION
    assert hub.title == HUB_TITLE
    assert hub.unique_id == HUB_UNIQUE_ID
    assert dict(hub.data) == {}
    assert hub.state is ConfigEntryState.LOADED
    assert [
        (sub.unique_id, sub.title, dict(sub.data)) for sub in hub.subentries.values()
    ] == [
        (
            THERMO_HYGRO,
            f"Dev {THERMO_HYGRO}",
            {"device_id": THERMO_HYGRO, "model_id": "MA10300"},
        ),
        (
            ROOM_CLIMATE,
            f"Dev {ROOM_CLIMATE}",
            {"device_id": ROOM_CLIMATE, "model_id": "MA10230"},
        ),
        (
            THERMOMETER,
            f"Dev {THERMOMETER}",
            {"device_id": THERMOMETER, "model_id": "MA10100"},
        ),
    ]
    for device_id, device in devices.items():
        _assert_moved(hass, hub, device_id)
        assert get_device(hass, device_id, hub.entry_id).id == device
    # Same entity ids; the hub's setup added the entities 2.x had as well
    for unique_id, entity_id in entity_ids.items():
        assert _entity(hass, unique_id).entity_id == entity_id
        assert hass.states.get(entity_id).state != "unavailable"
    # One request for all devices
    assert mock_api.state.requests[-1]["deviceids"] == [
        THERMO_HYGRO,
        ROOM_CLIMATE,
        THERMOMETER,
    ]


async def test_oldest_enabled_entry_becomes_the_hub(hass: HomeAssistant, mock_api):
    """A disabled entry doesn't become the hub, even when it's the oldest."""
    disabled = _entry(
        THERMOMETER, "MA10100", age_days=30, disabled_by=ConfigEntryDisabler.USER
    )
    enabled = _entry(THERMO_HYGRO, "MA10300", age_days=10)

    hub = await _start(hass, disabled, enabled)

    assert hub.entry_id == enabled.entry_id
    assert hub.disabled_by is None
    assert hass.config_entries.async_get_entry(disabled.entry_id) is None


async def test_into_an_existing_hub(hass: HomeAssistant, mock_api):
    """2.x entries next to a hub: their devices join it."""
    existing = hub_entry((ROOM_CLIMATE, "MA10230"))
    existing.add_to_hass(hass)
    old = _entry(THERMO_HYGRO, "MA10300", age_days=30)

    hub = await _start(hass, old)

    assert hub.entry_id == existing.entry_id
    assert [sub.unique_id for sub in hub.subentries.values()] == [
        ROOM_CLIMATE,
        THERMO_HYGRO,
    ]
    assert hass.config_entries.async_get_entry(old.entry_id) is None
    _assert_moved(hass, hub, THERMO_HYGRO)
    assert hub.state is ConfigEntryState.LOADED
    # 2.x registered "Mobile Alerts"; 3.1 writes the new name
    assert get_device(hass, THERMO_HYGRO, hub.entry_id).manufacturer == "MOBILE-ALERTS"


@pytest.mark.parametrize(
    ("title", "expected"),
    [("Mobile Alerts", "MOBILE-ALERTS"), ("My sensors", "My sensors")],
)
async def test_hub_gets_the_new_title(
    hass: HomeAssistant, mock_api, title: str, expected: str
):
    """3.1: the hub's title "Mobile Alerts" becomes "MOBILE-ALERTS", a user's stays.

    Only the hub's: an entry of another integration keeps its title.
    """
    hub = hub_entry((ROOM_CLIMATE, "MA10230"))
    hub.add_to_hass(hass)
    hass.config_entries.async_update_entry(hub, title=title)
    foreign = MockConfigEntry(domain=DOMAIN, version=1, title=title, data={})
    foreign.add_to_hass(hass)

    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()

    assert hub.title == expected
    assert hub.state is ConfigEntryState.LOADED
    assert foreign.title == title


@pytest.mark.parametrize(
    ("data", "subentry_data"),
    [
        # Before 2.3: the model in "type", no "model_id"
        ({"type": "MA10300"}, {"type": "MA10300"}),
        # Before 2.0: a measurement key in "type"
        ({"type": "t1"}, {"type": "t1"}),
    ],
)
async def test_older_entry_formats(hass: HomeAssistant, mock_api, data, subentry_data):
    """What older entries stored in "type" is kept: it decides the entities."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=THERMO_HYGRO,
        title="Garden",
        data={"device_id": THERMO_HYGRO, "name": "Garden", **data},
    )

    hub = await _start(hass, entry)

    subentry = subentry_for(hub, THERMO_HYGRO)
    assert subentry.title == "Garden"
    assert dict(subentry.data) == {"device_id": THERMO_HYGRO, **subentry_data}
    _assert_moved(hass, hub, THERMO_HYGRO)
    # Also without a known model ("t1")
    assert get_device(hass, THERMO_HYGRO, hub.entry_id).manufacturer == "MOBILE-ALERTS"


async def test_device_name_comes_from_the_entry_data(hass: HomeAssistant, mock_api):
    """2.x named the device after data["name"]; a renamed entry title doesn't count."""
    entry = _entry(THERMO_HYGRO, "MA10300", age_days=1)
    entry.add_to_hass(hass)
    _register(hass, entry)
    hass.config_entries.async_update_entry(entry, title="Renamed in the UI")

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    hub = _hub(hass)
    assert subentry_for(hub, THERMO_HYGRO).title == f"Dev {THERMO_HYGRO}"
    assert get_device(hass, THERMO_HYGRO, hub.entry_id).name == f"Dev {THERMO_HYGRO}"


# ---------------------------------------------------------------------------
# Disabled entries
# ---------------------------------------------------------------------------


async def test_disabled_entry_keeps_its_device_disabled(hass: HomeAssistant, mock_api):
    """In the enabled hub, the device of a disabled entry stays disabled."""
    enabled = _entry(THERMO_HYGRO, "MA10300", age_days=30)
    disabled = _entry(
        ROOM_CLIMATE, "MA10230", age_days=10, disabled_by=ConfigEntryDisabler.USER
    )
    enabled.add_to_hass(hass)
    _register(hass, enabled)
    disabled.add_to_hass(hass)
    _register(hass, disabled)
    # Disabled by the user before the entry was: stays disabled by the user
    er.async_get(hass).async_update_entity(
        _entity(hass, f"{ROOM_CLIMATE}h").entity_id,
        disabled_by=er.RegistryEntryDisabler.USER,
    )

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    hub = _hub(hass)
    assert hub.disabled_by is None
    device = get_device(hass, ROOM_CLIMATE, hub.entry_id)
    assert device.disabled_by is dr.DeviceEntryDisabler.USER
    assert _entity(hass, f"{ROOM_CLIMATE}t1").disabled_by is (
        er.RegistryEntryDisabler.DEVICE
    )
    assert _entity(hass, f"{ROOM_CLIMATE}h").disabled_by is (
        er.RegistryEntryDisabler.USER
    )
    assert hass.states.get(_entity(hass, f"{ROOM_CLIMATE}t1").entity_id) is None
    # The enabled entry's device is untouched
    assert get_device(hass, THERMO_HYGRO, hub.entry_id).disabled_by is None
    assert _entity(hass, f"{THERMO_HYGRO}t1").disabled_by is None
    # Enabling the device brings its entities back (not the user's one)
    dr.async_get(hass).async_update_device(device.id, disabled_by=None)
    await hass.async_block_till_done()
    assert _entity(hass, f"{ROOM_CLIMATE}t1").disabled_by is None
    assert _entity(hass, f"{ROOM_CLIMATE}h").disabled_by is (
        er.RegistryEntryDisabler.USER
    )


async def test_all_entries_disabled(hass: HomeAssistant, mock_api):
    """All disabled: a disabled hub; enabling it enables all devices."""
    first = _entry(
        THERMO_HYGRO, "MA10300", age_days=30, disabled_by=ConfigEntryDisabler.USER
    )
    second = _entry(
        ROOM_CLIMATE, "MA10230", age_days=10, disabled_by=ConfigEntryDisabler.USER
    )

    hub = await _start(hass, first, second)

    assert hub.entry_id == first.entry_id
    assert hub.disabled_by is ConfigEntryDisabler.USER
    for device_id in (THERMO_HYGRO, ROOM_CLIMATE):
        _assert_moved(hass, hub, device_id)
        assert _entity(hass, f"{device_id}t1").disabled_by is (
            er.RegistryEntryDisabler.CONFIG_ENTRY
        )

    await hass.config_entries.async_set_disabled_by(hub.entry_id, None)
    await hass.async_block_till_done()

    assert hub.state is ConfigEntryState.LOADED
    for device_id in (THERMO_HYGRO, ROOM_CLIMATE):
        assert get_device(hass, device_id, hub.entry_id).disabled_by is None
        entity = _entity(hass, f"{device_id}t1")
        assert entity.disabled_by is None
        assert hass.states.get(entity.entity_id).state != "unavailable"


# ---------------------------------------------------------------------------
# Running again, failures, interrupted migrations
# ---------------------------------------------------------------------------


async def test_running_again_changes_nothing(hass: HomeAssistant, mock_api):
    """Every start runs the migration: once done, it changes nothing."""
    await _start(
        hass,
        _entry(THERMO_HYGRO, "MA10300", age_days=30),
        _entry(ROOM_CLIMATE, "MA10230", age_days=10),
    )
    before = _registry_state(hass)

    await migration.async_migrate_device_entries(hass)
    migration.adopt_orphans(hass)

    assert _registry_state(hass) == before


async def test_failed_entry_is_tried_again(hass: HomeAssistant, mock_api):
    """A failing entry is put back as it was, with a notice; the next start converts it."""
    first = _entry(THERMO_HYGRO, "MA10300", age_days=30)
    second = _entry(ROOM_CLIMATE, "MA10230", age_days=10)
    original_move = migration._move_device

    def failing_move(dev_reg, device, old_entry_id, *args):
        if old_entry_id == second.entry_id:
            raise RuntimeError("registry trouble")
        original_move(dev_reg, device, old_entry_id, *args)

    with patch.object(migration, "_move_device", failing_move):
        hub = await _start(hass, first, second)

    assert second.version == 1
    assert second.state is ConfigEntryState.MIGRATION_ERROR
    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, f"{FAILED_ISSUE}_{second.entry_id}"
    )
    assert issue.translation_placeholders == {
        "title": second.title,
        "error": "registry trouble",
    }
    assert hub.state is ConfigEntryState.LOADED
    _assert_moved(hass, hub, THERMO_HYGRO)
    # Put back: the hub doesn't have the device, the entities are on the entry
    assert [sub.unique_id for sub in hub.subentries.values()] == [THERMO_HYGRO]
    for key in KEYS[ROOM_CLIMATE]:
        entity = _entity(hass, f"{ROOM_CLIMATE}{key}")
        assert entity.config_entry_id == second.entry_id
        assert entity.config_subentry_id is None

    # The next start
    await hass.config_entries.async_unload(hub.entry_id)
    await migration.async_migrate_device_entries(hass)
    migration.adopt_orphans(hass)
    assert await hass.config_entries.async_setup(hub.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_get_entry(second.entry_id) is None
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, f"{FAILED_ISSUE}_{second.entry_id}")
        is None
    )
    _assert_moved(hass, hub, ROOM_CLIMATE)
    entity_id = _entity(hass, f"{ROOM_CLIMATE}t1").entity_id
    assert hass.states.get(entity_id).state != "unavailable"


async def test_failing_hub_entry_leaves_all_as_they_are(hass: HomeAssistant, mock_api):
    """The entry that becomes the hub fails: no hub; all tried again next start."""
    first = _entry(THERMO_HYGRO, "MA10300", age_days=30)
    second = _entry(ROOM_CLIMATE, "MA10230", age_days=10)
    for entry in (first, second):
        entry.add_to_hass(hass)
        _register(hass, entry)

    with patch.object(
        migration, "_move_device", side_effect=RuntimeError("registry trouble")
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()

    assert first.version == 1
    assert second.version == 1
    assert first.subentries == {}
    assert _entity(hass, f"{THERMO_HYGRO}t1").config_entry_id == first.entry_id
    assert _entity(hass, f"{THERMO_HYGRO}t1").config_subentry_id is None
    assert hass.config_entries.async_get_entry(second.entry_id) is not None
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, f"{FAILED_ISSUE}_{first.entry_id}")
    assert not issues.async_get_issue(DOMAIN, f"{FAILED_ISSUE}_{second.entry_id}")


async def test_interrupted_before_registries_were_saved(hass: HomeAssistant, mock_api):
    """Config entries saved, registries not: the next start adopts the orphans.

    Home Assistant saves the registries some seconds after the config entries.
    Stopped in between, the hub has its subentries, but the entities and
    devices still point at the removed entry (and at the hub's entry without
    subentry).
    """
    first = _entry(THERMO_HYGRO, "MA10300", age_days=30)
    second = _entry(ROOM_CLIMATE, "MA10230", age_days=10)
    devices = {}
    for entry in (first, second):
        entry.add_to_hass(hass)
        devices[entry.data["device_id"]] = _register(hass, entry).id
    entity_ids = {
        e.unique_id: e.entity_id for e in er.async_get(hass).entities.values()
    }
    # The config entries as the migration saved them...
    for entry in (first, second):
        device_id = entry.data["device_id"]
        hass.config_entries.async_add_subentry(
            first,
            ConfigSubentry(
                data=MappingProxyType(
                    {"device_id": device_id, "model_id": entry.data["model_id"]}
                ),
                subentry_type="device",
                title=entry.data["name"],
                unique_id=device_id,
            ),
        )
    hass.config_entries.async_update_entry(
        first, title=HUB_TITLE, data={}, unique_id=HUB_UNIQUE_ID, version=2
    )
    # ...with the registries as they were before (removal without cleanup)
    with (
        patch.object(dr.DeviceRegistry, "async_clear_config_entry"),
        patch.object(er.EntityRegistry, "async_clear_config_entry"),
    ):
        await hass.config_entries.async_remove(second.entry_id)
    assert _entity(hass, f"{ROOM_CLIMATE}t1").config_entry_id == second.entry_id

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    hub = _hub(hass)
    for device_id, device in devices.items():
        _assert_moved(hass, hub, device_id)
        assert get_device(hass, device_id, hub.entry_id).id == device
    for unique_id, entity_id in entity_ids.items():
        assert _entity(hass, unique_id).entity_id == entity_id
        assert hass.states.get(entity_id).state != "unavailable"


async def test_repairs_what_entity_renames_leave(hass: HomeAssistant, mock_api):
    """HA before 2026.1: changing an entity ID drops its subentry (core #157498).

    The entity loses its subentry, and its device gets a link to the hub
    without one, which keeps the device when its subentry is deleted. The
    next start repairs both and removes a device kept only by that link.
    """
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    if migration._moves_devices(dev_reg):
        pytest.skip("HA 2026.8+: a device has one config entry and subentry")
    hub = await _start(
        hass, _entry(THERMOMETER, "MA10100", 2), _entry(THERMO_HYGRO, "MA10300", 1)
    )
    # What the bug leaves for both devices...
    for device_id in (THERMOMETER, THERMO_HYGRO):
        dev_reg.async_update_device(
            get_device(hass, device_id, hub.entry_id).id,
            add_config_entry_id=hub.entry_id,
            add_config_subentry_id=None,
        )
    ent_reg.async_update_entity(
        _entity(hass, f"{THERMO_HYGRO}t1").entity_id, config_subentry_id=None
    )
    # ...then one is deleted: the device and the renamed entity stay
    hass.config_entries.async_remove_subentry(
        hub, subentry_for(hub, THERMO_HYGRO).subentry_id
    )
    await hass.async_block_till_done()
    left_over = get_device(hass, THERMO_HYGRO, hub.entry_id)
    assert left_over is not None
    # (after the hub's reload: it would give the entity its subentry back)
    ent_reg.async_update_entity(
        _entity(hass, f"{THERMOMETER}t1").entity_id, config_subentry_id=None
    )

    migration.adopt_orphans(hass)  # at every start
    await hass.async_block_till_done()

    _assert_moved(hass, hub, THERMOMETER)
    assert dev_reg.async_get(left_over.id) is None
    assert ent_reg.async_get_entity_id("sensor", DOMAIN, f"{THERMO_HYGRO}t1") is None
    # Deleting the repaired device removes it
    hass.config_entries.async_remove_subentry(
        hub, subentry_for(hub, THERMOMETER).subentry_id
    )
    await hass.async_block_till_done()
    assert get_device(hass, THERMOMETER, hub.entry_id) is None
