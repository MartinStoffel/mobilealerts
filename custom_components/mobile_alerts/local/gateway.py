"""Find Mobile Alerts gateways on the LAN, read and change their proxy setting.

The gateway listens on UDP port 8003. Every packet starts with a 10-byte
header: command (word), gateway ID (6 bytes), packet length (word). All
values are big-endian.

======= ===============================================================
Command
======= ===============================================================
1       find all gateways (gateway ID 0); each answers with command 3
2       find one gateway; it answers with command 3
3       "Get config": the gateway's settings (186 bytes)
4       "Set config": new settings (181 bytes)
5       reboot (about 10 seconds)
======= ===============================================================

Packets go to the broadcast address unless the gateway's IP address is
known; the gateway answers both.

Writing follows MMMMobileAlerts' gateway sketch (public domain): "Set
config" is the "Get config" without its read-only bytes 10-14, with only the
proxy fields changed, so settings this module doesn't know are kept. Then
the gateway reboots, as MMMMobileAlerts' tools do.

python-mobilealerts and ha_mobilealerts keep the gateway's original proxy
setting in the unused bytes after the data server's name, marked 0x19 0x74.
:attr:`GatewayConfig.saved_proxy` reads it; writing keeps those bytes unless
told to save another setting there or to clear it.

Protocol from MMMMobileAlerts' notes (sarnau); the saved-setting format from
python-mobilealerts (MIT, Copyright (c) 2021 PlusPlus-ua).

This module doesn't import Home Assistant, so scripts/discover_gateways.py
can use it on its own.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import logging
import struct
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from typing import Final

_LOGGER: Final = logging.getLogger(__name__)

PORT: Final = 8003
BROADCAST: Final = "255.255.255.255"

CMD_FIND_ALL: Final = 1
CMD_FIND: Final = 2
CMD_CONFIG: Final = 3
CMD_SET_CONFIG: Final = 4
CMD_REBOOT: Final = 5

CONFIG_SIZE: Final = 186
SET_CONFIG_SIZE: Final = 181
_COMMAND_SIZE: Final = 10
# "Set config" lacks "Get config"'s bytes 10-14 (unknown byte, DHCP address)
_SET_CONFIG_SHIFT: Final = 5

# Field offsets in "Get config"
_DHCP_IP: Final = slice(11, 15)
_USE_DHCP: Final = 15
_FIXED_IP: Final = slice(16, 20)
_NETMASK: Final = slice(20, 24)
_ROUTER: Final = slice(24, 28)
_NAME: Final = slice(28, 49)
_SERVER: Final = slice(49, 114)
_USE_PROXY: Final = 114
_PROXY_HOST: Final = slice(115, 180)
_PROXY_PORT: Final = slice(180, 182)
_DNS: Final = slice(182, 186)
_PROXY_HOST_MAX: Final = 64

# Marks a saved original proxy setting (python-mobilealerts)
_SAVED_MARK: Final = b"\x19\x74"

# Seconds between repeated requests (UDP may lose packets)
_RESEND_SECONDS = 1.0
# Seconds the gateway gets to store new settings before the reboot
_SETTLE_SECONDS = 1.0


class _Unchanged(enum.Enum):
    UNCHANGED = enum.auto()


# set_proxy_packet(saved=UNCHANGED): keep the bytes of a saved setting as they are
UNCHANGED: Final = _Unchanged.UNCHANGED


class GatewayError(Exception):
    """The gateway didn't answer, or didn't take the new setting."""


@dataclass(frozen=True, slots=True)
class ProxySetting:
    """The gateway's HTTP proxy: whether it's used, and where it is."""

    enabled: bool
    host: str
    port: int

    def __str__(self) -> str:
        """Return e.g. "on, 192.168.1.10:8080"."""
        return f"{'on' if self.enabled else 'off'}, {self.host}:{self.port}"


@dataclass(frozen=True, slots=True)
class GatewayConfig:
    """A gateway's settings, from its "Get config" answer."""

    gateway_id: str
    dhcp_ip: IPv4Address
    use_dhcp: bool
    fixed_ip: IPv4Address
    netmask: IPv4Address
    router: IPv4Address
    dns: IPv4Address
    name: str
    server: str
    proxy: ProxySetting
    # Original setting kept by python-mobilealerts / ha_mobilealerts
    saved_proxy: ProxySetting | None
    raw: bytes = field(repr=False)
    # The address the answer came from (None: built from bytes alone)
    source_ip: str | None = field(default=None, compare=False)

    @classmethod
    def from_bytes(cls, packet: bytes) -> GatewayConfig:
        """Parse a "Get config" answer.

        Raises:
            GatewayError: not a "Get config" answer
        """
        if (
            len(packet) < CONFIG_SIZE
            or _word(packet, 0) != CMD_CONFIG
            or _word(packet, 8) != len(packet)
        ):
            raise GatewayError(f"not a gateway config ({len(packet)} bytes)")
        return cls(
            gateway_id=packet[2:8].hex().upper(),
            dhcp_ip=IPv4Address(packet[_DHCP_IP]),
            use_dhcp=packet[_USE_DHCP] != 0,
            fixed_ip=IPv4Address(packet[_FIXED_IP]),
            netmask=IPv4Address(packet[_NETMASK]),
            router=IPv4Address(packet[_ROUTER]),
            dns=IPv4Address(packet[_DNS]),
            name=_string(packet[_NAME]),
            server=_string(packet[_SERVER]),
            proxy=ProxySetting(
                enabled=packet[_USE_PROXY] != 0,
                host=_string(packet[_PROXY_HOST]),
                port=_word(packet, _PROXY_PORT.start),
            ),
            saved_proxy=_saved_proxy(packet),
            raw=bytes(packet),
        )

    @property
    def ip_address(self) -> IPv4Address:
        """The gateway's current address, by its settings."""
        return self.dhcp_ip if self.use_dhcp else self.fixed_ip

    @property
    def address(self) -> str:
        """Where to reach the gateway: where its answer came from, if known."""
        return self.source_ip or str(self.ip_address)

    @property
    def serial(self) -> str:
        """The serial number, as in the gateway's upload header: 80 + ID end."""
        return "80" + self.gateway_id[6:]

    def set_proxy_packet(
        self,
        proxy: ProxySetting,
        *,
        saved: ProxySetting | None | _Unchanged = UNCHANGED,
    ) -> bytes:
        """Build the "Set config" packet that changes only the proxy setting.

        saved: an original setting to keep in the gateway the way
        python-mobilealerts does, None to clear a kept one, UNCHANGED to
        keep the one there. (Its rest behind the proxy host is written
        again, as the proxy host changes; one that can't be written again
        stays byte for byte, but loses such a rest.)

        Raises:
            ValueError: host empty, longer than 64 bytes or not ASCII; port
                out of range; saved setting too long for the free bytes
        """
        host = _check_proxy(proxy)
        packet = bytearray(SET_CONFIG_SIZE)
        packet[0:10] = struct.pack(
            ">H6sH", CMD_SET_CONFIG, bytes.fromhex(self.gateway_id), SET_CONFIG_SIZE
        )
        packet[10:] = self.raw[10 + _SET_CONFIG_SHIFT : CONFIG_SIZE]
        shift = _SET_CONFIG_SHIFT
        packet[_USE_PROXY - shift] = 1 if proxy.enabled else 0
        start, stop = _PROXY_HOST.start - shift, _PROXY_HOST.stop - shift
        packet[start:stop] = host.ljust(stop - start, b"\0")
        packet[_PROXY_PORT.start - shift : _PROXY_PORT.stop - shift] = (
            proxy.port.to_bytes(2, "big")
        )
        if saved is UNCHANGED:
            if self.saved_proxy is not None:
                kept = bytes(packet)
                try:
                    _write_saved_proxy(packet, self.saved_proxy)
                except ValueError:
                    packet[:] = kept
        else:
            _write_saved_proxy(packet, saved)
        return bytes(packet)


