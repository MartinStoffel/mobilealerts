"""Entries this version can't use, and devices configured twice.

- Entries without a device id (e.g. ha_mobilealerts gateway entries, same
  domain) fail to load with a repair notice; other devices keep working.
- Entries from a newer version (after a downgrade) get a repair notice;
  Home Assistant itself refuses to load them.
- A device in YAML and in the UI: the UI wins, whatever is set up first, and
  YAML never takes over the entities of a UI entry.
"""

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mobile_alerts import async_migrate_entry
from custom_components.mobile_alerts.const import (
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    LEGACY_ENTRY_VERSION,
)
from tests.setup_helpers import (
    entity_id_for,
    poll,
    setup_one_by_one,
    setup_yaml,
    ui_entry,
)

THERMO_HYGRO = "090005AC99E2"  # MA10300
CONTACT = "1200099803A1"  # MA10800

FOREIGN_ISSUE = "foreign_config_entry"
NEWER_ISSUE = "newer_config_entries"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""


def _issue(hass: HomeAssistant, issue_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


# ---------------------------------------------------------------------------
# Repair notices
# ---------------------------------------------------------------------------


async def test_entry_without_device_id(hass: HomeAssistant, mock_api, unload_all):
    """A gateway entry of ha_mobilealerts: setup error and a notice, nothing else."""
    foreign = MockConfigEntry(
        domain=DOMAIN, version=1, title="Gateway 0123", unique_id="001D8C0E1234"
    )
    foreign.add_to_hass(hass)
    device = ui_entry(THERMO_HYGRO, "MA10300")
    device.add_to_hass(hass)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert foreign.state is ConfigEntryState.SETUP_ERROR
    assert foreign.data == {}  # Left as it is
    issue = _issue(hass, f"{FOREIGN_ISSUE}_{foreign.entry_id}")
    assert issue.translation_key == FOREIGN_ISSUE
    assert issue.translation_placeholders == {"title": "Gateway 0123"}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert device.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(foreign.entry_id)

    assert _issue(hass, f"{FOREIGN_ISSUE}_{foreign.entry_id}") is None


async def test_entry_from_newer_version(hass: HomeAssistant, mock_api, unload_all):
    """After a downgrade from 3.0: a notice that says what to do."""
    newer = MockConfigEntry(
        domain=DOMAIN, version=CONFIG_ENTRY_VERSION + 1, title="Mobile Alerts"
    )
    newer.add_to_hass(hass)
    device = ui_entry(THERMO_HYGRO, "MA10300")
    device.add_to_hass(hass)

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    assert newer.state is ConfigEntryState.MIGRATION_ERROR
    # Not set up, so not mistaken for an entry of another integration
    assert _issue(hass, f"{FOREIGN_ISSUE}_{newer.entry_id}") is None
    issue = _issue(hass, NEWER_ISSUE)
    assert issue.translation_key == NEWER_ISSUE
    assert issue.translation_placeholders == {"entries": "Mobile Alerts"}
    assert issue.severity is ir.IssueSeverity.ERROR
    assert device.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(newer.entry_id)

    assert _issue(hass, NEWER_ISSUE) is None


async def test_migration_refuses_newer_entries(hass: HomeAssistant):
    """Home Assistant before 2026.7 leaves refusing newer entries to us."""
    newer = MockConfigEntry(domain=DOMAIN, version=CONFIG_ENTRY_VERSION + 1)
    assert await async_migrate_entry(hass, newer) is False

    for version in (LEGACY_ENTRY_VERSION, CONFIG_ENTRY_VERSION):
        entry = MockConfigEntry(domain=DOMAIN, version=version)
        assert await async_migrate_entry(hass, entry) is True


async def test_no_notices_for_normal_entries(hass: HomeAssistant, mock_api, unload_all):
    """Normal device entries raise no notices."""
    await setup_one_by_one(hass, ui_entry(THERMO_HYGRO, "MA10300"))

    issues = [
        issue_id for (domain, issue_id) in ir.async_get(hass).issues if domain == DOMAIN
    ]
    assert issues == []


# ---------------------------------------------------------------------------
# Device in YAML and in the UI
# ---------------------------------------------------------------------------

YAML_DEVICES = [
    {"device_id": THERMO_HYGRO, "name": "Garden", "type": "t1"},
    {"device_id": CONTACT, "name": "Door", "type": "w"},
]


@pytest.mark.parametrize("ui_entry_loaded_first", [True, False])
async def test_device_in_yaml_and_ui(
    hass: HomeAssistant, mock_api, unload_all, caplog, ui_entry_loaded_first
):
    """The UI entry gets the device's entities in both start orders."""
    # Another UI device loads the integration first, so the YAML platform
    # doesn't set up the remaining entries on its own
    await setup_one_by_one(hass, ui_entry("090005AC99E1", "MA10100"))
    entry = ui_entry(THERMO_HYGRO, "MA10300")
    if ui_entry_loaded_first:
        await setup_one_by_one(hass, entry)
        await setup_yaml(hass, YAML_DEVICES)
    else:
        entry.add_to_hass(hass)  # Known, not loaded yet
        await setup_yaml(hass, YAML_DEVICES)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    registry = er.async_get(hass)
    t1 = registry.async_get(entity_id_for(hass, f"{THERMO_HYGRO}t1"))
    assert t1.config_entry_id == entry.entry_id
    assert hass.states.get(t1.entity_id).state != STATE_UNAVAILABLE
    # The other YAML device is still set up from YAML
    door = registry.async_get(entity_id_for(hass, f"{CONTACT}w"))
    assert door.config_entry_id is None
    assert hass.states.get(door.entity_id).state != STATE_UNAVAILABLE

    assert "configured in both YAML" in caplog.text
    assert "does not generate unique IDs" not in caplog.text
    assert sorted(await poll(hass, mock_api)) == sorted(
        ["090005AC99E1", THERMO_HYGRO, CONTACT]
    )


async def test_yaml_leaves_disabled_ui_entry_alone(
    hass: HomeAssistant, mock_api, unload_all
):
    """A disabled UI entry keeps its entities; YAML doesn't take them over."""
    (entry,) = await setup_one_by_one(hass, ui_entry(THERMO_HYGRO, "MA10300"))
    t1 = entity_id_for(hass, f"{THERMO_HYGRO}t1")
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await setup_yaml(hass, YAML_DEVICES)

    assert er.async_get(hass).async_get(t1).config_entry_id == entry.entry_id
    assert await poll(hass, mock_api) == [CONTACT]
