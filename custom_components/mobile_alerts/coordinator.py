"""Data update coordinator for Mobile Alerts."""

import dataclasses
import logging
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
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
from .local.decoder import GatewayPacket, transmit_period
from .local.proxy import ANSWERED_BY_DATA_SERVER, ANSWERED_BY_HOME_ASSISTANT
from .models import SOURCE_GATEWAY, DeviceConfig, Reading

if TYPE_CHECKING:
    from .gateways import GatewaySettings

_LOGGER: Final = logging.getLogger(__name__)

# Default time between updating data from Mobile Alerts API
SCAN_INTERVAL = timedelta(minutes=SCAN_INTERVAL_MINUTES)

# A device a gateway heard this recently counts as current even when a poll
# fails (most sensors send every 3.5 to 7 minutes)
GATEWAY_FRESH = timedelta(minutes=20)

# Cloud not polled: a reading counts as current for this many transmit periods
# of its sensor type (radio messages get lost)
STALE_PERIODS: Final = 6

# Keys of the cloud's bookkeeping: not carried over into a gateway reading
_CLOUD_ONLY_KEYS: Final = frozenset({"idx", "c", "lb"})


class MobileAlertsCoordinator(DataUpdateCoordinator[dict[str, Reading]]):
    """Mobile Alerts data update coordinator.

    Polls all its devices in one API request and keeps their readings
    (``data``: readings by device id). The hub has one for its devices;
    YAML devices share one per phone id.

    The hub's gateways add readings between polls (add_gateway_readings):
    a device's newest reading wins, whichever source it came from. With
    polling off (async_set_polling), only the gateways update the readings.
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
        # When a gateway reading of a device was last taken
        self._heard: dict[str, datetime] = {}
        self._polling = True

    @property
    def polling(self) -> bool:
        """Whether the cloud is read at every update (else only gateways)."""
        return self._polling

    async def async_set_polling(self, polling: bool) -> None:
        """Read the cloud at every update, or leave that to the gateways.

        Turned on, the cloud is read right away. Off, updates keep the
        readings and only refresh the entities' availability: a device is
        current while its reading is recent for its sensor type.
        """
        if polling == self._polling:
            return
        self._polling = polling
        if polling:
            await self.async_request_refresh()
        else:
            self.async_update_listeners()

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
        self._heard.pop(device_id, None)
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

        Yes if the last poll worked, if the device was read after it (a
        device added since then), or if a gateway heard it lately. With
        polling off: if its reading is recent (_is_recent).
        """
        if not self._polling:
            return self._is_recent(device_id)
        return (
            self.last_update_success
            or device_id in self._read_after_poll
            or self._heard_lately(device_id)
        )

    def _is_recent(self, device_id: str) -> bool:
        """Whether a reading is at most STALE_PERIODS transmit periods old.

        Sensors that send only on events (or unknown ones) and readings
        without a time are always recent.
        """
        reading = (self.data or {}).get(device_id)
        if reading is None:
            return False
        period = transmit_period(device_id)
        if period is None or reading.last_seen is None:
            return True
        return dt_util.utcnow() - reading.last_seen < period * STALE_PERIODS

    def _heard_lately(self, device_id: str) -> bool:
        heard = self._heard.get(device_id)
        return heard is not None and dt_util.utcnow() - heard < GATEWAY_FRESH

    @callback
    def add_gateway_readings(self, readings: Iterable[Reading]) -> None:
        """Take readings a gateway uploaded and update the entities.

        Only for polled devices (the gateway hears neighbours' sensors too),
        and only readings newer than what the device has: a gateway sends
        unconfirmed data again, and the cloud may have been faster. Values
        the gateway doesn't provide (e.g. MA10880 key press counts) are kept
        from the previous reading. The poll schedule doesn't change.
        """
        data = dict(self.data or {})
        now = dt_util.utcnow()
        changed = False
        for reading in readings:
            if reading.device_id not in self._device_ids:
                continue
            current = data.get(reading.device_id)
            if current is not None:
                if not _is_newer(reading, current):
                    continue
                reading = _with_kept_values(reading, current)
            data[reading.device_id] = reading
            self._heard[reading.device_id] = now
            changed = True
        if changed:
            self.data = data
            self.async_update_listeners()

    def add_readings(self, readings: Mapping[str, Reading]) -> None:
        """Keep readings of devices just added; other entities aren't updated.

        Only for polled devices: one removed meanwhile gets no reading back.
        A gateway's message (Choose from gateway) counts as heard when it was
        received: a cloud poll without the device doesn't drop it.
        """
        readings = {
            device_id: reading
            for device_id, reading in readings.items()
            if device_id in self._device_ids
        }
        if readings:
            self.data = {**(self.data or {}), **readings}
            self._read_after_poll.update(readings)
            for device_id, reading in readings.items():
                if reading.source == SOURCE_GATEWAY and reading.last_seen:
                    self._heard[device_id] = reading.last_seen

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

        With polling off, nothing is fetched: the readings stay, and the
        entities check their availability.

        Raises:
            UpdateFailed: If communication with the API fails
        """
        if not self._polling:
            return self.data or {}
        requested = list(self._device_ids)
        if requested:
            self.last_request = dt_util.utcnow()
        try:
            readings = await self._api.async_fetch(requested)
        except RateLimitError as err:
            raise UpdateFailed(
                "MOBILE-ALERTS API rate limit reached (HTTP 429); "
                "it blocks requests for 7 minutes"
            ) from err
        except ApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err
        finally:
            # This poll decides about them now, whether it worked or not
            self._read_after_poll.difference_update(requested)
        # Devices added while the request ran keep the reading they were
        # added with; devices removed meanwhile are dropped
        current = self.data or {}
        added = {
            device_id: reading
            for device_id, reading in current.items()
            if device_id in self._device_ids and device_id not in requested
        }
        # The newest reading wins: a gateway's reading newer than the cloud's
        # stays (with forwarding off the cloud keeps older values), and so
        # does one the cloud doesn't have, while it's recent
        heard = {
            device_id: reading
            for device_id, reading in current.items()
            if reading.source == SOURCE_GATEWAY
            and (
                _is_newer(reading, readings[device_id])
                if device_id in readings
                else self._is_recent(device_id)
            )
        }
        return {
            device_id: reading
            for device_id, reading in {**readings, **added, **heard}.items()
            if device_id in self._device_ids
        }


def _is_newer(reading: Reading, than: Reading) -> bool:
    """Whether a reading is newer than another (no time: never newer)."""
    if reading.last_seen is None:
        return False
    return than.last_seen is None or reading.last_seen > than.last_seen


def _with_kept_values(reading: Reading, previous: Reading) -> Reading:
    """A gateway reading, with the values only the previous reading has."""
    kept = {
        key: value
        for key, value in previous.measurement.items()
        if key not in reading.measurement and key not in _CLOUD_ONLY_KEYS
    }
    if not kept:
        return reading
    measurement = {**reading.measurement, **kept}
    return dataclasses.replace(
        reading,
        measurement=measurement,
        attributes={**reading.attributes, "measurement": measurement},
    )


# Sensors a hub keeps for "Choose from gateway". Anyone on the network can
# upload in a configured gateway's name, so the list is bounded.
MAX_HEARD: Final = 200


@dataclass(frozen=True, slots=True)
class HeardSensor:
    """The newest message of a sensor that a gateway of the hub heard."""

    gateway_id: str
    packet: GatewayPacket
    heard_at: datetime  # Home Assistant's clock, when last heard


class HeardSensors:
    """The sensors the hub's gateways hear, also those not in the hub."""

    def __init__(self) -> None:
        # By (gateway, sensor); the one heard longest ago first
        self._heard: dict[tuple[str, str], HeardSensor] = {}

    @callback
    def add(self, gateway_id: str, packets: Iterable[GatewayPacket]) -> None:
        """A gateway uploaded these messages."""
        now = dt_util.utcnow()
        for packet in packets:
            key = (gateway_id, packet.device_id)
            known = self._heard.pop(key, None)
            if known is not None and known.packet.received_at > packet.received_at:
                packet = known.packet  # an old message sent again
            self._heard[key] = HeardSensor(gateway_id, packet, now)
        while len(self._heard) > MAX_HEARD:
            del self._heard[next(iter(self._heard))]

    def count(self, gateway_id: str, since: datetime) -> int:
        """How many sensors this gateway heard since then."""
        return len(self.heard_by(gateway_id, since))

    def heard_by(self, gateway_id: str, since: datetime) -> set[str]:
        """The sensors this gateway heard since then."""
        return {
            device_id
            for (heard_by, device_id), sensor in self._heard.items()
            if heard_by == gateway_id and sensor.heard_at >= since
        }

    def newest_first(self) -> list[HeardSensor]:
        """Each sensor once, with its newest message; newest first."""
        newest: dict[str, HeardSensor] = {}
        for sensor in self._heard.values():
            known = newest.get(sensor.packet.device_id)
            if known is None or sensor.packet.received_at > known.packet.received_at:
                newest[sensor.packet.device_id] = sensor
        return sorted(
            newest.values(), key=lambda sensor: sensor.packet.received_at, reverse=True
        )


