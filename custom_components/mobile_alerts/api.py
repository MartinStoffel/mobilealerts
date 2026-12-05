"""Mobile Alerts API communication module."""

import json
import logging
import os
from asyncio import timeout
from collections.abc import Iterable
from typing import Any, Final

import aiohttp

from .models import Reading

_LOGGER: Final = logging.getLogger(__name__)


class ApiError(Exception):
    """Mobile Alerts API Error."""


class RateLimitError(ApiError):
    """The API refused the request: more than 3 calls per sensor and minute."""


class MobileAlertsApi:
    """Interact with Mobile Alerts API.

    Stateless: :meth:`async_fetch` returns the readings of the requested
    devices; the coordinator keeps the device list and the readings.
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
            :meth:`async_fetch`) because the upstream API returns ``HTTP 400``
            for some accounts when ``phoneid`` is included alongside
            ``deviceids`` (issue #54).
        """
        self._phone_id = phone_id
        self._session = session

    async def async_fetch(self, device_ids: Iterable[str]) -> dict[str, Reading]:
        """Fetch the latest readings of devices in one request.

        Devices the API doesn't return (unknown, or no recent data) are
        missing from the result. No devices: no request.

        Note:
            We intentionally do **not** send ``phoneid`` with ``lastmeasurement``
            requests. The Mobile Alerts API is inconsistent across accounts:
            when the supplied ``phoneid`` is not linked to the queried
            ``deviceids`` in MA's database the endpoint returns ``HTTP 400``
            (issue #54). The ``phoneid`` would only add alert flags, which the
            integration doesn't use.

        Args:
            device_ids: The device IDs to fetch

        Returns:
            Readings by device id, in the order of the response

        Raises:
            RateLimitError: HTTP 429
            ApiError: If the request fails or the API reports an error
        """
        device_ids = list(device_ids)
        if not device_ids:
            return {}
        _LOGGER.debug("Fetching %d device(s)", len(device_ids))
        response = await self._post_api_request({"deviceids": ",".join(device_ids)})
        readings = {}
        for device in response.get("devices") or []:
            _LOGGER.debug(
                "Device %s: measurement=%s",
                device.get("deviceid"),
                device.get("measurement"),
            )
            if (reading := Reading.from_cloud(device)) is not None:
                readings[reading.device_id] = reading
        return readings

    async def discover_devices(self) -> list[dict[str, Any]]:
        """Discover all available devices for this phone_id.

        It is the only request that sends ``phoneid`` (see :meth:`async_fetch`).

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
                if response.status == 429:
                    raise RateLimitError("HTTP 429")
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
