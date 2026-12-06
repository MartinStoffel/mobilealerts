"""Tests for scripts/registry_snapshot.py, run on storage written by Home Assistant."""

import importlib.util
import json
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, flush_store

from custom_components.mobile_alerts.const import (
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    HUB_UNIQUE_ID,
)
from tests.registry_helpers import get_device
from tests.setup_helpers import subentry_for, ui_entry

SCRIPT = Path(__file__).parent.parent / "scripts" / "registry_snapshot.py"
STORES = ("core.config_entries", "core.entity_registry", "core.device_registry")


def _load_script():
    spec = importlib.util.spec_from_file_location("registry_snapshot", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


registry_snapshot = _load_script()


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations defined in the test dir."""


DEVICES = (
    ("090005AC99E1", "Attic", "MA10100"),
    ("1200099803A1", "Front Door", "MA10800"),
)


@pytest.fixture
async def loaded(hass: HomeAssistant, mock_api):
    """The hub with two devices, plus an entity of another integration."""
    hub = MockConfigEntry(
        domain=DOMAIN,
        version=CONFIG_ENTRY_VERSION,
        unique_id=HUB_UNIQUE_ID,
        title="Mobile Alerts",
        subentries_data=[
            {
                "subentry_type": "device",
                "title": title,
                "unique_id": device_id,
                "data": {"device_id": device_id, "model_id": model},
            }
            for device_id, title, model in DEVICES
        ],
    )
    hub.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("sensor", "other", "foreign")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    yield hub
    await hass.config_entries.async_unload(hub.entry_id)


async def _write_storage(hass: HomeAssistant, hass_storage, config_dir: Path) -> Path:
    """Save the registries now and write them where HA keeps them."""
    hass.config_entries._async_schedule_save()
    await flush_store(hass.config_entries._store)
    await flush_store(er.async_get(hass)._store)
    await flush_store(dr.async_get(hass)._store)
    storage = config_dir / ".storage"
    storage.mkdir(parents=True, exist_ok=True)
    for key in STORES:
        (storage / key).write_text(json.dumps(hass_storage[key]))
    return config_dir


async def test_snapshot_contains_only_mobile_alerts(
    hass: HomeAssistant, hass_storage, loaded, tmp_path
):
    """Entries, devices and entities of this integration, nothing else."""
    config_dir = await _write_storage(hass, hass_storage, tmp_path)

    snapshot = registry_snapshot.take_snapshot(config_dir)

    assert set(snapshot["config_entries"]) == {loaded.entry_id}
    assert set(snapshot["devices"]) == {
        "mobile_alerts:090005AC99E1",
        "mobile_alerts:1200099803A1",
    }
    assert set(snapshot["entities"]) == {
        "sensor/090005AC99E1t1",
        "sensor/090005AC99E1_battery",
        "sensor/090005AC99E1_last_seen",
        "sensor/1200099803A1w",
        "sensor/1200099803A1_battery",
        "sensor/1200099803A1_last_seen",
    }
    subentry_id = subentry_for(loaded, "090005AC99E1").subentry_id
    device = snapshot["devices"]["mobile_alerts:090005AC99E1"]
    assert device["config_entries"] == [loaded.entry_id]
    assert device["config_entries_subentries"] == {loaded.entry_id: [subentry_id]}
    temperature = snapshot["entities"]["sensor/090005AC99E1t1"]
    assert temperature["entity_id"] == "sensor.attic_temperature_t1"
    assert temperature["unit_of_measurement"] == "°C"
    assert temperature["state_class"] == "measurement"
    subentry = snapshot["config_entries"][loaded.entry_id]["subentries"][subentry_id]
    assert subentry["data"]["model_id"] == "MA10100"
    assert subentry["title"] == "Attic"
    assert snapshot["deleted_entities"] == []


async def test_compare_reports_each_change(
    hass: HomeAssistant, hass_storage, loaded, tmp_path, capsys
):
    """Renames, area changes and deletions show up; identical snapshots don't."""
    before_file = tmp_path / "before.json"
    after_file = tmp_path / "after.json"
    config_dir = await _write_storage(hass, hass_storage, tmp_path / "config")
    assert (
        registry_snapshot.main(["--config", str(config_dir), "-o", str(before_file)])
        == 0
    )

    # Unloaded first: HA before 2026.1 adds a renamed entity again without
    # its subentry, and links its device to the hub without one (fixed in
    # core #157498). This test is about the compare, not about that.
    assert await hass.config_entries.async_unload(loaded.entry_id)
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    ent_reg.async_update_entity(
        "sensor.attic_temperature_t1", new_entity_id="sensor.attic_temp"
    )
    ent_reg.async_remove("sensor.front_door_battery")
    area = ar.async_get(hass).async_create("Attic")
    device = get_device(hass, "090005AC99E1", loaded.entry_id)
    dev_reg.async_update_device(device.id, area_id=area.id)
    await _write_storage(hass, hass_storage, config_dir)
    assert (
        registry_snapshot.main(["--config", str(config_dir), "-o", str(after_file)])
        == 0
    )

    differences = registry_snapshot.compare(
        json.loads(before_file.read_text()), json.loads(after_file.read_text())
    )
    assert differences == [
        "devices: ~ mobile_alerts:090005AC99E1 area_id: None -> 'attic'",
        "entities: - removed sensor/1200099803A1_battery (sensor.front_door_battery)",
        (
            "entities: ~ sensor/090005AC99E1t1 (sensor.attic_temp) entity_id: "
            "'sensor.attic_temperature_t1' -> 'sensor.attic_temp'"
        ),
        "deleted_entities: + sensor/1200099803A1_battery (HA keeps it as deleted)",
    ]

    capsys.readouterr()
    assert registry_snapshot.main(["--compare", str(before_file), str(after_file)]) == 1
    assert "sensor.attic_temp" in capsys.readouterr().out
    assert (
        registry_snapshot.main(["--compare", str(before_file), str(before_file)]) == 0
    )
    assert capsys.readouterr().out.endswith("No differences.\n")


def test_compare_expects_the_new_manufacturer(capsys):
    """3.1's manufacturer "MOBILE-ALERTS" is expected; other changes aren't."""

    def snapshot(manufacturer: str) -> dict:
        return {
            "devices": {"mobile_alerts:090005AC99E1": {"manufacturer": manufacturer}}
        }

    before = snapshot("Mobile Alerts")

    assert registry_snapshot.compare(before, snapshot("MOBILE-ALERTS")) == []
    assert (
        registry_snapshot.renamed_manufacturers(before, snapshot("MOBILE-ALERTS")) == 1
    )
    assert registry_snapshot.compare(before, snapshot("Someone else")) == [
        (
            "devices: ~ mobile_alerts:090005AC99E1 manufacturer: "
            "'Mobile Alerts' -> 'Someone else'"
        )
    ]
    assert registry_snapshot.compare(snapshot("MOBILE-ALERTS"), before) != []


async def test_compare_to_hub(hass: HomeAssistant, hass_storage, mock_api, tmp_path):
    """2.x before, 3.0 after: only the move into the hub; problems are named."""
    entries = [ui_entry(device_id, model) for device_id, _, model in DEVICES]
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    for entry in entries:  # The registry as 2.3.x left it
        entry.add_to_hass(hass)
        device_id = entry.data["device_id"]
        device = dev_reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
        )
        ent_reg.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{device_id}_battery",
            config_entry=entry,
            device_id=device.id,
        )
    config_dir = await _write_storage(hass, hass_storage, tmp_path / "config")
    before = registry_snapshot.take_snapshot(config_dir)

    # Only the migration: the hub can't load, so it adds nothing of its own
    mock_api.state.mode = "http500"
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    await _write_storage(hass, hass_storage, config_dir)
    after = registry_snapshot.take_snapshot(config_dir)

    assert registry_snapshot.compare(before, after) != []
    assert registry_snapshot.compare(before, after, to_hub=True) == []

    # A device that didn't make it into the hub
    broken = json.loads(json.dumps(after))
    (hub,) = broken["config_entries"].values()
    hub["subentries"] = {
        subentry_id: sub
        for subentry_id, sub in hub["subentries"].items()
        if sub["unique_id"] != "1200099803A1"
    }
    problems = registry_snapshot.compare(before, broken, to_hub=True)
    assert (
        "config_entries: ! 1200099803A1 (Dev 1200099803A1) is not a device of the hub"
        in problems
    )
    assert any(
        line.startswith("entities: ! sensor/1200099803A1_battery") for line in problems
    )
    assert (
        "devices: ! mobile_alerts:1200099803A1 is not in the hub's subentry for it"
        in problems
    )
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "stored",
    [
        # HA before 2026.8: several config entries per device
        {"config_entries": ["E1"], "config_entries_subentries": {"E1": [None]}},
        # HA 2026.8+: exactly one config entry per device
        {"config_entry_id": "E1", "config_subentry_id": None},
    ],
)
def test_device_config_entries_same_shape_on_all_versions(tmp_path, stored):
    """Snapshots compare equal across HA's two device storage formats."""
    storage = tmp_path / ".storage"
    storage.mkdir()
    entries = {"data": {"entries": [{"entry_id": "E1", "domain": DOMAIN}]}}
    device = {"id": "D1", "identifiers": [[DOMAIN, "090005AC99E1"]], **stored}
    (storage / "core.config_entries").write_text(json.dumps(entries))
    (storage / "core.device_registry").write_text(
        json.dumps({"data": {"devices": [device]}})
    )

    snapshot = registry_snapshot.take_snapshot(tmp_path)

    stored_device = snapshot["devices"]["mobile_alerts:090005AC99E1"]
    assert stored_device["config_entries"] == ["E1"]
    assert stored_device["config_entries_subentries"] == {"E1": [None]}
