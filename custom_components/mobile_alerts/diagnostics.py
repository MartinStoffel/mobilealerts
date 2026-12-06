"""The hub's diagnostics download (Settings > Devices & services > ⋮).

Left out: gateway IDs (their network address, MAC), IP addresses and host
names, and device IDs, which anyone could use to read the sensors from the
cloud: a device ID keeps its first two digits, the sensor type, and gets a
number (09-1, 09-2, ...). Names given by the user are left out, too. The
phone ID is never stored, so it can't be in here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_MODEL_ID
from .coordinator import MobileAlertsConfigEntry, RuntimeData
from .entries import device_subentries, gateway_subentries
from .gateway_sensor import HEARD_WINDOW
from .gateways import GatewaySettings
from .restore import async_get_restorer


class _Ids:
    """Device IDs replaced by their type and a number; gateways numbered."""

    def __init__(self) -> None:
        self._devices: dict[str, str] = {}
        self._gateways: dict[str, str] = {}

    def device(self, device_id: str) -> str:
        if device_id not in self._devices:
            self._devices[device_id] = f"{device_id[:2]}-{len(self._devices) + 1}"
        return self._devices[device_id]

    def gateway(self, gateway_id: str) -> str:
        if gateway_id not in self._gateways:
            self._gateways[gateway_id] = f"gateway-{len(self._gateways) + 1}"
        return self._gateways[gateway_id]


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MobileAlertsConfigEntry
) -> dict[str, Any]:
    """What helps to find a problem, without IDs and addresses."""
    ids = _Ids()
    runtime: RuntimeData | None = (
        entry.runtime_data if entry.state is ConfigEntryState.LOADED else None
    )
    gateways = []
    for subentry in gateway_subentries(entry):
        settings = GatewaySettings.from_data(subentry.data)
        gateway: dict[str, Any] = {
            "gateway": ids.gateway(settings.gateway_id),
            "host": REDACTED,
            "server": settings.server,
            "proxy_host": REDACTED,
            "proxy_port": settings.proxy_port,
            "forward": settings.forward,
            "original": {
                "enabled": settings.original.enabled,
                "host": REDACTED,
                "port": settings.original.port,
            },
        }
        if runtime is not None:
            status = runtime.status_of(settings.gateway_id)
            gateway |= {
                "running": subentry.subentry_id in runtime.gateway_stops,
                "last_upload": _time(status.last_upload),
                "data_server": status.data_server,
                "damaged_messages": status.damaged_messages,
                "sends_damaged_data": status.sends_damaged,
                "sensors_heard_last_hour": runtime.heard.count(
                    settings.gateway_id, dt_util.utcnow() - HEARD_WINDOW
                ),
            }
        gateways.append(gateway)
    restorer = await async_get_restorer(hass)
    data: dict[str, Any] = {
        "entry": {
            "version": entry.version,
            "state": entry.state.value,
            "options": dict(entry.options),
        },
        "devices": [
            {
                "device": ids.device(subentry.data[CONF_DEVICE_ID]),
                "model_id": subentry.data.get(CONF_MODEL_ID),
            }
            for subentry in device_subentries(entry)
        ],
        "gateways": gateways,
        "gateway_restore": restorer.summary(),
    }
    if runtime is not None:
        coordinator = runtime.coordinator
        data["coordinator"] = {
            "polling": coordinator.polling,
            "last_update_success": coordinator.last_update_success,
            "update_interval": str(coordinator.update_interval),
        }
        data["readings"] = [
            {
                "device": ids.device(device_id),
                "source": reading.source,
                "last_seen": _time(reading.last_seen),
                "low_battery": reading.low_battery,
                "measurement": dict(reading.measurement),
            }
            for device_id, reading in (coordinator.data or {}).items()
        ]
        data["sensors_heard"] = len(runtime.heard.newest_first())
    return data
