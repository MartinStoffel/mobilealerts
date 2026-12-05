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

from custom_components.mobile_alerts.const import DOMAIN
from tests.registry_helpers import get_device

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


@pytest.fixture
async def loaded(hass: HomeAssistant, mock_api):
    """Two devices set up like a 2.3.2 installation, plus a foreign entity."""
    entries = []
    for device_id, title, model in (
        ("090005AC99E1", "Attic", "MA10100"),
        ("1200099803A1", "Front Door", "MA10800"),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=1,
            unique_id=device_id,
            title=title,
            data={"device_id": device_id, "name": title, "model_id": model},
        )
        entry.add_to_hass(hass)
        entries.append(entry)
    er.async_get(hass).async_get_or_create("sensor", "other", "foreign")
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    yield entries
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)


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

    assert set(snapshot["config_entries"]) == {entry.entry_id for entry in loaded}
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
    device = snapshot["devices"]["mobile_alerts:090005AC99E1"]
    assert device["config_entries"] == [loaded[0].entry_id]
    assert device["config_entries_subentries"] == {loaded[0].entry_id: [None]}
    temperature = snapshot["entities"]["sensor/090005AC99E1t1"]
    assert temperature["entity_id"] == "sensor.attic_temperature_t1"
    assert temperature["unit_of_measurement"] == "°C"
    assert temperature["state_class"] == "measurement"
    assert snapshot["config_entries"][loaded[0].entry_id]["data"]["model_id"] == (
        "MA10100"
    )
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

    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)
    ent_reg.async_update_entity(
        "sensor.attic_temperature_t1", new_entity_id="sensor.attic_temp"
    )
    ent_reg.async_remove("sensor.front_door_battery")
    area = ar.async_get(hass).async_create("Attic")
    device = get_device(hass, "090005AC99E1", loaded[0].entry_id)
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
