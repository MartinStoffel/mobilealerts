#!/usr/bin/env python3
"""Mock Mobile Alerts gateways: answer UDP find, config and reboot requests.

Written from MMMMobileAlerts' description of the gateway's UDP interface,
independently of custom_components/mobile_alerts/local/gateway.py, so the
tests check that module against the description rather than against itself.

Usage (for "scripts/Manual Testing Scripts.md"):
    python3 tests/mock_gateway.py [--port 18003] [--host 127.0.0.1]

    Then: python3 scripts/discover_gateways.py --target 127.0.0.1 --port 18003

One socket plays a LAN with one or more gateways (MockGateways), like a
broadcast reaching all of them:
    1 find all  every gateway that is up answers with its config
    2 find one  that gateway answers
    4 set       stores bytes 10-180 as config bytes 15-185 (DHCP address kept)
    5 reboot    the gateway doesn't answer for reboot_seconds
Every command is recorded in .commands as (command, gateway ID).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import struct
import time
from dataclasses import dataclass, field
from ipaddress import IPv4Address

_LOGGER = logging.getLogger(__name__)

CONFIG_SIZE = 186
SET_CONFIG_SIZE = 181


def build_config(
    gateway_id: str,
    *,
    ip: str = "192.168.1.50",
    use_dhcp: bool = True,
    fixed_ip: str = "192.168.1.222",
    netmask: str = "255.255.255.0",
    router: str = "192.168.1.254",
    dns: str = "192.168.1.253",
    name: str = "MOBILEALERTS-Gateway",
    server: str = "www.data199.com",
    use_proxy: bool = False,
    proxy_host: str = "192.168.1.1",
    proxy_port: int = 8080,
    saved: bytes = b"",
) -> bytes:
    """A "Get config" answer, laid out as in MMMMobileAlerts' table.

    saved: bytes put right after the data server name's terminating zero
    (python-mobilealerts keeps the original proxy setting there).
    """
    server_field = (server.encode() + b"\0" + saved).ljust(65, b"\0")
    assert len(server_field) == 65
    return (
        struct.pack(">H6sH", 3, bytes.fromhex(gateway_id), CONFIG_SIZE)
        + b"\0"  # 10: unknown, always 0
        + IPv4Address(ip).packed  # 11-14: address from DHCP
        + bytes([use_dhcp])  # 15
        + IPv4Address(fixed_ip).packed  # 16-19
        + IPv4Address(netmask).packed  # 20-23
        + IPv4Address(router).packed  # 24-27
        + name.encode().ljust(21, b"\0")  # 28-48
        + server_field  # 49-113
        + bytes([use_proxy])  # 114
        + proxy_host.encode().ljust(65, b"\0")  # 115-179
        + proxy_port.to_bytes(2, "big")  # 180-181
        + IPv4Address(dns).packed  # 182-185
    )


def saved_proxy(enabled: bool, host: str, port: int) -> bytes:
    """An original proxy setting the way python-mobilealerts saves it."""
    return b"\x19\x74" + bytes([enabled]) + port.to_bytes(2, "big") + host.encode()


@dataclass
class FakeGateway:
    """One gateway's state."""

    gateway_id: str
    config: bytearray
    down_until: float = 0.0

    @property
    def is_up(self) -> bool:
        return time.monotonic() >= self.down_until


@dataclass
class MockGateways(asyncio.DatagramProtocol):
    """Gateways sharing one UDP socket.

    reboot_seconds: how long a reboot takes. take_settings: whether "Set
    config" is stored (False plays a gateway that ignores it). lose: number
    of requests to ignore at first (lost packets). noise: a datagram sent
    before each answer (something else on the network).
    """

    gateways: list[FakeGateway] = field(default_factory=list)
    reboot_seconds: float = 0.2
    take_settings: bool = True
    lose: int = 0
    noise: bytes = b""
    commands: list[tuple[int, str]] = field(default_factory=list)
    transport: asyncio.DatagramTransport | None = None

    @classmethod
    def with_gateways(cls, *configs: bytes, **kwargs: object) -> MockGateways:
        """Gateways from "Get config" answers (see build_config)."""
        gateways = [FakeGateway(c[2:8].hex().upper(), bytearray(c)) for c in configs]
        return cls(gateways=gateways, **kwargs)  # type: ignore[arg-type]

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> int:
        """Listen; return the port."""
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=(host, port)
        )
        return self.transport.get_extra_info("sockname")[1]

    def stop(self) -> None:
        if self.transport is not None:
            self.transport.close()

    def gateway(self, gateway_id: str) -> FakeGateway:
        return next(g for g in self.gateways if g.gateway_id == gateway_id)

    def datagram_received(self, data: bytes, addr: tuple[str | int, ...]) -> None:
        if len(data) < 10:
            return
        command, raw_id, length = struct.unpack(">H6sH", data[:10])
        gateway_id = raw_id.hex().upper()
        self.commands.append((command, gateway_id))
        _LOGGER.info("Command %d for %s from %s", command, gateway_id, addr)
        if self.lose > 0:
            self.lose -= 1
            return
        if length != len(data):
            return
        for gateway in self.gateways:
            if not gateway.is_up:
                continue
            if command == 1 and raw_id == bytes(6):
                self._reply(gateway, addr)
            elif gateway.gateway_id != gateway_id:
                continue
            elif command == 2:
                self._reply(gateway, addr)
            elif command == 4 and len(data) == SET_CONFIG_SIZE and self.take_settings:
                gateway.config[15:CONFIG_SIZE] = data[10:SET_CONFIG_SIZE]
            elif command == 5:
                gateway.down_until = time.monotonic() + self.reboot_seconds

    def _reply(self, gateway: FakeGateway, addr: tuple[str | int, ...]) -> None:
        assert self.transport is not None
        if self.noise:
            self.transport.sendto(self.noise, addr)
        self.transport.sendto(bytes(gateway.config), addr)


async def _serve(host: str, port: int) -> None:
    mock = MockGateways.with_gateways(
        build_config("0A1B2C3D4E01", ip="192.168.1.50"),
        build_config(
            "0A1B2C3D4E02",
            ip="192.168.1.51",
            name="Garage",
            use_proxy=True,
            proxy_host="192.168.1.10",
            proxy_port=8080,
            saved=saved_proxy(False, "192.168.1.1", 8080),
        ),
        reboot_seconds=10,
    )
    port = await mock.start(host, port)
    print(f"Mock gateways 0A1B2C3D4E01 and 0A1B2C3D4E02 on {host}:{port} (UDP)")
    try:
        await asyncio.Event().wait()
    finally:
        mock.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18003)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(_serve(args.host, args.port))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