def _check_proxy(proxy: ProxySetting) -> bytes:
    """The proxy host as bytes, after checking the setting fits the gateway."""
    host = proxy.host.encode("ascii")
    if not 0 < len(host) <= _PROXY_HOST_MAX:
        raise ValueError(f"proxy host must have 1-{_PROXY_HOST_MAX} characters")
    if not 0 < proxy.port < 0x10000:
        raise ValueError(f"proxy port {proxy.port} out of range")
    return host


def _write_saved_proxy(packet: bytearray, saved: ProxySetting | None) -> None:
    """Write (or clear) the saved original setting into a "Set config" packet.

    As python-mobilealerts does: behind the data server name's terminating
    zero, the mark and the data (enabled, port, host); what doesn't fit
    continues behind the proxy host's zero, after the mark again. The host
    ends with a zero here, so readers never cut its last character.
    """
    data = b""
    if saved is not None:
        data = (
            bytes([saved.enabled])
            + saved.port.to_bytes(2, "big")
            + _check_proxy(saved)
            + b"\0"
        )
    for field_slice in (_SERVER, _PROXY_HOST):
        start = field_slice.start - _SET_CONFIG_SHIFT
        stop = field_slice.stop - _SET_CONFIG_SHIFT
        end = packet.find(0, start, stop)
        if end < 0:
            continue  # the string fills the field: no room
        tail = bytearray(stop - end - 1)
        if data and len(tail) > len(_SAVED_MARK):
            part = data[: len(tail) - len(_SAVED_MARK)]
            tail[: len(_SAVED_MARK) + len(part)] = _SAVED_MARK + part
            data = data[len(part) :]
        packet[end + 1 : stop] = tail
    if data:
        raise ValueError("original proxy setting too long to keep in the gateway")


