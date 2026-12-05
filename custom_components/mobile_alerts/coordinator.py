"""Data update coordinator for Mobile Alerts."""

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import ApiError, MobileAlertsApi, RateLimitError
from .const import (
    DOMAIN,
    SCAN_INTERVAL_MINUTES,
    SCAN_INTERVAL_OVERRIDE_ENV,
    scan_interval_seconds,
)
from .models import DeviceConfig, Reading

_LOGGER: Final = logging.getLogger(__name__)

# Default time between updating data from Mobile Alerts API
SCAN_INTERVAL = timedelta(minutes=SCAN_INTERVAL_MINUTES)


class MobileAlertsCoordinator(DataUpdateCoordinator[dict[str, Reading]]):
    """Mobile Alerts data update coordinator.

    Polls all its devices in one API request and keeps their readings
    (``data``: readings by device id). The hub has one for its devices;
    YAML devices share one per phone id.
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
            config_entry: The hub entry, or None for the coordinators of
                YAML devices. Passing None explicitly matters: without it,
                HA binds the coordinator to whichever entry is being set up
                and shuts it down when that entry unloads.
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
        # Devices read after the last poll began (added since): their
        # readings are current even if that poll failed
        self._read_after_poll: set[str] = set()
        # When the last poll request was sent (rate limit)
        self.last_request: datetime | None = None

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
        self._read_after_poll.discard(device_id)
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

    def is_current(self, device_id: str) -> bool:
        """Whether a device's reading is current, so its entities available.

        Yes if the last poll worked, or if the device was read after it (a
        device added since then).
        """
        return self.last_update_success or device_id in self._read_after_poll

    def add_readings(self, readings: Mapping[str, Reading]) -> None:
        """Keep readings of devices just added; other entities aren't updated.

        Only for polled devices: one removed meanwhile gets no reading back.
        """
        readings = {
            device_id: reading
            for device_id, reading in readings.items()
            if device_id in self._device_ids
        }
        if readings:
            self.data = {**(self.data or {}), **readings}
            self._read_after_poll.update(readings)

    async def async_fetch_devices(self, device_ids: Iterable[str]) -> None:
        """Fetch some devices now, in one request, and keep their readings.

        Used for devices added to the hub, so their entities have data right
        away without reading all other devices again.

        Raises:
            ApiError: If the request fails or the API reports an error
        """
        device_ids = list(device_ids)
        readings = await self._api.async_fetch(device_ids)
        for device_id in device_ids:
            if device_id not in readings:
                _LOGGER.warning("No data returned for device %s", device_id)
        self.add_readings(readings)

    async def _async_update_data(self) -> dict[str, Reading]:
        """Fetch all devices in one request.

        Raises:
            UpdateFailed: If communication with the API fails
        """
        requested = list(self._device_ids)
        if requested:
            self.last_request = dt_util.utcnow()
        try:
            readings = await self._api.async_fetch(requested)
        except RateLimitError as err:
            raise UpdateFailed(
                "Mobile Alerts API rate limit reached (HTTP 429); "
                "it blocks requests for 7 minutes"
            ) from err
        except ApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
        finally:
            # This poll decides about them now, whether it worked or not
            self._read_after_poll.difference_update(requested)
        # Devices added while the request ran keep the reading they were
        # added with; devices removed meanwhile are dropped
        added = {
            device_id: reading
            for device_id, reading in (self.data or {}).items()
            if device_id in self._device_ids and device_id not in requested
        }
        return {
            device_id: reading
            for device_id, reading in {**readings, **added}.items()
            if device_id in self._device_ids
        }


@dataclass
class RuntimeData:
    """What a loaded hub entry holds (``entry.runtime_data``).

    devices: the devices set up, by subentry id; the update listener
    compares them with the subentries to find what changed.
    add_device_entities: set by the sensor platform; adds the entities of a
    device added to the hub.
    """

    coordinator: MobileAlertsCoordinator
    devices: dict[str, DeviceConfig] = field(default_factory=dict)
    add_device_entities: Callable[[ConfigSubentry], None] | None = None


type MobileAlertsConfigEntry = ConfigEntry[RuntimeData]


async def async_get_coordinator(
    hass: HomeAssistant, phone_id: str
) -> MobileAlertsCoordinator:
    """Return the coordinator of YAML devices with a phone id, creating it.

    The lookup and the store happen without an await in between, so YAML
    platforms that are set up in parallel always share one coordinator.
    """
    coordinators = hass.data.setdefault(DOMAIN, {}).setdefault("coordinators", {})
    if (coordinator := coordinators.get(phone_id)) is not None:
        return coordinator
    api = MobileAlertsApi(async_get_clientsession(hass))
    coordinator = MobileAlertsCoordinator(hass, api, config_entry=None)
    coordinators[phone_id] = coordinator
    await coordinator.async_register_shutdown()
    return coordinator


# Readings the add dialog fetched to recognize the models, by device id:
# the hub uses them for the devices it adds, instead of a request of its own
# (rate limit: 3 requests per sensor and minute).
PENDING_READINGS: Final = "pending_readings"


@callback
def async_keep_pending_readings(
    hass: HomeAssistant, readings: Iterable[tuple[Reading, datetime]]
) -> None:
    """Hand readings of devices about to be added, with when they were read.

    Readings handed earlier and never taken (e.g. adding the device was
    refused at the last moment) are dropped once they are too old.
    """
    pending: dict[str, tuple[datetime, Reading]] = hass.data.setdefault(
        DOMAIN, {}
    ).setdefault(PENDING_READINGS, {})
    oldest = _oldest_usable_reading()
    for device_id in [key for key, (read_at, _) in pending.items() if read_at < oldest]:
        del pending[device_id]
    for reading, read_at in readings:
        if read_at >= oldest:
            pending[reading.device_id] = (read_at, reading)


@callback
def async_take_pending_readings(
    hass: HomeAssistant, device_ids: Iterable[str]
) -> dict[str, Reading]:
    """Take the handed readings of these devices, if fresh enough.

    A reading read at most one poll interval ago is as good as a poll:
    entities show readings that old between polls anyway. Older ones (e.g.
    the add dialog stayed open, or the hub was not loaded when the device
    was added) are dropped.
    """
    pending: dict[str, tuple[datetime, Reading]] = hass.data.get(DOMAIN, {}).get(
        PENDING_READINGS, {}
    )
    oldest = _oldest_usable_reading()
    taken: dict[str, Reading] = {}
    for device_id in device_ids:
        handed = pending.pop(device_id, None)
        if handed is not None and handed[0] >= oldest:
            taken[device_id] = handed[1]
    return taken


def _oldest_usable_reading() -> datetime:
    """Handed readings read before this are too old to use."""
    return dt_util.utcnow() - timedelta(seconds=scan_interval_seconds())
