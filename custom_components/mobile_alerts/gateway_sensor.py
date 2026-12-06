"""The hub's gateways as devices, with diagnostic sensors (3.1).

Each gateway subentry has a device (model MA10000) with four diagnostic
sensors, updated with each upload: when the last upload with new data came
(not one sent again), whether the data server took the last upload, how
many sensors the gateway heard in the last hour (also neighbours' sensors),
and how many of those aren't set up (offered by "Add device" > what the
gateways hear).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.util import dt as dt_util

from .const import DOMAIN, MANUFACTURER
from .coordinator import DATA_SERVER_STATES, GatewayStatus, HeardSensors
from .gateways import GatewaySettings

# "Sensors heard" counts the sensors heard in this time
HEARD_WINDOW: Final = timedelta(hours=1)
GATEWAY_MODEL: Final = "MA10000"


def gateway_identifier(gateway_id: str) -> str:
    """The gateway's device identifier: unlike a sensor's, not a bare ID."""
    return f"gateway_{gateway_id}"


def gateway_device_info(settings: GatewaySettings, name: str) -> DeviceInfo:
    """The gateway's device; its web page shows its status and firmware."""
    return DeviceInfo(
        identifiers={(DOMAIN, gateway_identifier(settings.gateway_id))},
        name=name,
        manufacturer=MANUFACTURER,
        model=GATEWAY_MODEL,
        serial_number=settings.serial,
        configuration_url=f"http://{settings.host}/",
    )


def gateway_entities(
    settings: GatewaySettings,
    name: str,
    status: GatewayStatus,
    heard: HeardSensors,
    configured: Callable[[], set[str]],
) -> list[SensorEntity]:
    """The diagnostic sensors of a gateway.

    configured: the device IDs set up (hub and YAML).
    """
    return [
        LastUploadSensor(settings, name, status),
        DataServerSensor(settings, name, status),
        SensorsHeardSensor(settings, name, status, heard),
        SensorsNotSetUpSensor(settings, name, status, heard, configured),
    ]


class GatewaySensor(SensorEntity):
    """A diagnostic sensor of a gateway, written after each of its uploads."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    key: str

    def __init__(
        self, settings: GatewaySettings, name: str, status: GatewayStatus
    ) -> None:
        self._status = status
        self._gateway_id = settings.gateway_id
        self._attr_unique_id = f"{gateway_identifier(settings.gateway_id)}_{self.key}"
        self._attr_translation_key = f"gateway_{self.key}"
        self._attr_device_info = gateway_device_info(settings, name)

    async def async_added_to_hass(self) -> None:
        """Written after each upload."""
        self.async_on_remove(self._status.async_add_listener(self.async_write_ha_state))


class LastUploadSensor(GatewaySensor):
    """When the gateway's last upload with new data came."""

    key = "last_upload"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        return self._status.last_upload


class DataServerSensor(GatewaySensor):
    """Whether the data server took the last upload (or forwarding is off)."""

    key = "data_server"
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(
        self, settings: GatewaySettings, name: str, status: GatewayStatus
    ) -> None:
        super().__init__(settings, name, status)
        self._attr_options = list(DATA_SERVER_STATES)

    @property
    def native_value(self) -> str | None:
        return self._status.data_server


class SensorsHeardSensor(GatewaySensor):
    """How many sensors the gateway heard in the last hour."""

    key = "sensors_heard"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        settings: GatewaySettings,
        name: str,
        status: GatewayStatus,
        heard: HeardSensors,
    ) -> None:
        super().__init__(settings, name, status)
        self._heard = heard

    @property
    def native_value(self) -> int:
        return self._heard.count(self._gateway_id, dt_util.utcnow() - HEARD_WINDOW)


class SensorsNotSetUpSensor(SensorsHeardSensor):
    """How many sensors the gateway heard in the last hour aren't set up."""

    key = "sensors_not_set_up"

    def __init__(
        self,
        settings: GatewaySettings,
        name: str,
        status: GatewayStatus,
        heard: HeardSensors,
        configured: Callable[[], set[str]],
    ) -> None:
        super().__init__(settings, name, status, heard)
        self._configured = configured

    @property
    def native_value(self) -> int:
        since = dt_util.utcnow() - HEARD_WINDOW
        return len(self._heard.heard_by(self._gateway_id, since) - self._configured())
