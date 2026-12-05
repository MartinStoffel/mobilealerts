"""Tests for the source-independent data model (models.py)."""

import logging
from datetime import UTC, datetime

import pytest
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME, CONF_TYPE

from custom_components.mobile_alerts.const import CONF_MODEL_ID, CONF_PHONE_ID
from custom_components.mobile_alerts.models import SOURCE_CLOUD, DeviceConfig, Reading

DEVICE_ID = "090005AC99E2"
TS = 1765662668  # 2025-12-13 21:51:08 UTC


# ---------------------------------------------------------------------------
# DeviceConfig from config entry data (all 2.x entry formats)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "model_id", "legacy_types"),
    [
        # 2.x: model id from the config flow
        ({CONF_MODEL_ID: "MA10200"}, "MA10200", ()),
        # 1.x: the model id in CONF_TYPE
        ({CONF_TYPE: "MA10350"}, "MA10350", ()),
        # 1.x: a measurement key in CONF_TYPE
        ({CONF_TYPE: "t1"}, None, ("t1",)),
        ({CONF_TYPE: "water"}, None, ("water",)),
        # Empty values count as missing
        ({CONF_MODEL_ID: "", CONF_TYPE: ""}, None, ()),
        ({CONF_MODEL_ID: "", CONF_TYPE: "MA10200"}, "MA10200", ()),
        # Both: the model wins; the key is only used if the model is unknown
        ({CONF_MODEL_ID: "MA10200", CONF_TYPE: "h"}, "MA10200", ("h",)),
    ],
)
def test_device_config_from_entry_data(data, model_id, legacy_types):
    """Every entry format of 1.x and 2.x maps to model or legacy types."""
    cfg = DeviceConfig.from_entry_data(
        {CONF_DEVICE_ID: DEVICE_ID, CONF_NAME: "Garden", CONF_PHONE_ID: "x", **data}
    )

    assert cfg == DeviceConfig(DEVICE_ID, "Garden", model_id, legacy_types)


@pytest.mark.parametrize("name", [None, ""])
def test_device_config_default_name(name):
    """Without a name the device is named after its id."""
    data = {CONF_DEVICE_ID: DEVICE_ID, CONF_MODEL_ID: "MA10200"}
    if name is not None:
        data[CONF_NAME] = name

    assert DeviceConfig.from_entry_data(data).name == f"Device {DEVICE_ID}"


# ---------------------------------------------------------------------------
# Reading from a cloud API response
# ---------------------------------------------------------------------------


def test_reading_from_cloud():
    """A response entry becomes a Reading; attributes keep the raw entry."""
    device = {
        "deviceid": DEVICE_ID,
        "lastseen": TS + 1,
        "lowbattery": False,
        "measurement": {"idx": 1, "ts": TS, "c": TS + 1, "t1": 23.3, "h": 43.0},
    }

    reading = Reading.from_cloud(device)

    assert reading.device_id == DEVICE_ID
    assert reading.measurement == device["measurement"]
    assert reading.last_seen == datetime.fromtimestamp(TS + 1, tz=UTC)
    assert reading.low_battery is False
    assert reading.source == SOURCE_CLOUD
    assert reading.attributes == device


@pytest.mark.parametrize("device", [{}, {"deviceid": ""}, {"measurement": {}}])
def test_reading_from_cloud_without_device_id(device):
    """An entry without device id is ignored."""
    assert Reading.from_cloud(device) is None


@pytest.mark.parametrize("measurement", [None, "garbage", [1, 2]])
def test_reading_from_cloud_bad_measurement(measurement):
    """A missing or malformed measurement gives an empty one."""
    reading = Reading.from_cloud({"deviceid": DEVICE_ID, "measurement": measurement})

    assert reading.measurement == {}
    assert reading.last_seen is None
    assert reading.low_battery is False


@pytest.mark.parametrize(
    ("device", "expected"),
    [
        ({}, False),
        ({"lowbattery": True}, True),
        ({"lowbattery": False, "measurement": {"lb": True}}, False),
        ({"lowbat": True}, True),
        ({"lowbattery": None, "lowbat": "true"}, True),
        ({"lowbattery": "0"}, False),
        ({"lowbattery": " Yes "}, True),
        ({"measurement": {"lb": True}}, True),
        ({"measurement": {"lb": 1}}, True),
        ({"measurement": {"lb": False}}, False),
    ],
)
def test_reading_low_battery(device, expected):
    """Device-level fields first (real API: lowbattery, docs: lowbat), then lb."""
    reading = Reading.from_cloud({"deviceid": DEVICE_ID, **device})

    assert reading.low_battery is expected


@pytest.mark.parametrize(
    ("measurement", "expected"),
    [
        ({"c": TS, "ts": TS - 60}, datetime.fromtimestamp(TS, tz=UTC)),
        # MA10870 sends no "c"
        ({"ts": TS}, datetime.fromtimestamp(TS, tz=UTC)),
        ({"c": float(TS)}, datetime.fromtimestamp(TS, tz=UTC)),
        ({"c": str(TS)}, datetime.fromtimestamp(TS, tz=UTC)),
        ({"c": "2025-12-13T21:51:08"}, datetime(2025, 12, 13, 21, 51, 8, tzinfo=UTC)),
        (
            {"c": "2025-12-13T22:51:08+01:00"},
            datetime(2025, 12, 13, 21, 51, 8, tzinfo=UTC),
        ),
        ({}, None),
        ({"c": None}, None),
        ({"c": [TS]}, None),
    ],
)
def test_reading_last_seen(measurement, expected):
    """Last seen: "c" (received), else "ts" (measured); several formats."""
    reading = Reading.from_cloud({"deviceid": DEVICE_ID, "measurement": measurement})

    assert reading.last_seen == expected


@pytest.mark.parametrize("value", ["yesterday", 1e20])
def test_reading_last_seen_unparsable(value, caplog):
    """An unparsable timestamp gives no last seen and a warning."""
    with caplog.at_level(logging.WARNING):
        reading = Reading.from_cloud(
            {"deviceid": DEVICE_ID, "measurement": {"c": value}}
        )

    assert reading.last_seen is None
    assert "Could not parse last seen timestamp" in caplog.text
