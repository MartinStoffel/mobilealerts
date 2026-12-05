"""Data update coordinator for Mobile Alerts."""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import ApiError, MobileAlertsApi, RateLimitError
from .const import (
    DOMAIN,
    SCAN_INTERVAL_MINUTES,
    SCAN_INTERVAL_OVERRIDE_ENV,
    scan_interval_seconds,
)
from .models import Reading

_LOGGER: Final = logging.getLogger(__name__)

# Default time between updating data from Mobile Alerts API
SCAN_INTERVAL = timedelta(minutes=SCAN_INTERVAL_MINUTES)


class MobileAlertsCoordinator(DataUpdateCoordinator[dict[str, Reading]]):
    """Mobile Alerts data update coordinator.

    Polls all its devices in one API request and keeps their readings
    (``data``: readings by device id). The hub has one for its devices;
    2.x device entries and YAML devices share one per phone id.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        api: MobileAlertsApi,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize the coordinator.

        Args:
            hass: Home Assistant instance
            api: Mobile Alerts API instance
            config_entry: The hub entry, or None for the coordinators shared
                by 2.x device entries and YAML. Passing None explicitly
                matters: without it, HA binds the coordinator to whichever
                entry is being set up and shuts it down when that entry
                unloads, freezing all other devices.
        """
        update_interval = timedelta(seconds=scan_interval_seconds())
        if update_interval != SCAN_INTERVAL:
            _LOGGER.warning(
                "Polling every %s seconds because %s is set (testing aid only)",
                int(update_interval.total_seconds()),
                SCAN_INTERVAL_OVERRIDE_ENV,
            )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="MobileAlertsCoordinator",
            update_interval=update_interval,
        )
        self._api = api
        self._device_ids: list[str] = []

    @property
    def device_ids(self) -> list[str]:
        """Return the devices that are polled."""
        return list(self._device_ids)

    def add_device(self, device_id: str) -> None:
        """Poll a device from the next update on (no request now)."""
        if device_id not in self._device_ids:
            self._device_ids.append(device_id)

    def remove_device(self, device_id: str) -> None:
        """Stop polling a device and forget its last reading."""
        if device_id in self._device_ids:
            self._device_ids.remove(device_id)
        if self.data and device_id in self.data:
            self.data = {
                key: value for key, value in self.data.items() if key != device_id
            }

    def get_reading(self, device_id: str) -> Reading | None:
        """Return the latest reading of a device, None if there is none."""
        reading = (self.data or {}).get(device_id)
        if reading is None:
            # Normal for devices that haven't sent data recently: the API
            # leaves them out of the response. Entities show unavailable.
            _LOGGER.debug("No reading for device %s", device_id)
        return reading

    async def async_fetch_device(self, device_id: str) -> None:
        """Fetch one device now and keep its reading.

        Used while a device is being set up, so its entities have data right
        away without re-fetching all other devices.

        Raises:
            ApiError: If the request fails or the API reports an error
        """
        readings = await self._api.async_fetch([device_id])
        if device_id not in readings:
            _LOGGER.warning("No data returned for device %s", device_id)
            return
        self.data = {**(self.data or {}), **readings}

    async def _async_update_data(self) -> dict[str, Reading]:
        """Fetch all devices in one request.

        Raises:
            UpdateFailed: If communication with the API fails
        """
        try:
            return await self._api.async_fetch(self._device_ids)
        except RateLimitError as err:
            raise UpdateFailed(
                "Mobile Alerts API rate limit reached (HTTP 429); "
                "it blocks requests for 7 minutes"
            ) from err
        except ApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err


@dataclass
class RuntimeData:
    """What a loaded hub entry holds (``entry.runtime_data``)."""

    coordinator: MobileAlertsCoordinator


type MobileAlertsConfigEntry = ConfigEntry[RuntimeData]


async def async_get_coordinator(
    hass: HomeAssistant, phone_id: str
) -> MobileAlertsCoordinator:
    """Return the shared coordinator for a phone id, creating it if needed.

    The lookup and the store happen without an await in between, so entries
    that are set up in parallel always share one coordinator.
    """
    coordinators = hass.data.setdefault(DOMAIN, {}).setdefault("coordinators", {})
    if (coordinator := coordinators.get(phone_id)) is not None:
        return coordinator
    api = MobileAlertsApi(async_get_clientsession(hass))
    coordinator = MobileAlertsCoordinator(hass, api, config_entry=None)
    coordinators[phone_id] = coordinator
    await coordinator.async_register_shutdown()
    return coordinator