# A gateway's data server, as its diagnostic entity shows it
DATA_SERVER_OK: Final = "ok"  # took the last upload
DATA_SERVER_FAILING: Final = "failing"  # not reached, or an HTTP error
DATA_SERVER_OFF: Final = "off"  # forwarding off: Home Assistant answers
DATA_SERVER_STATES: Final = (DATA_SERVER_OK, DATA_SERVER_FAILING, DATA_SERVER_OFF)

# A gateway sends damaged data from when at least DAMAGED_MIN of its last
# DAMAGED_WINDOW messages were damaged until DAMAGED_WINDOW valid ones in a
# row. Seen after a long outage: one gateway damaged 64 messages in a row.
DAMAGED_WINDOW: Final = 10
DAMAGED_MIN: Final = 5


class GatewayStatus:
    """What a gateway's diagnostic entities show; updated with each upload."""

    def __init__(self) -> None:
        self.last_upload: datetime | None = None
        self.data_server: str | None = None  # DATA_SERVER_*, None: no upload yet
        self.damaged_messages = 0  # since the hub was loaded
        self.sends_damaged = False  # see DAMAGED_WINDOW
        self._recent: deque[bool] = deque(maxlen=DAMAGED_WINDOW)  # True: valid
        self._listeners: list[CALLBACK_TYPE] = []

    @callback
    def async_add_listener(self, update: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call update after each upload; returns the function to stop that."""
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def uploaded(self, code: str) -> None:
        """An upload with something new came (its answer follows).

        Not for an upload sent again: while the data server fails, the
        gateway repeats it every second or two (gateways.gateway_route).
        """
        self.last_upload = dt_util.utcnow()

    @callback
    def checked(self, valid: Iterable[bool]) -> bool:
        """The messages of an upload, in order: whether each was valid.

        Returns whether sends_damaged changed.
        """
        before = self.sends_damaged
        for message_valid in valid:
            self._recent.append(message_valid)
            if not message_valid:
                self.damaged_messages += 1
            damaged = self._recent.count(False)
            if damaged >= DAMAGED_MIN:
                self.sends_damaged = True
            elif not damaged:  # a damaged one leaves only after 10 more
                self.sends_damaged = False
        return self.sends_damaged != before

    @callback
    def answered(self, answered_by: str, status: int) -> None:
        """The upload was answered: by whom (ANSWERED_BY_*), with which status."""
        if answered_by == ANSWERED_BY_HOME_ASSISTANT:
            self.data_server = DATA_SERVER_OFF
        elif answered_by == ANSWERED_BY_DATA_SERVER and status == HTTPStatus.OK:
            self.data_server = DATA_SERVER_OK
        else:
            self.data_server = DATA_SERVER_FAILING
        for update in list(self._listeners):
            update()


@dataclass
class RuntimeData:
    """What a loaded hub entry holds (``entry.runtime_data``).

    devices: the devices set up, by subentry id; the update listener
    compares them with the subentries to find what changed.
    add_device_entities: set by the sensor platform; adds the entities of a
    device added to the hub.
    gateways: the gateways set up (their settings, see gateways.py), by
    subentry id. gateway_stops: by subentry id, the functions that stop
    taking a gateway's uploads. heard: the sensors the gateways hear, for
    "Add device" (also sensors not in the hub). gateway_status: by gateway
    ID, what its diagnostic entities show. add_gateway_entities: set by the
    sensor platform; adds the entities of a gateway added to the hub.
    """

    coordinator: MobileAlertsCoordinator
    devices: dict[str, DeviceConfig] = field(default_factory=dict)
    add_device_entities: Callable[[ConfigSubentry], None] | None = None
    gateways: "dict[str, GatewaySettings]" = field(default_factory=dict)
    gateway_stops: dict[str, CALLBACK_TYPE] = field(default_factory=dict)
    heard: HeardSensors = field(default_factory=lambda: HeardSensors())
    gateway_status: dict[str, GatewayStatus] = field(default_factory=dict)
    add_gateway_entities: Callable[[ConfigSubentry], None] | None = None

    def status_of(self, gateway_id: str) -> GatewayStatus:
        """The gateway's status, kept while the hub is loaded."""
        return self.gateway_status.setdefault(gateway_id, GatewayStatus())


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
