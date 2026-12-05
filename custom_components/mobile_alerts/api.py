"""Mobile Alerts API communication module."""

import json
import logging
import os
from asyncio import timeout
from typing import Any, Final

import aiohttp

_LOGGER: Final = logging.getLogger(__name__)


class ApiError(Exception):
    """Mobile Alerts API Error."""


class MobileAlertsApi:
    """Interact with Mobile Alerts API.

    Devices added with :meth:`add_device` are polled together in one request
    by :meth:`fetch_data`. :meth:`fetch_device` fetches a single device right
    away, e.g. while it is being set up.
    """

    # Allow overriding API URL via environment variable (for testing)
    API_URL = os.getenv(
        "MOBILE_ALERTS_API_URL",
        "https://www.data199.com/api/pv1/device/lastmeasurement",
    )
    # Seconds until a request is given up
    REQUEST_TIMEOUT = 30

    def __init__(self, phone_id: str, session: aiohttp.ClientSession) -> None:
        """Initialize the API client.

        Args:
            phone_id: The Mobile Alerts phone/app id, or the sentinel
                ``"ui_devices"`` for users who configured devices via the HA
                UI without supplying a phone id.
            session: Home Assistant's shared client session
                (``async_get_clientsession(hass)``).

        Note:
            The ``phone_id`` is **only** used by :meth:`discover_devices`.
            The ``lastmeasurement`` requests deliberately omit it (see
            :meth:`fetch_device` / :meth:`fetch_data`) because the upstream
            API returns ``HTTP 400`` for some accounts when ``phoneid`` is
            included alongside ``deviceids`` (issue #54). The ``phone_id`` is
            still stored on the instance so a future feature (e.g. surfacing
            alert flags per issue #22) can opt back in without re-plumbing
            configuration.
        """
        self._phone_id = phone_id
        self._session = session
        self._device_ids: list[str] = []
        self._data: list[dict[str, Any]] | None = None

    @property
    def device_ids(self) -> list[str]:
        """Return the devices that are polled by :meth:`fetch_data`."""
        return list(self._device_ids)

    def add_device(self, device_id: str) -> None:
        """Poll a device from the next :meth:`fetch_data` on (no request now)."""
        if device_id not in self._device_ids:
            self._device_ids.append(device_id)

    def remove_device(self, device_id: str) -> None:
        """Stop polling a device and forget its last reading."""
        if device_id in self._device_ids:
            self._device_ids.remove(device_id)
        if self._data:
            self._data = [d for d in self._data if d.get("deviceid") != device_id]

    def get_reading(self, device_id: str) -> dict[str, Any] | None:
        """Get sensor reading for a specific device.

        Args:
            device_id: The device ID to fetch data for

        Returns:
            Device data dictionary or None if not found
        """
        if self._data is None:
            _LOGGER.debug("No sensor data available yet")
            return None

        for sensor_data in self._data:
            if device_id == sensor_data.get("deviceid"):
                return sensor_data

        # Normal for devices that haven't sent data recently: the API leaves
        # them out of the response. The entities show this as unavailable.
        _LOGGER.debug("Device %s not found in API response", device_id)
        return None

    async def fetch_device(self, device_id: str) -> None:
        """Fetch one device now and keep its reading.

        Used while a device is being set up, so its entities have data right
        away without re-fetching all other devices. The device does not need
        to be added first.

        Note:
            We intentionally do **not** send ``phoneid`` with ``lastmeasurement``
            requests. The Mobile Alerts API is inconsistent across accounts:
            when the supplied ``phoneid`` is not linked to the queried
            ``deviceids`` in MA's database the endpoint returns ``HTTP 400``
            (issue #54). The ``phoneid`` is only required by
            :meth:`discover_devices` and is therefore only attached there.

            Side effect: response ``measurement`` payloads will not include
            the alert-flag fields that are gated behind ``phoneid``. The HA
            integration does not currently expose those flags as entities, so
            this is a no-op for users. Re-introducing ``phoneid`` here is a
            future opt-in (issue #22 follow-up) and should be guarded against
            the same ``HTTP 400`` case before being shipped.

        Args:
            device_id: The device ID to fetch

        Raises:
            ApiError: If the request fails or the API reports an error
        """
        _LOGGER.debug("Fetching data for device %s", device_id)
        response = await self._post_api_request({"deviceids": device_id})
        devices = response.get("devices", [])
        if not devices:
            _LOGGER.warning("No data returned for device %s", device_id)
            return
        others = [d for d in self._data or [] if d.get("deviceid") != device_id]
        self._data = others + devices

    async def fetch_data(self, is_initial: bool = False) -> dict[str, Any] | None:
        """Fetch all added devices in a single request.

        Same rationale as :meth:`fetch_device`: ``phoneid`` is omitted to
        avoid ``HTTP 400`` for accounts where the phoneid is not linked to
        the queried devices in MA's database (issue #54).

        Args:
            is_initial: Currently unused - kept for backward compatibility

        Returns:
            dict with API response containing devices data, or None if empty

        Raises:
            ApiError: If the request fails or the API reports an error
        """
        if not self._device_ids:
            _LOGGER.debug("No devices registered for data fetching")
        else:
            _LOGGER.debug("Fetching %d devices (batch)", len(self._device_ids))
            response = await self._post_api_request(
                {"deviceids": ",".join(self._device_ids)}
            )
            self._data = response.get("devices", []) or None
            for device in self._data or []:
                _LOGGER.debug(
                    "Device %s: measurement=%s",
                    device.get("deviceid"),
                    device.get("measurement"),
                )

        return {"devices": self._data} if self._data else None

    async def discover_devices(self) -> list[dict[str, Any]]:
        """Discover all available devices for this phone_id.

        Unlike :meth:`fetch_data`, this doesn't require added devices. It is
        the only request that sends ``phoneid`` (see :meth:`fetch_device`).

        Returns:
            List of device dictionaries with 'deviceid' and other fields

        Raises:
            ApiError: If the request fails or the API reports an error
        """
        _LOGGER.debug("Discovering devices for phone_id %s", self._phone_id)
        # An empty deviceids asks the API for all devices of this phone_id
        response = await self._post_api_request(
            {"phoneid": self._phone_id, "deviceids": ""}
        )
        devices = response.get("devices", [])
        if not devices:
            _LOGGER.warning("No devices found for phone_id %s", self._phone_id)
        return devices

    async def _post_api_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Post a request to the Mobile Alerts API and return its response.

        Args:
            payload: The request payload (deviceids and optional phoneid)

        Returns:
            The parsed JSON response, with ``"success": true``

        Raises:
            ApiError: On timeouts, connection errors, HTTP errors, invalid
                JSON and responses with ``"success": false``. The coordinator
                turns this into a failed update, so entities show as
                unavailable instead of keeping stale values.
        """
        _LOGGER.debug("API Request: %s", payload)
        try:
            async with (
                timeout(self.REQUEST_TIMEOUT),
                self._session.post(self.API_URL, json=payload) as response,
            ):
                if response.status != 200:
                    raise ApiError(f"HTTP {response.status}")
                body = json.loads(await response.text())
        except TimeoutError as err:
            raise ApiError("Connection timeout") from err
        except aiohttp.ClientError as err:
            raise ApiError(f"Connection error: {err}") from err
        except ValueError as err:
            raise ApiError("Invalid JSON response") from err

        if not isinstance(body, dict):
            raise ApiError("Unexpected response")
        if not body.get("success", False):
            raise ApiError(
                f"API error {body.get('errorcode')}: {body.get('errormessage')}"
            )
        return body
