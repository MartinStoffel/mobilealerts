"""The hub's gateways (3.1): their settings, their uploads, restoring them.

A gateway subentry stores what "Add gateway" set up (GatewaySettings). While
the hub is loaded, the gateway's uploads reach the hub through the proxy
server (local/proxy.py); removing the gateway gives it back its original
proxy setting.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from homeassistant.core import CALLBACK_TYPE, HomeAssistant

from .local.decoder import decode_upload
from .local.gateway import (
    PORT,
    GatewayError,
    ProxySetting,
    async_get_config,
    async_set_proxy,
)
from .local.proxy import CODE_SENSORS, GatewayRoute, async_get_proxy_server
from .models import Reading

_LOGGER: Final = logging.getLogger(__name__)

DEFAULT_PROXY_PORT: Final = 8099
# Seconds a gateway gets to answer (requests are repeated every second)
ANSWER_SECONDS = 5.0

# Testing aids only (like MOBILE_ALERTS_API_URL), e.g. for tests/mock_gateway.py
# and tests/mock_api_server.py: the gateways' UDP port, and where forwarded
# data goes instead of the gateway's data server.
GATEWAY_UDP_PORT_ENV: Final = "MOBILE_ALERTS_GATEWAY_UDP_PORT"
FORWARD_URL_ENV: Final = "MOBILE_ALERTS_GATEWAY_FORWARD_URL"

CONF_GATEWAY_ID: Final = "gateway_id"
CONF_HOST: Final = "host"
CONF_SERVER: Final = "server"
CONF_PROXY_HOST: Final = "proxy_host"
CONF_PROXY_PORT: Final = "proxy_port"
CONF_FORWARD: Final = "forward"
CONF_ORIGINAL: Final = "original"


def gateway_udp_port() -> int:
    """The UDP port gateways listen on (8003, unless overridden for tests)."""
    raw = os.getenv(GATEWAY_UDP_PORT_ENV)
    try:
        return int(raw) if raw else PORT
    except ValueError:
        return PORT


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    """What "Add gateway" set up; stored in the gateway subentry.

    host: the gateway's address. server: its data server (forwarding goes
    there). proxy_host, proxy_port: Home Assistant's address and the proxy
    port, as the gateway uses them. original: the gateway's proxy setting
    before, given back when it's removed.
    """

    gateway_id: str
    host: str
    server: str
    proxy_host: str
    proxy_port: int
    forward: bool
    original: ProxySetting

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> GatewaySettings:
        original = data[CONF_ORIGINAL]
        return cls(
            gateway_id=data[CONF_GATEWAY_ID],
            host=data[CONF_HOST],
            server=data[CONF_SERVER],
            proxy_host=data[CONF_PROXY_HOST],
            proxy_port=int(data[CONF_PROXY_PORT]),
            forward=bool(data[CONF_FORWARD]),
            original=ProxySetting(
                enabled=bool(original["enabled"]),
                host=original["host"],
                port=int(original["port"]),
            ),
        )

    def as_data(self) -> dict[str, Any]:
        return {
            CONF_GATEWAY_ID: self.gateway_id,
            CONF_HOST: self.host,
            CONF_SERVER: self.server,
            CONF_PROXY_HOST: self.proxy_host,
            CONF_PROXY_PORT: self.proxy_port,
            CONF_FORWARD: self.forward,
            CONF_ORIGINAL: {
                "enabled": self.original.enabled,
                "host": self.original.host,
                "port": self.original.port,
            },
        }

    @property
    def proxy(self) -> ProxySetting:
        """The gateway's proxy setting while it sends to Home Assistant."""
        return ProxySetting(enabled=True, host=self.proxy_host, port=self.proxy_port)

    @property
    def forward_url(self) -> str | None:
        """Where uploads go on to; None: not forwarded."""
        if not self.forward:
            return None
        return os.getenv(FORWARD_URL_ENV) or f"http://{self.server}/gateway/put"

    @property
    def upstream_proxy(self) -> str | None:
        """The gateway's original HTTP proxy, which forwarding goes through."""
        if not self.original.enabled or self.original == self.proxy:
            return None
        return f"http://{self.original.host}:{self.original.port}"


def gateway_route(
    settings: GatewaySettings,
    on_readings: Callable[[list[Reading]], None],
    on_upload: Callable[[str], None] | None = None,
) -> GatewayRoute:
    """What the proxy does with this gateway's uploads.

    on_readings gets the decoded sensor messages (types without a known
    layout left out); on_upload is told about every upload (its code).
    """

    def handle(code: str, body: bytes) -> None:
        if on_upload is not None:
            on_upload(code)
        if code != CODE_SENSORS:
            _LOGGER.debug(
                "Gateway %s: message %s (%s)", settings.gateway_id, code, body.hex()
            )
            return
        readings = [
            packet.to_reading() for packet in decode_upload(body) if packet.supported
        ]
        if readings:
            on_readings(readings)

    return GatewayRoute(
        gateway_id=settings.gateway_id,
        forward_url=settings.forward_url,
        upstream_proxy=settings.upstream_proxy,
        on_upload=handle,
    )


async def async_start_gateway(
    hass: HomeAssistant,
    settings: GatewaySettings,
    on_readings: Callable[[list[Reading]], None],
) -> CALLBACK_TYPE:
    """Take this gateway's uploads; returns the function to stop that.

    Raises:
        OSError: the proxy port can't be used
    """
    server = await async_get_proxy_server(hass, settings.proxy_port)
    if settings.forward and os.getenv(FORWARD_URL_ENV):
        _LOGGER.warning(
            "Data of gateway %s goes to %s, not to the cloud, because %s is set "
            "(testing aid only)",
            settings.gateway_id,
            settings.forward_url,
            FORWARD_URL_ENV,
        )
    return server.async_add_gateway(gateway_route(settings, on_readings))


async def async_restore_gateway(hass: HomeAssistant, settings: GatewaySettings) -> bool:
    """Give a removed gateway its original proxy setting back.

    Only if it still uses Home Assistant: a setting changed meanwhile (e.g.
    in the app) stays. The copy kept in the gateway is cleared.
    """
    port = gateway_udp_port()
    try:
        config = await async_get_config(
            settings.gateway_id,
            target=settings.host,
            port=port,
            timeout=ANSWER_SECONDS,
        )
        if config.proxy != settings.proxy:
            _LOGGER.info(
                "Gateway %s no longer sends its data to Home Assistant (proxy %s); "
                "its setting stays as it is",
                settings.gateway_id,
                config.proxy,
            )
            return True
        await async_set_proxy(
            config, settings.original, target=settings.host, port=port, saved=None
        )
    except (GatewayError, OSError) as err:
        _LOGGER.error(
            "Couldn't give gateway %s at %s its original proxy setting (%s) back: "
            "%s. It still sends its data to Home Assistant (%s:%d); while Home "
            "Assistant doesn't take it, the data doesn't reach the cloud either",
            settings.gateway_id,
            settings.host,
            settings.original,
            err,
            settings.proxy_host,
            settings.proxy_port,
        )
        return False
    _LOGGER.info(
        "Gateway %s has its original proxy setting back (%s)",
        settings.gateway_id,
        settings.original,
    )
    return True