def _word(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _string(data: bytes) -> str:
    """A zero-terminated string field."""
    end = data.find(0)
    return data[: end if end >= 0 else len(data)].decode("utf-8", "replace")


def _saved_proxy(packet: bytes) -> ProxySetting | None:
    """The original proxy setting python-mobilealerts keeps in the gateway.

    It starts after the data server name's terminating zero, behind the
    mark, and may continue after the proxy host's zero: enabled (byte),
    port (word), host (zero-terminated).
    """
    data = b""
    for field_slice in (_SERVER, _PROXY_HOST):
        end = packet.find(0, field_slice.start, field_slice.stop)
        if end >= 0 and packet[end + 1 : end + 3] == _SAVED_MARK:
            data += packet[end + 3 : field_slice.stop]
    if len(data) <= 3:
        return None
    return ProxySetting(
        enabled=data[0] != 0,
        host=_string(data[3:]),
        port=_word(data, 1),
    )


def _command(command: int, gateway_id: str | None = None) -> bytes:
    gateway = bytes.fromhex(gateway_id) if gateway_id else bytes(6)
    return struct.pack(">H6sH", command, gateway, _COMMAND_SIZE)


class _Replies(asyncio.DatagramProtocol):
    """Collects the datagrams an endpoint receives, with their sender."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[bytes, str]] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: tuple[str | int, ...]) -> None:
        self.queue.put_nowait((data, str(addr[0])))

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error: %s", exc)


@asynccontextmanager
async def _endpoint(
    bind_host: str,
) -> AsyncIterator[tuple[asyncio.DatagramTransport, _Replies]]:
    loop = asyncio.get_running_loop()
    transport, replies = await loop.create_datagram_endpoint(
        _Replies, local_addr=(bind_host, 0), allow_broadcast=True
    )
    try:
        yield transport, replies
    finally:
        transport.close()


async def _exchange(
    packet: bytes,
    *,
    targets: Iterable[str],
    port: int,
    bind_host: str,
    timeout: float,
    done: Callable[[GatewayConfig], bool],
) -> dict[str, GatewayConfig]:
    """Send a packet (again every _RESEND_SECONDS) and collect configs.

    Stops when done(config) is true or after timeout. Returns the last
    config of each gateway that answered.
    """
    targets = list(targets)
    configs: dict[str, GatewayConfig] = {}
    async with _endpoint(bind_host) as (transport, replies):
        deadline = time.monotonic() + timeout
        next_send = 0.0
        while (now := time.monotonic()) < deadline:
            if now >= next_send:
                for target in targets:
                    transport.sendto(packet, (target, port))
                next_send = now + _RESEND_SECONDS
            try:
                async with asyncio.timeout(min(deadline, next_send) - now):
                    data, sender = await replies.queue.get()
            except TimeoutError:
                continue
            try:
                config = GatewayConfig.from_bytes(data)
            except GatewayError as err:
                _LOGGER.debug("Ignoring a datagram: %s", err)
                continue
            config = dataclasses.replace(config, source_ip=sender)
            configs[config.gateway_id] = config
            if done(config):
                break
    return configs


async def async_discover(
    *,
    targets: Iterable[str] = (BROADCAST,),
    port: int = PORT,
    bind_host: str = "0.0.0.0",
    timeout: float = 3.0,
) -> list[GatewayConfig]:
    """Find the gateways that answer within timeout seconds."""
    configs = await _exchange(
        _command(CMD_FIND_ALL),
        targets=targets,
        port=port,
        bind_host=bind_host,
        timeout=timeout,
        done=lambda config: False,
    )
    return list(configs.values())


async def async_get_config(
    gateway_id: str,
    *,
    target: str = BROADCAST,
    targets: Iterable[str] = (),
    port: int = PORT,
    bind_host: str = "0.0.0.0",
    timeout: float = 5.0,
) -> GatewayConfig:
    """Read one gateway's settings.

    targets: ask at all these addresses at once, instead of target.

    Raises:
        GatewayError: no answer within timeout seconds
    """
    gateway_id = gateway_id.upper()
    configs = await _exchange(
        _command(CMD_FIND, gateway_id),
        targets=list(targets) or [target],
        port=port,
        bind_host=bind_host,
        timeout=timeout,
        done=lambda config: config.gateway_id == gateway_id,
    )
    if (config := configs.get(gateway_id)) is None:
        raise GatewayError(f"gateway {gateway_id} didn't answer")
    return config


async def async_set_proxy(
    config: GatewayConfig,
    proxy: ProxySetting,
    *,
    target: str = BROADCAST,
    port: int = PORT,
    bind_host: str = "0.0.0.0",
    reboot: bool = True,
    timeout: float = 30.0,
    saved: ProxySetting | None | _Unchanged = UNCHANGED,
) -> GatewayConfig:
    """Change the gateway's proxy setting, reboot it, and check the result.

    config is the gateway's current config; all its other settings are
    written back unchanged. saved: see GatewayConfig.set_proxy_packet.

    Returns:
        The gateway's config after the change

    Raises:
        GatewayError: the gateway didn't answer with the new setting within
            timeout seconds
        ValueError: invalid proxy setting
    """
    packet = config.set_proxy_packet(proxy, saved=saved)
    async with _endpoint(bind_host) as (transport, _):
        transport.sendto(packet, (target, port))
        if reboot:
            await asyncio.sleep(_SETTLE_SECONDS)
            transport.sendto(_command(CMD_REBOOT, config.gateway_id), (target, port))
    _LOGGER.debug("Gateway %s: proxy set to %s", config.gateway_id, proxy)
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            new = await async_get_config(
                config.gateway_id,
                target=target,
                port=port,
                bind_host=bind_host,
                timeout=remaining,
            )
        except GatewayError:
            break
        if new.proxy == proxy and (saved is UNCHANGED or new.saved_proxy == saved):
            return new
        await asyncio.sleep(min(_RESEND_SECONDS, remaining))
    raise GatewayError(
        f"gateway {config.gateway_id} didn't take the proxy setting {proxy}"
    )
