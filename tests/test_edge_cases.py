"""Entries this version can't use, and devices configured twice.

- Entries without a device id (e.g. ha_mobilealerts gateway entries, same
  domain) are left as they are, with a repair notice; the devices are fine.
- Entries from a newer version (after a downgrade) get a repair notice;
  they don't load.
- A device in YAML and in the hub: the hub wins, whatever is set up first,
  and YAML never takes over the hub's entities.
"""

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mobile_alerts import async_migrate_entry
from custom_components.mobile_alerts.const import (
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    LEGACY_ENTRY_VERSION,
)
from tests.setup_helpers import (
    entity_id_for,
    hub_entry,
    migrate,
    poll,
    setup_hub,
    setup_yaml,
    subentry_for,
    ui_entry,
)

THERMOMETER = "090005AC99E1"  # MA10100
THERMO_HYGRO = "090005AC99E2"  # MA10300
CONTACT = "1200099803A1"  # MA10800

FOREIGN_ISSUE = "foreign_config_entry"
NEWER_ISSUE = "newer_config_entries"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


def _issue(hass: HomeAssistant, issue_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


def _our_issues(hass: HomeAssistant) -> list[str]:
    return [
        issue_id for (domain, issue_id) in ir.async_get(hass).issues if domain == DOMAIN
    ]


# ---------------------------------------------------------------------------
# Repair notices
# ---------------------------------------------------------------------------


async def test_entry_without_device_id(hass: HomeAssistant, mock_api):
    """A gateway entry of ha_mobilealerts: a notice, left as it is."""
    foreign = MockConfigEntry(
        domain=DOMAIN, version=1, title="Gateway 0123", unique_id="001D8C0E1234"
    )
    hub = await migrate(hass, foreign, ui_entry(THERMO_HYGRO, "MA10300"))

    assert foreign.state is ConfigEntryState.MIGRATION_ERROR
    assert foreign.version == 1
    assert foreign.data == {}
    issue = _issue(hass, f"{FOREIGN_ISSUE}_{foreign.entry_id}")
    assert issue.translation_key == FOREIGN_ISSUE
    assert issue.translation_placeholders == {"title": "Gateway 0123"}
    assert issue.severity is ir.IssueSeverity.WARNING
    assert hub.state is ConfigEntryState.LOADED
    assert subentry_for(hub, THERMO_HYGRO)

    await hass.config_entries.async_remove(foreign.entry_id)

    assert _issue(hass, f"{FOREIGN_ISSUE}_{foreign.entry_id}") is None


async def test_entry_from_newer_version(hass: HomeAssistant, mock_api):
    """After a downgrade from a newer version: a notice that says what to do."""
    newer = MockConfigEntry(
        domain=DOMAIN, version=CONFIG_ENTRY_VERSION + 1, title="Mobile Alerts"
    )
    hub = await migrate(hass, newer, ui_entry(THERMO_HYGRO, "MA10300"))

    assert newer.state is ConfigEntryState.MIGRATION_ERROR
    # Not mistaken for an entry of another integration, not converted
    assert _issue(hass, f"{FOREIGN_ISSUE}_{newer.entry_id}") is None
    assert newer.version == CONFIG_ENTRY_VERSION + 1
    issue = _issue(hass, NEWER_ISSUE)
    assert issue.translation_key == NEWER_ISSUE
    assert issue.translation_placeholders == {"entries": "Mobile Alerts"}
    assert issue.severity is ir.IssueSeverity.ERROR
    assert hub.state is ConfigEntryState.LOADED

    await hass.config_entries.async_remove(newer.entry_id)

    assert _issue(hass, NEWER_ISSUE) is None


async def test_migrate_entry_accepts_only_the_hub(hass: HomeAssistant):
    """Newer entries and version 1 entries left over don't load.

    Home Assistant before 2026.7 leaves refusing newer entries to us; 2.x
    entries are converted at startup, one still here failed (or is foreign).
    """
    newer = MockConfigEntry(domain=DOMAIN, version=CONFIG_ENTRY_VERSION + 1)
    assert await async_migrate_entry(hass, newer) is False
    assert await async_migrate_entry(hass, ui_entry(THERMO_HYGRO, "MA10300")) is False
    foreign = MockConfigEntry(domain=DOMAIN, version=LEGACY_ENTRY_VERSION)
    assert await async_migrate_entry(hass, foreign) is False

    assert await async_migrate_entry(hass, hub_entry()) is True


async def test_no_notices_for_normal_entries(hass: HomeAssistant, mock_api):
    """Converted device entries and the hub raise no notices."""
    await migrate(hass, ui_entry(THERMO_HYGRO, "MA10300"))

    assert _our_issues(hass) == []


# ---------------------------------------------------------------------------
# Device in YAML and in the UI
# ---------------------------------------------------------------------------

YAML_DEVICES = [
    {"device_id": THERMO_HYGRO, "name": "Garden", "type": "t1"},
    {"device_id": CONTACT, "name": "Door", "type": "w"},
]


@pytest.mark.parametrize("hub_loaded_first", [True, False])
async def test_device_in_yaml_and_hub(
    hass: HomeAssistant, mock_api, caplog, hub_loaded_first
):
    """The hub gets the device's entities in both start orders."""
    entry = await setup_hub(hass, (THERMOMETER, "MA10100"), (THERMO_HYGRO, "MA10300"))
    if hub_loaded_first:
        await setup_yaml(hass, YAML_DEVICES)
    else:
        # Known, not loaded yet when YAML is set up
        await hass.config_entries.async_unload(entry.entry_id)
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
    mock_api.state.requests.clear()
    await poll(hass, mock_api)
    # The hub's request and the YAML request
    assert sorted(r["deviceids"] for r in mock_api.state.requests) == [
        [THERMOMETER, THERMO_HYGRO],
        [CONTACT],
    ]


async def test_yaml_leaves_disabled_hub_alone(hass: HomeAssistant, mock_api):
    """A disabled hub keeps its entities; YAML doesn't take them over."""
    entry = await setup_hub(hass, (THERMO_HYGRO, "MA10300"))
    t1 = entity_id_for(hass, f"{THERMO_HYGRO}t1")
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    await setup_yaml(hass, YAML_DEVICES)

    assert er.async_get(hass).async_get(t1).config_entry_id == entry.entry_id
    assert await poll(hass, mock_api) == [CONTACT]
