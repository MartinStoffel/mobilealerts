"""Data model of the integration, independent of where readings come from.

Entities only see :class:`Reading` objects, so a future local source (the
gateway) can feed the same entities as the cloud API.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from homeassistant.const import CONF_DEVICE_ID, CONF_NAME

from .const import CONF_MODEL_ID, CONF_TYPE
from .device import DEVICE_MODELS

_LOGGER: Final = logging.getLogger(__name__)

SOURCE_CLOUD: Final = "cloud"
SOURCE_GATEWAY: Final = "gateway"

# Where the cloud API reports low battery, in order of preference: next to
# the measurement ("lowbattery" in real responses, "lowbat" in the API
# documentation), and inside it ("lb").
_DEVICE_LOW_BATTERY_KEYS: Final = ("lowbattery", "lowbat")
_MEASUREMENT_LOW_BATTERY_KEY: Final = "lb"


@dataclass(frozen=True, slots=True)
class DeviceConfig:
    """One configured sensor.

    model_id selects the entities (see DEVICE_MODELS). If the model is
    unknown (YAML, entries from before 2.0), legacy_types lists the entity
    types explicitly: measurement keys like "t1", or overrides like "water".
    """

    device_id: str
    name: str
    model_id: str | None = None
    legacy_types: tuple[str, ...] = ()

    @classmethod
    def from_entry_data(cls, data: Mapping[str, Any]) -> DeviceConfig:
        """Build from the data of a device config entry (all 2.x versions)."""
        device_id = data[CONF_DEVICE_ID]
        model_id = data.get(CONF_MODEL_ID) or None
        legacy_type = data.get(CONF_TYPE) or None
        # Before CONF_MODEL_ID existed, CONF_TYPE held the model id or a
        # measurement key
        if model_id is None and legacy_type in DEVICE_MODELS:
            model_id, legacy_type = legacy_type, None
        return cls(
            device_id=device_id,
            name=data.get(CONF_NAME) or f"Device {device_id}",
            model_id=model_id,
            legacy_types=(legacy_type,) if legacy_type else (),
        )

    @classmethod
    def from_subentry(cls, data: Mapping[str, Any], title: str) -> DeviceConfig:
        """Build from a device subentry of the hub (3.0): the title is the name."""
        return cls.from_entry_data({**data, CONF_NAME: title})


@dataclass(frozen=True, slots=True)
class Reading:
    """The latest values of one sensor.

    measurement uses the cloud API's keys (t1, h, w, ...) whatever the
    source. attributes is what entities show as state attributes; for the
    cloud it is the device's entry in the API response, unchanged.
    """

    device_id: str
    measurement: Mapping[str, Any]
    last_seen: datetime | None = None
    low_battery: bool = False
    source: str = SOURCE_CLOUD
    attributes: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_cloud(cls, device: Mapping[str, Any]) -> Reading | None:
        """Build from one entry of a lastmeasurement response."""
        device_id = device.get("deviceid")
        if not device_id:
            return None
        measurement = device.get("measurement")
        if not isinstance(measurement, Mapping):
            measurement = {}
        return cls(
            device_id=device_id,
            measurement=measurement,
            last_seen=_cloud_last_seen(measurement),
            low_battery=_cloud_low_battery(device, measurement),
            source=SOURCE_CLOUD,
            attributes=device,
        )


def _cloud_low_battery(device: Mapping[str, Any], measurement: Mapping) -> bool:
    """Return whether the sensor reported low battery (missing: no)."""
    values = [device.get(key) for key in _DEVICE_LOW_BATTERY_KEYS]
    values.append(measurement.get(_MEASUREMENT_LOW_BATTERY_KEY))
    value = next((value for value in values if value is not None), False)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


def _cloud_last_seen(measurement: Mapping[str, Any]) -> datetime | None:
    """When the sensor's data reached the cloud.

    Prefers "c" (time received by the gateway) over "ts" (measurement time):
    some devices (e.g. MA10870) don't send "c".
    """
    value = measurement["c"] if "c" in measurement else measurement.get("ts")
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=UTC)
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return datetime.fromtimestamp(float(value), tz=UTC)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    # OverflowError: out-of-range timestamps; never fail the whole poll
    except (ValueError, TypeError, OSError, OverflowError) as err:
        _LOGGER.warning("Could not parse last seen timestamp %s: %s", value, err)
    return None
