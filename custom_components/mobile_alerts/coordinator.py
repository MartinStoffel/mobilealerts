"""Data update coordinator for Mobile Alerts."""

import logging
from datetime import timedelta
from typing import Any, Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import MobileAlertsApi
from .const import (
    DOMAIN,
    SCAN_INTERVAL_MINUTES,
    SCAN_INTERVAL_OVERRIDE_ENV,
    scan_interval_seconds,
)

_LOGGER: Final = logging.getLogger(__name__)

# Default time between updating data from Mobile Alerts API
SCAN_INTERVAL = timedelta(minutes=SCAN_INTERVAL_MINUTES)


class MobileAlertsCoordinator(DataUpdateCoordinator):
    """Mobile Alerts data update coordinator.

    Fetches data from the Mobile Alerts API and distributes it to all entities
    for a specific phone_id. Multiple devices can be registered with a single
    coordinator, resulting in a single batched API call.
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
            config_entry: Always None while one coordinator serves several
                device entries. Passing it explicitly matters: without it,
                HA binds the coordinator to whichever entry is being set up
                and shuts it down when that entry unloads, freezing all
                other devices.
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
        self._is_initial_update = True

    async def _async_update_data(self) -> dict[str, Any] | None:
        """Fetch data from API endpoint.

        This method is called at regular intervals (SCAN_INTERVAL) to fetch
        updated data from the Mobile Alerts API. The API batches all registered
        device IDs in a single request.

        On the first update (after setup), devices are fetched individually
        to populate data quickly. On subsequent updates, all devices are
        fetched together in a single batch request.

        Returns:
            dict or None: API response with measurement data for all registered devices

        Raises:
            UpdateFailed: If communication with the API fails
        """
        try:
            _LOGGER.debug(
                "MobileAlertsCoordinator::_async_update_data (is_initial=%s)",
                self._is_initial_update,
            )
            result = await self._api.fetch_data(is_initial=self._is_initial_update)

            # After first update, switch to batch mode
            if self._is_initial_update:
                self._is_initial_update = False
            return result
        except Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

    @property
    def api(self) -> MobileAlertsApi:
        """Return the API client that polls this coordinator's devices."""
        return self._api

    def get_reading(self, sensor_id: str) -> dict[str, Any] | None:
        """Extract sensor reading from coordinator data.

        Args:
            sensor_id: The device ID to retrieve data for

        Returns:
            dict or None: Measurement data for the sensor, or None if not available
        """
        return self._api.get_reading(sensor_id)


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
    api = MobileAlertsApi(phone_id, async_get_clientsession(hass))
    coordinator = MobileAlertsCoordinator(hass, api, config_entry=None)
    coordinators[phone_id] = coordinator
    await coordinator.async_register_shutdown()
    return coordinator
