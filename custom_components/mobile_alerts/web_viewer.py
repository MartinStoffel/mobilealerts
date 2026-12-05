"""Read the device list of a phone ID from the Mobile Alerts web viewer.

Used only by the add dialog ("Choose from phone ID"), started by the user;
never for polling. The documented API can't list the devices of a phone, the
web viewer (https://measurements.mobile-alerts.eu) can: posting the phone ID
to its start page returns an overview of all the phone's sensors.

The web viewer is a website, not an API: it may change or go away. It answers
only browsers (HTTP 403 for other clients), so these requests carry one fixed
browser identity. If the website refuses that, the feature reports an error
and the user enters device IDs instead: no other workarounds.

The cloud records each overview request in the app's action log ("dashboard
query"). The phone ID is used for this one request and never stored or logged
(anyone who knows it can read the sensors).

Self-contained on purpose: removing this file and its use in config_flow.py
removes the feature.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Final
from urllib.parse import parse_qs, urlsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

_LOGGER: Final = logging.getLogger(__name__)

# Testing aid (like MOBILE_ALERTS_API_URL in api.py): e.g. tests/mock_api_server.py
WEB_URL_ENV: Final = "MOBILE_ALERTS_WEB_URL"
WEB_URL: str = os.getenv(WEB_URL_ENV, "https://measurements.mobile-alerts.eu")

# Seconds for both requests together
REQUEST_TIMEOUT = 30

# The website refuses non-browser clients. One fixed browser identity, the
# headers a browser sends for a page; nothing else.
BROWSER_HEADERS: Final = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:161.0) "
        "Gecko/20100101 Firefox/161.0"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

_DEVICE_ID: Final = re.compile(r"[0-9A-F]{12}")


class WebViewerError(Exception):
    """The website didn't answer as expected: down, refused, or changed."""


class UnknownPhoneIdError(Exception):
    """The website doesn't know the phone ID (it shows its start page again)."""


@dataclass(frozen=True)
class PhoneSensor:
    """A sensor of the phone, as the web viewer lists it."""

    device_id: str
    name: str  # as named in the app; may be empty


async def async_fetch_phone_sensors(
    hass: HomeAssistant, phone_id: str
) -> list[PhoneSensor]:
    """Return the sensors of a phone ID (empty: the phone has none).

    Two requests, as a browser makes them: the start page (session cookies),
    then the form with the phone ID.

    Raises:
        UnknownPhoneIdError: the website doesn't know the phone ID.
        WebViewerError: the website is down, refused the request, or changed.
    """
    # Own session: own cookie jar, and the browser headers (HA's shared
    # session identifies as Home Assistant). HA's connector, so no SSL setup
    # in the event loop.
    session = async_create_clientsession(hass, auto_cleanup=False)
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            await _async_get_page(session, "get", {})
            page = await _async_get_page(
                session,
                "post",
                {
                    "data": {"phoneid": phone_id},
                    "headers": {
                        **BROWSER_HEADERS,
                        "Origin": WEB_URL,
                        "Referer": f"{WEB_URL}/",
                    },
                },
            )
    except TimeoutError as err:
        raise WebViewerError(f"no answer within {REQUEST_TIMEOUT} s") from err
    except aiohttp.ClientError as err:
        # The phone ID is in the body, never in the URL or the error
        raise WebViewerError(f"connection failed: {err}") from err
    finally:
        session.detach()  # the connector is HA's, don't close it

    sensors = parse_sensor_list(page)
    _LOGGER.debug("The web viewer lists %d sensors", len(sensors))
    return sensors


async def _async_get_page(
    session: aiohttp.ClientSession, method: str, kwargs: dict
) -> str:
    kwargs.setdefault("headers", BROWSER_HEADERS)
    async with session.request(method, f"{WEB_URL}/", **kwargs) as response:
        if response.status == 403:
            raise WebViewerError("HTTP 403: the website refused the request")
        if response.status != 200:
            raise WebViewerError(f"HTTP {response.status}")
        return await response.text()


def parse_sensor_list(page: str) -> list[PhoneSensor]:
    """Read the sensors from the overview page.

    Reads only the sensor headers (a link to a sensor's details with its
    device ID, and the link text: the name from the app), never the values:
    their labels are localized.

    Raises:
        UnknownPhoneIdError: the start page with the phone ID form again.
        WebViewerError: neither an overview nor the start page.
    """
    parser = _PageParser()
    parser.feed(page)
    parser.close()
    if parser.sensors:
        return [
            PhoneSensor(device_id, name) for device_id, name in parser.sensors.items()
        ]
    if parser.is_overview:
        return []
    if parser.has_phone_form:
        raise UnknownPhoneIdError
    raise WebViewerError("unexpected page: no sensor list, no phone ID form")


class _PageParser(HTMLParser):
    """Find sensor links, the overview's menu link and the phone ID form."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sensors: dict[str, str] = {}  # device id -> name, page order
        self.is_overview = False
        self.has_phone_form = False
        self._link_device: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "input" and attributes.get("name") == "phoneid":
            self.has_phone_form = True
        elif tag == "a":
            href = urlsplit(attributes.get("href") or "")
            page = href.path.rstrip("/").rsplit("/", 1)[-1].lower()
            if page == "sensorsoverview":
                self.is_overview = True
            elif page == "measurementdetails":
                device_id = (parse_qs(href.query).get("deviceid") or [""])[0].upper()
                if _DEVICE_ID.fullmatch(device_id):
                    self._link_device = device_id
                    self._link_text = []

    def handle_data(self, data: str) -> None:
        if self._link_device is not None:
            self._link_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._link_device is not None:
            name = " ".join("".join(self._link_text).split())
            self.sensors.setdefault(self._link_device, name)
            self._link_device = None
