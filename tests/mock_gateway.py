#!/usr/bin/env python3
"""Mock Mobile Alerts gateways: UDP config, uploads through their proxy.

Written from MMMMobileAlerts' description of the gateway's UDP interface and
uploads, independently of custom_components/mobile_alerts/local/, so the
tests check those modules against the description rather than against
themselves.

Usage (for "scripts/Manual Testing Scripts.md"):
    python3 tests/mock_gateway.py [--port 18003] [--host 127.0.0.1]
                                  [--upload-every 30] [--deaf-file PATH]
                                  [--neighbours] [--damaged-file PATH]
                                  [--no-restart-file PATH]

    Then: python3 scripts/discover_gateways.py --target 127.0.0.1 --port 18003

One socket plays a LAN with one or more gateways (MockGateways), like a
broadcast reaching all of them:
    1 find all  every gateway that is up answers with its config
    2 find one  that gateway answers
    4 set       stores bytes 10-180 as config bytes 15-185 (DHCP address kept)
    5 reboot    the gateway doesn't answer for reboot_seconds
Every command is recorded in .commands as (command, gateway ID).

Uploads, like a real gateway, only while its proxy setting is on (without a
proxy they would go to the real cloud; the mock drops them):
    after a reboot  the 15-byte boot-up message (HTTP_IDENTIFY ...:00)
    upload()        sensor messages (...:C0). Data not confirmed (HTTP 200
                    with a 24-byte answer) is kept and sent again with the
                    next upload, as MMMMobileAlerts describes.
                    The CLI also sends it again every RETRY_SECONDS until
                    it's confirmed, as a real gateway does.
Every upload is recorded in .uploads as (gateway ID, code, bytes, status).
The CLI uploads a message of sensor 090005AC99E2 (type 09, an MA10300 of
tests/mock_api_server.py) every --upload-every seconds, only for gateways
whose settings were set in this run (.set_in_run): the proxy a gateway
starts with is a stand-in (e.g. the Garage's 192.168.1.10), nothing is sent
there. With --neighbours, each upload also has messages of three sensors not
in the mock API (neighbour_blocks), for "Add device" > what the gateways hear.
While the --damaged-file exists, the messages are damaged the way a real
gateway damaged them after a long outage (damaged_block).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import random
import struct
import time
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from pathlib import Path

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


def sensor_block(device_id: str, received_at: int, data: bytes) -> bytes:
    """One 64-byte sensor message (MMMMobileAlerts' upload description).

    data: from the tx counter on. Header = package length + 0xBC; the last
    byte is the 7-bit sum of the first 63.
    """
    length = 12 + len(data)
    package = (
        bytes([length + 0xBC])
        + received_at.to_bytes(4, "big")
        + bytes([length])
        + bytes.fromhex(device_id)
        + data
    ).ljust(63, b"\0")
    return package + bytes([sum(package) & 0x7F])


def temperature_word(celsius: float) -> int:
    """A signed 11-bit value in 1/10 degrees."""
    return round(celsius * 10) & 0x7FF


def type09_block(
    device_id: str,
    received_at: int,
    tx_counter: int,
    temperature: float,
    cable: float,
    humidity: int,
) -> bytes:
    """A message of a type 09 sensor (temperature, cable, humidity)."""
    values = (temperature_word(temperature), temperature_word(cable), humidity)
    return sensor_block(
        device_id,
        received_at,
        struct.pack(">H3H3H", tx_counter, *values, *values),
    )


def boot_message(gateway_id: str, sent_at: int | None = None) -> bytes:
    """The 15 bytes a gateway sends after starting.

    Size, the gateway's clock (UNIX seconds, as a real gateway sent it), its
    ID, then 1 and 50.
    """
    sent_at = int(time.time()) if sent_at is None else sent_at
    return struct.pack(">BI6sHH", 15, sent_at, bytes.fromhex(gateway_id), 1, 50)


async def http_put(
    proxy: tuple[str, int], url_host: str, identify: str, body: bytes
) -> tuple[int, bytes]:
    """PUT to the data server through a proxy, as the gateway does it.

    Returns HTTP status and body; status 0 if the proxy can't be reached.
    """
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(*proxy), 5)
    except (OSError, TimeoutError):
        return 0, b""
    try:
        writer.write(
            (
                f"PUT http://{url_host}/gateway/put HTTP/1.1\r\n"
                f"Host: {url_host}\r\n"
                f"HTTP_IDENTIFY: {identify}\r\n"
                "Content-Type: application/octet-stream\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode()
            + body
        )
        await writer.drain()
        response = await asyncio.wait_for(reader.read(), 30)
    except (OSError, TimeoutError):
        return 0, b""
    finally:
        writer.close()
    head, _, content = response.partition(b"\r\n\r\n")
    try:
        status = int(head.split(b" ", 2)[1])
    except (IndexError, ValueError):
        return 0, b""
    return status, content


@dataclass
class FakeGateway:
    """One gateway's state."""

    gateway_id: str
    config: bytearray
    down_until: float = 0.0
    # Sensor messages not confirmed yet
    pending: bytearray = field(default_factory=bytearray)
    # Its settings were set since the mock started
    set_in_run: bool = False
    # The settings it runs with until it restarts, if others were stored
    booted: bytes | None = None

    @property
    def is_up(self) -> bool:
        return time.monotonic() >= self.down_until

    @property
    def serial(self) -> str:
        return "80" + self.gateway_id[6:]

    @property
    def proxy(self) -> tuple[str, int] | None:
        """(host, port) while the proxy setting it runs with is on."""
        config = self.config if self.booted is None else self.booted
        if not config[114]:
            return None
        host = bytes(config[115:180]).split(b"\0", 1)[0].decode()
        return host, int.from_bytes(config[180:182], "big")

    @property
    def server(self) -> str:
        return bytes(self.config[49:114]).split(b"\0", 1)[0].decode()


@dataclass
class MockGateways(asyncio.DatagramProtocol):
    """Gateways sharing one UDP socket.

    reboot_seconds: how long a reboot takes. take_settings: whether "Set
    config" is stored (False plays a gateway that ignores it). lose: number
    of requests to ignore at first (lost packets). noise: a datagram sent
    before each answer (something else on the network). boot_message:
    whether a gateway sends its boot-up message to its proxy after a reboot.
    ignore_reboots: number of reboot commands to ignore (lost packets): a
    gateway runs with the settings it booted with until it restarts.
    no_restart_file: while this file exists, reboot commands are ignored
    (the CLI's --no-restart-file).
    deaf_file: while this file exists, requests are ignored (the CLI's
    --deaf-file: a gateway that can't be reached, switched by hand).
    """

    gateways: list[FakeGateway] = field(default_factory=list)
    reboot_seconds: float = 0.2
    take_settings: bool = True
    lose: int = 0
    noise: bytes = b""
    boot_message: bool = True
    ignore_reboots: int = 0
    no_restart_file: Path | None = None
    deaf_file: Path | None = None
    commands: list[tuple[int, str]] = field(default_factory=list)
    uploads: list[tuple[str, str, int, int]] = field(default_factory=list)
    transport: asyncio.DatagramTransport | None = None
    _tasks: set[asyncio.Task] = field(default_factory=set)
    _timers: list[asyncio.TimerHandle] = field(default_factory=list)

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
        for task in self._tasks:
            task.cancel()
        for timer in self._timers:
            timer.cancel()

    async def async_wait_uploads(self) -> None:
        """Wait until running uploads are done."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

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
        if self.deaf_file is not None and self.deaf_file.exists():
            _LOGGER.info("Not answering: %s exists", self.deaf_file)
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
                if gateway.booted is None:
                    gateway.booted = bytes(gateway.config)
                gateway.config[15:CONFIG_SIZE] = data[10:SET_CONFIG_SIZE]
                gateway.set_in_run = True
            elif command == 5 and self.ignore_reboots:
                self.ignore_reboots -= 1
            elif (
                command == 5 and self.no_restart_file and self.no_restart_file.exists()
            ):
                _LOGGER.info("Not restarting: %s exists", self.no_restart_file)
            elif command == 5:
                gateway.down_until = time.monotonic() + self.reboot_seconds
                self._timers.append(
                    asyncio.get_running_loop().call_later(
                        self.reboot_seconds, self._booted, gateway
                    )
                )

    def _reply(self, gateway: FakeGateway, addr: tuple[str | int, ...]) -> None:
        assert self.transport is not None
        if self.noise:
            self.transport.sendto(self.noise, addr)
        self.transport.sendto(bytes(gateway.config), addr)

    def _booted(self, gateway: FakeGateway) -> None:
        gateway.booted = None
        if not self.boot_message:
            return
        task = asyncio.ensure_future(
            self._async_put(gateway, "00", boot_message(gateway.gateway_id))
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _async_put(self, gateway: FakeGateway, code: str, body: bytes) -> int:
        """Send to the proxy; returns the HTTP status (0: not reached)."""
        proxy = gateway.proxy
        if proxy is None:
            _LOGGER.info(
                "%s: proxy off, data would go to the cloud", gateway.gateway_id
            )
            return 200
        status, content = await http_put(
            proxy, gateway.server, f"{gateway.serial}:{gateway.gateway_id}:{code}", body
        )
        self.uploads.append((gateway.gateway_id, code, len(body), status))
        _LOGGER.info(
            "%s: upload %s, %d bytes to %s:%d: HTTP %d%s",
            gateway.gateway_id,
            code,
            len(body),
            *proxy,
            status,
            "" if status == 200 and len(content) == 24 else " (not confirmed)",
        )
        return status if len(content) == 24 or status != 200 else 0

    def uploading(self) -> list[FakeGateway]:
        """The gateways the CLI uploads for: up, proxy on, set in this run."""
        return [
            gateway
            for gateway in self.gateways
            if gateway.is_up and gateway.proxy is not None and gateway.set_in_run
        ]

    async def upload(self, gateway_id: str, *blocks: bytes) -> bool:
        """Upload sensor messages, with those not confirmed before.

        Returns whether the upload was confirmed.
        """
        gateway = self.gateway(gateway_id)
        for block in blocks:
            gateway.pending += block
        status = await self._async_put(gateway, "C0", bytes(gateway.pending))
        if status != 200:
            return False
        gateway.pending.clear()
        return True


# Sensors the CLI's --neighbours adds: not in tests/mock_api_server.py
NEIGHBOUR_HYGROMETER = "09CAFE00AA01"  # type 09: an MA10300
NEIGHBOUR_THERMOMETER = "02CAFE00AA02"  # type 02: an MA10100
NEIGHBOUR_UNREADABLE = "17CAFE00AA03"  # type 17: no known layout


def neighbour_blocks(now: int, tx_counter: int) -> list[bytes]:
    """Messages of sensors in range that aren't in the hub (--neighbours)."""
    thermometer = temperature_word(round(8 + random.uniform(-1, 1), 1))
    return [
        type09_block(NEIGHBOUR_HYGROMETER, now, tx_counter, 23.5, 18.0, 61),
        sensor_block(
            NEIGHBOUR_THERMOMETER,
            now,
            struct.pack(">HHH", tx_counter, thermometer, thermometer),
        ),
        sensor_block(NEIGHBOUR_UNREADABLE, now, struct.pack(">H", tx_counter)),
    ]


def damaged_block(block: bytes, old: bytes) -> bytes:
    """A message written over an old one without clearing it first.

    Bits are only cleared, never set: so a real gateway's messages looked
    for 15 minutes after it couldn't reach Home Assistant for half an hour
    (wrong checksums, times days back, sensor types 00 and 01).
    """
    return bytes(new & kept for new, kept in zip(block, old, strict=True))


# What damaged_block writes over: a message of 15 days ago. Its transmit
# counter keeps the new one's 14 bits, so damaged messages differ like real
# ones (identical messages would count as sent again)
OLD_BLOCK = type09_block(
    "03CAFE00BB01", int(time.time()) - 15 * 86400, 0x3FFF, 12.0, 0.0, 42
)


# A real gateway sends data not confirmed again every 1.5 to 2 seconds
RETRY_SECONDS = 2.0


async def _upload_forever(
    mock: MockGateways,
    every: float,
    neighbours: bool = False,
    damaged_file: Path | None = None,
) -> None:
    """Gateways set in this run upload a message of 090005AC99E2 now and then.

    neighbours: also messages of sensors not in the hub (neighbour_blocks).
    damaged_file: while it exists, the messages are damaged (damaged_block).
    Data not confirmed is sent again every RETRY_SECONDS.
    """
    loop = asyncio.get_running_loop()
    due = loop.time() + every
    tx_counter = 0
    while True:
        await asyncio.sleep(max(0.0, min(RETRY_SECONDS, due - loop.time())))
        if loop.time() < due:
            for gateway in mock.uploading():
                if gateway.pending:
                    await mock.upload(gateway.gateway_id)
            continue
        due += every
        tx_counter += 1
        now = int(time.time())
        temperature = round(20 + random.uniform(-2, 2), 1)
        blocks = [
            type09_block(
                "090005AC99E2", now, tx_counter, temperature, temperature - 5, 50
            )
        ]
        if neighbours:
            blocks += neighbour_blocks(now, tx_counter)
        if damaged_file is not None and damaged_file.exists():
            _LOGGER.info("Damaged messages: %s exists", damaged_file)
            blocks = [damaged_block(block, OLD_BLOCK) for block in blocks]
        for gateway in mock.uploading():
            await mock.upload(gateway.gateway_id, *blocks)


async def _serve(
    host: str,
    port: int,
    upload_every: float,
    deaf_file: Path | None = None,
    neighbours: bool = False,
    damaged_file: Path | None = None,
    no_restart_file: Path | None = None,
) -> None:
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
        deaf_file=deaf_file,
        no_restart_file=no_restart_file,
    )
    port = await mock.start(host, port)
    print(f"Mock gateways 0A1B2C3D4E01 and 0A1B2C3D4E02 on {host}:{port} (UDP)")
    uploading = asyncio.ensure_future(
        _upload_forever(mock, upload_every, neighbours, damaged_file)
    )
    try:
        await asyncio.Event().wait()
    finally:
        uploading.cancel()
        mock.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18003)
    parser.add_argument(
        "--upload-every",
        type=float,
        default=30.0,
        help="seconds between sensor uploads of gateways whose proxy is on",
    )
    parser.add_argument(
        "--deaf-file",
        type=Path,
        help="ignore all requests while this file exists (touch it to make the "
        "gateways unreachable, delete it to make them answer again)",
    )
    parser.add_argument(
        "--neighbours",
        action="store_true",
        help=f"also upload messages of sensors not in the hub: "
        f"{NEIGHBOUR_HYGROMETER} (type 09), {NEIGHBOUR_THERMOMETER} (type 02) "
        f"and {NEIGHBOUR_UNREADABLE} (type 17, values not readable)",
    )
    parser.add_argument(
        "--damaged-file",
        type=Path,
        help="send damaged messages while this file exists (bits cleared, as a "
        "real gateway did after a long outage)",
    )
    parser.add_argument(
        "--no-restart-file",
        type=Path,
        help="ignore restart commands while this file exists (a lost packet): "
        "a gateway runs with its old settings until it restarts",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(
            _serve(
                args.host,
                args.port,
                args.upload_every,
                args.deaf_file,
                args.neighbours,
                args.damaged_file,
                args.no_restart_file,
            )
        )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
