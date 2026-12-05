"""Tests for build_entities: one device's entities, from the UI or YAML.

Unique IDs are part of the upgrade contract (tests/test_upgrade_contract.py):
UI and YAML devices must get the same ones for the same values.
"""

import logging
from unittest.mock import MagicMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.mobile_alerts.const import DOMAIN
from custom_components.mobile_alerts.coordinator import MobileAlertsCoordinator
from custom_components.mobile_alerts.device import (
    DEVICE_MODELS,
    get_sensor_type_override,
)
from custom_components.mobile_alerts.models import DeviceConfig
from custom_components.mobile_alerts.sensor import build_entities
from tests.setup_helpers import setup_yaml

DEVICE_ID = "A1B2C3D4E5F6"
THERMO_HYGRO = "090005AC99E2"
WIND = "0B0005AC99E6"


@pytest.fixture
def coordinator() -> MagicMock:
    """Coordinator without readings."""
    coordinator = MagicMock(spec=MobileAlertsCoordinator)
    coordinator.get_reading.return_value = None
    return coordinator


def _unique_ids(coordinator, cfg: DeviceConfig) -> list[str]:
    device_info = DeviceInfo(identifiers={(DOMAIN, cfg.device_id)})
    return [e.unique_id for e in build_entities(coordinator, cfg, device_info)]


@pytest.mark.parametrize(
    ("model_id", "suffixes"),
    [
        ("MA10200", ["h", "t1"]),
        ("MA10350", ["h", "t1", "water"]),  # t2 is the water detector
        ("MA10870", ["t1", "ac_power"]),  # t2 is AC power
        ("MA10660", ["wd", "wd_degrees", "wg", "ws"]),  # wd gets a second entity
        ("MA10800", ["w"]),
        ("MA10230", ["h", "t1"]),  # the averages have no entities
    ],
)
def test_entities_of_a_model(coordinator, model_id, suffixes):
    """A UI device gets one entity per value of its model, plus two more."""
    cfg = DeviceConfig(DEVICE_ID, "Garden", model_id=model_id)

    assert _unique_ids(coordinator, cfg) == [
        *(DEVICE_ID + suffix for suffix in suffixes),
        f"{DEVICE_ID}_battery",
        f"{DEVICE_ID}_last_seen",
    ]


@pytest.mark.parametrize("model_id", sorted(DEVICE_MODELS))
def test_yaml_and_ui_get_the_same_unique_ids(coordinator, model_id):
    """A YAML device listing a model's values matches the UI device."""
    model_keys = DEVICE_MODELS[model_id]["measurement_keys"]
    yaml_types = tuple(
        get_sensor_type_override(model_id, key) or key for key in model_keys
    )

    ui = _unique_ids(coordinator, DeviceConfig(DEVICE_ID, "UI", model_id=model_id))
    yaml = _unique_ids(coordinator, DeviceConfig(DEVICE_ID, "YAML", None, yaml_types))

    assert sorted(yaml) == sorted(ui)


def test_legacy_types_without_model(coordinator):
    """Entries from before 2.0 and YAML list their values explicitly."""
    cfg = DeviceConfig(DEVICE_ID, "Old", legacy_types=("t2", "water", "nonsense"))

    assert _unique_ids(coordinator, cfg) == [
        f"{DEVICE_ID}t2",
        f"{DEVICE_ID}water",
        f"{DEVICE_ID}_battery",
        f"{DEVICE_ID}_last_seen",
    ]


def test_legacy_types_ignored_for_known_model(coordinator):
    """A known model decides; the legacy type is only a fallback."""
    cfg = DeviceConfig(DEVICE_ID, "Both", model_id="MA10800", legacy_types=("t1",))

    assert DEVICE_ID + "t1" not in _unique_ids(coordinator, cfg)


def test_unknown_model_falls_back_to_legacy_types(coordinator):
    """A model id this version doesn't know: the legacy type is used."""
    cfg = DeviceConfig(DEVICE_ID, "?", model_id="MA99999", legacy_types=("t1",))

    assert _unique_ids(coordinator, cfg)[0] == DEVICE_ID + "t1"


def test_wd_degrees_listed_explicitly_is_not_doubled(coordinator):
    """YAML may list wd_degrees itself; it's created once."""
    cfg = DeviceConfig(DEVICE_ID, "Wind", legacy_types=("wd", "wd_degrees"))

    unique_ids = _unique_ids(coordinator, cfg)

    assert unique_ids.count(f"{DEVICE_ID}wd_degrees") == 1


async def test_yaml_items_are_grouped_per_device(
    hass: HomeAssistant, enable_custom_integrations, mock_api, caplog
):
    """Several YAML items of a device make one device; repeats are ignored."""
    with caplog.at_level(logging.WARNING):
        await setup_yaml(
            hass,
            [
                {"device_id": THERMO_HYGRO, "name": "Garden", "type": "t1"},
                {"device_id": WIND, "name": "Wind", "type": "wd"},
                {"device_id": THERMO_HYGRO, "name": "Garden H", "type": "h"},
                {"device_id": THERMO_HYGRO, "name": "Again", "type": "t1"},
            ],
        )

    registry = er.async_get(hass)
    unique_ids = sorted(
        entry.unique_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN
    )
    assert unique_ids == sorted(
        [
            f"{THERMO_HYGRO}t1",
            f"{THERMO_HYGRO}h",
            f"{THERMO_HYGRO}_battery",
            f"{THERMO_HYGRO}_last_seen",
            f"{WIND}wd",
            f"{WIND}wd_degrees",
            f"{WIND}_battery",
            f"{WIND}_last_seen",
        ]
    )
    # Before, the repeated item made a second entity with the same unique ID
    assert "does not generate unique IDs" not in caplog.text
    # One batched request for both devices
    assert [r["deviceids"] for r in mock_api.state.requests] == [[THERMO_HYGRO, WIND]]
