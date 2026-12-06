"""The hub's gateways (3.1): their settings, their uploads, restoring them.

A gateway subentry stores what "Add gateway" set up (GatewaySettings). While
the hub is loaded, the gateway's uploads reach the hub through the proxy
server (local/proxy.py); removing the gateway gives it back its original
proxy setting (restore.py does that, also after a failure).
"""

from __future__ import annotations

import dataclasses
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import IPv4Address, ip_interface
from typing import Any, Final

from homeassistant.components import network
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.util import dt as dt_util

from .local.decoder import BLOCK_SIZE, GatewayPacket, decode_blocks
from .local.gateway import (
    BROADCAST,
    PORT,
    GatewayConfig,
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
# A message older than its upload by this isn't used: a damaged block passes
# the checksum by chance (1 in 128), and damage clears bits, which usually
# moves its time days back. It doesn't count as damaged, though: the
# gateway keeps unconfirmed messages, so after a long outage real ones may
# be that old. A time ahead of the upload by this is impossible: damaged.
MAX_MESSAGE_AGE: Final = timedelta(days=1)
MAX_MESSAGE_AHEAD: Final = timedelta(minutes=5)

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
    def serial(self) -> str:
        """The serial number the gateway shows: 80 + the ID's last 6 digits."""
        return "80" + self.gateway_id[6:]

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


async def async_discovery_targets(hass: HomeAssistant) -> list[str]:
    """Where to send a search: every enabled adapter's broadcast address.

    Also when Home Assistant uses only its default adapter: then its network
    helper offers only 255.255.255.255, which some gateways don't answer.
    """
    targets = {IPv4Address(BROADCAST)}
    for adapter in await network.async_get_adapters(hass):
        if not adapter["enabled"]:
            continue
        for ip_info in adapter["ipv4"]:
            interface = ip_interface(
                f"{ip_info['address']}/{ip_info['network_prefix']}"
            )
            targets.add(interface.network.broadcast_address)
    return sorted(str(target) for target in targets)


def gateway_route(
    settings: GatewaySettings,
    on_readings: Callable[[list[Reading]], None],
    on_upload: Callable[[str], None] | None = None,
    on_contact: Callable[[str], None] | None = None,
    on_heard: Callable[[list[GatewayPacket]], None] | None = None,
    on_answer: Callable[[str, int], None] | None = None,
    on_checked: Callable[[list[bool]], None] | None = None,
) -> GatewayRoute:
    """What the proxy does with this gateway's uploads.

    on_readings gets the decoded sensor messages (types without a known
    layout left out); on_upload is told about every upload with something
    new (its code); on_contact gets the address each upload came from;
    on_heard gets every decoded sensor message, also of types without a
    known layout; on_answer gets who answered each upload and the HTTP
    status; on_checked gets, for each message of an upload in order, whether
    it was valid (False: damaged, see _damaged). Damaged messages go nowhere
    else, nor do messages older than MAX_MESSAGE_AGE.

    Only an upload's new messages count. While its upload isn't confirmed
    (the data server failed), a gateway sends it again every second or two,
    with each new message appended; the messages of the upload before were
    handled then. An upload with nothing new (or nothing at all) goes only
    to on_contact and on_answer (and on to the data server).
    """
    sent_before: set[bytes] = set()  # the parts of the gateway's last upload

    def handle(code: str, body: bytes) -> None:
        nonlocal sent_before
        parts = _upload_parts(body)
        new = [part for part in parts if part not in sent_before]
        sent_before = set(parts)
        if not new:
            return
        if on_upload is not None:
            on_upload(code)
        if code != CODE_SENSORS:
            _LOGGER.debug(
                "Gateway %s: message %s (%s)", settings.gateway_id, code, body.hex()
            )
            return
        now = dt_util.utcnow()
        decoded = decode_blocks(b"".join(new))
        damaged = [_damaged(packet, now) for packet in decoded]
        if on_checked is not None and decoded:
            on_checked([not bad for bad in damaged])
        packets = [
            packet
            for packet, bad in zip(decoded, damaged, strict=True)
            if packet is not None and not bad and _recent(packet, now)
        ]
        if on_heard is not None and packets:
            on_heard(packets)
        readings = [packet.to_reading() for packet in packets if packet.supported]
        if readings:
            on_readings(readings)

    return GatewayRoute(
        gateway_id=settings.gateway_id,
        forward_url=settings.forward_url,
        upstream_proxy=settings.upstream_proxy,
        on_upload=handle,
        on_contact=on_contact,
        on_answer=on_answer,
    )


def _upload_parts(body: bytes) -> list[bytes]:
    """An upload's messages: 64-byte blocks (the boot-up message is shorter)."""
    return [
        body[start : start + BLOCK_SIZE] for start in range(0, len(body), BLOCK_SIZE)
    ]


def _damaged(packet: GatewayPacket | None, now: datetime) -> bool:
    """Whether a message fails its checksum, or its time is in the future."""
    if packet is None:
        return True
    if packet.received_at <= now + MAX_MESSAGE_AHEAD:
        return False
    _LOGGER.debug(
        "Skipping message of %s: its time %s is in the future (damaged)",
        packet.device_id,
        packet.received_at.isoformat(),
    )
    return True


def _recent(packet: GatewayPacket, now: datetime) -> bool:
    """Whether a message is recent enough to use (see MAX_MESSAGE_AGE)."""
    if packet.received_at >= now - MAX_MESSAGE_AGE:
        return True
    _LOGGER.debug(
        "Skipping message of %s: its time %s is more than a day back",
        packet.device_id,
        packet.received_at.isoformat(),
    )
    return False


def forwarding_route(
    settings: GatewaySettings,
    on_contact: Callable[[str], None] | None = None,
    on_upload: Callable[[str, bytes], None] | None = None,
) -> GatewayRoute:
    """Uploads only passed on to the data server, also if forwarding was off.

    For a removed gateway until it has its original setting back: with that
    setting its data goes to the cloud, too.
    """
    return GatewayRoute(
        gateway_id=settings.gateway_id,
        forward_url=dataclasses.replace(settings, forward=True).forward_url,
        upstream_proxy=settings.upstream_proxy,
        on_upload=on_upload or (lambda code, body: None),
        on_contact=on_contact,
    )


async def async_start_gateway(
    hass: HomeAssistant,
    settings: GatewaySettings,
    on_readings: Callable[[list[Reading]], None],
    on_contact: Callable[[str], None] | None = None,
    on_heard: Callable[[list[GatewayPacket]], None] | None = None,
    on_upload: Callable[[str], None] | None = None,
    on_answer: Callable[[str, int], None] | None = None,
    on_checked: Callable[[list[bool]], None] | None = None,
) -> CALLBACK_TYPE:
    """Take this gateway's uploads; returns the function to stop that.

    The callbacks: see gateway_route.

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
    return server.async_add_gateway(
        gateway_route(
            settings,
            on_readings,
            on_upload,
            on_contact=on_contact,
            on_heard=on_heard,
            on_answer=on_answer,
            on_checked=on_checked,
        )
    )


async def async_find_gateway(
    hass: HomeAssistant, gateway_id: str, addresses: Iterable[str]
) -> GatewayConfig:
    """The gateway's settings: asked at each address in turn, then by a search.

    Raises:
        GatewayError: no answer
    """
    port = gateway_udp_port()
    for address in dict.fromkeys(addresses):
        try:
            return await async_get_config(
                gateway_id, target=address, port=port, timeout=ANSWER_SECONDS
            )
        except (GatewayError, OSError) as err:
            _LOGGER.debug("Gateway %s at %s: %s", gateway_id, address, err)
    try:
        return await async_get_config(
            gateway_id,
            targets=await async_discovery_targets(hass),
            port=port,
            timeout=ANSWER_SECONDS,
        )
    except OSError as err:
        raise GatewayError(f"gateway {gateway_id} not found: {err}") from err


async def async_restore_gateway(
    hass: HomeAssistant,
    settings: GatewaySettings,
    addresses: Iterable[str] = (),
    *,
    restart: bool = False,
) -> None:
    """Give a removed gateway its original proxy setting back.

    It's asked at its stored address, then at addresses (where its uploads
    came from: DHCP may have given it another one), then by a search. Only
    if it still uses Home Assistant: a setting changed meanwhile stays. The
    copy kept in the gateway is cleared.

    restart: it was restored but still sends its data to Home Assistant, so
    it didn't restart: its stored setting is written again, and restarted.

    Raises:
        GatewayError: the gateway didn't answer, or didn't take the setting
    """
    config = await async_find_gateway(
        hass, settings.gateway_id, [settings.host, *addresses]
    )
    proxy = settings.original
    if config.proxy != settings.proxy:
        if not restart:
            _LOGGER.info(
                "Gateway %s no longer sends its data to Home Assistant (proxy %s); "
                "its setting stays as it is",
                settings.gateway_id,
                config.proxy,
            )
            return
        proxy = config.proxy
    try:
        await async_set_proxy(
            config,
            proxy,
            target=config.address,
            port=gateway_udp_port(),
            saved=None,
        )
    except (OSError, ValueError) as err:
        raise GatewayError(f"gateway {settings.gateway_id}: {err}") from err
    _LOGGER.info(
        "Gateway %s has its original proxy setting back (%s)",
        settings.gateway_id,
        proxy,
    )
