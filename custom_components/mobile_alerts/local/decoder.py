"""Decode the sensor messages a Mobile Alerts gateway uploads.

The gateway uploads what it hears as 64-byte blocks, one per sensor message.
:func:`decode_upload` turns an upload into :class:`GatewayPacket` objects, and
:meth:`GatewayPacket.to_reading` gives a :class:`Reading` with the cloud API's
keys and units, so local and cloud readings feed the same entities.

Block layout (all values big-endian):

====== ==================================================================
Offset Content
====== ==================================================================
0      unknown (package length + 0xBC)
1      time the gateway received the message, UNIX seconds (4 bytes)
5      package length: bytes used in this block
6      device ID (6 bytes); the first byte is the sensor type
12     tx counter (2 bytes; 3 bytes for types 0B and 18): bit 15 low
       battery, bit 14 sent because of an event, the rest a running counter
14/15  sensor data, layout by sensor type
63     checksum: sum of bytes 0-62, lower 7 bits
====== ==================================================================

Sources: the protocol notes of MMMMobileAlerts (sarnau), and
python-mobilealerts 0.1.13 (MIT, Copyright (c) 2021 PlusPlus-ua) for sensor
types the notes don't cover. Values follow the cloud API documentation
(docs/api_documentation.md) where the two differ:

- Rain: 0.258 mm per flip, like the cloud (the library uses 0.25). The rain
  entity is a total: a different scale would look like a reset whenever
  local and cloud readings alternate.
- Sensor errors: 43530 (not connected) and 65295 (out of range), the cloud's
  special values, which the entities already handle.

Not decoded:

- Types 17 (MA10870) and 20: no documented layout; the packet is still
  returned, with an empty measurement.
- MA10880 (type 15) key counters kp1c-kp4c: the cloud counts them, the
  message only says which key was pressed and how.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from ..models import SOURCE_GATEWAY, Reading

_LOGGER: Final = logging.getLogger(__name__)

BLOCK_SIZE: Final = 64
# Header, time, package length and device ID come before the tx counter
_COUNTER_OFFSET: Final = 12

# The cloud's special values (API documentation, "Special measurement values")
NOT_CONNECTED: Final = 43530
OUT_OF_RANGE: Final = 65295

# One flip of the rain gauge's seesaw, as the cloud counts it
RAIN_MM_PER_FLIP: Final = 0.258


class PacketError(ValueError):
    """A block that can't be decoded (size, checksum, package length)."""


@dataclass(frozen=True, slots=True)
class GatewayPacket:
    """One sensor message, as the gateway uploaded it.

    measurement uses the cloud API's keys (t1, h, r, ...); it is empty for
    sensor types this module can't decode (see :attr:`supported`).
    tx_counter, with device_id, identifies a message: the gateway sends
    unconfirmed messages again with its next upload.
    """

    device_id: str
    received_at: datetime
    tx_counter: int
    low_battery: bool
    by_event: bool
    measurement: Mapping[str, Any]
    raw: bytes = field(repr=False)

    @property
    def sensor_type(self) -> int:
        """The sensor type: the first byte of the device ID."""
        return int(self.device_id[:2], 16)

    @property
    def supported(self) -> bool:
        """Whether this module decodes this sensor type's values."""
        return self.sensor_type in _LAYOUTS

    def to_reading(self) -> Reading:
        """Return the message as a reading, shaped like the cloud's."""
        timestamp = int(self.received_at.timestamp())
        measurement = {"ts": timestamp, **self.measurement}
        return Reading(
            device_id=self.device_id,
            measurement=measurement,
            last_seen=self.received_at,
            low_battery=self.low_battery,
            source=SOURCE_GATEWAY,
            attributes={
                "deviceid": self.device_id,
                "lastseen": timestamp,
                "lowbattery": self.low_battery,
                "measurement": measurement,
            },
        )


def decode_upload(body: bytes) -> list[GatewayPacket]:
    """Decode the sensor messages of one upload.

    Blocks that can't be decoded are skipped (logged at debug level), like
    the cloud does: one bad block doesn't lose the others.
    """
    return [packet for packet in decode_blocks(body) if packet is not None]


def decode_blocks(body: bytes) -> list[GatewayPacket | None]:
    """Decode each block of one upload, in order; None: it can't be decoded.

    A gateway's memory can damage its data, so that most blocks fail the
    checksum for a while: the caller can count them. Logged at debug level.
    """
    if len(body) % BLOCK_SIZE:
        _LOGGER.debug(
            "Upload of %d bytes is not a multiple of %d; ignoring the last %d",
            len(body),
            BLOCK_SIZE,
            len(body) % BLOCK_SIZE,
        )
    packets: list[GatewayPacket | None] = []
    for start in range(0, len(body) - BLOCK_SIZE + 1, BLOCK_SIZE):
        block = body[start : start + BLOCK_SIZE]
        try:
            packets.append(decode_block(block))
        except PacketError as err:
            _LOGGER.debug("Skipping block %s: %s", block.hex().upper(), err)
            packets.append(None)
    return packets


def decode_block(block: bytes) -> GatewayPacket:
    """Decode one 64-byte block.

    Raises:
        PacketError: wrong size, wrong checksum, or a package length too
            short for the sensor type
    """
    if len(block) != BLOCK_SIZE:
        raise PacketError(f"{len(block)} bytes instead of {BLOCK_SIZE}")
    if sum(block[:63]) & 0x7F != block[63]:
        raise PacketError("wrong checksum")
    device_id = block[6:12].hex().upper()
    layout = _LAYOUTS.get(block[6])
    counter_size = layout.counter_size if layout else 2
    data_start = _COUNTER_OFFSET + counter_size
    length = block[5]
    if not data_start <= length < BLOCK_SIZE:
        raise PacketError(f"package length {length}")
    data = block[data_start:length]
    measurement: dict[str, Any] = {}
    if layout is not None:
        if len(data) < layout.data_size:
            raise PacketError(
                f"{len(data)} data bytes, sensor type {block[6]:02X} needs "
                f"{layout.data_size}"
            )
        measurement = layout.decode(data)
    counter = int.from_bytes(block[_COUNTER_OFFSET:data_start], "big")
    bits = counter_size * 8
    return GatewayPacket(
        device_id=device_id,
        received_at=datetime.fromtimestamp(int.from_bytes(block[1:5], "big"), UTC),
        tx_counter=counter & ((1 << (bits - 2)) - 1),
        low_battery=bool(counter >> (bits - 1) & 1),
        by_event=bool(counter >> (bits - 2) & 1),
        measurement=measurement,
        raw=bytes(block),
    )


# --- Values ---------------------------------------------------------------


def _word(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "big")


def _plain_temperature(raw: int) -> float:
    """Bits 0-10: signed temperature in 0.1 °C. Higher bits are ignored."""
    value = raw & 0x7FF
    if value & 0x400:
        value -= 0x800
    return round(value / 10, 1)


def _temperature(data: bytes, offset: int) -> float | int:
    """A temperature word: bit 12 sensor error, bit 13 overflow."""
    raw = _word(data, offset)
    if raw & 0x1000:
        return NOT_CONNECTED
    if raw & 0x2000:
        return OUT_OF_RANGE
    return _plain_temperature(raw)


def _humidity(value: int) -> float:
    """A humidity byte: bits 0-6 in %."""
    return float(value & 0x7F)


def _average_humidity(value: int) -> float | None:
    """An average humidity byte: bit 7 means not calculated yet."""
    return None if value & 0x80 else _humidity(value)


# --- Layouts by sensor type -----------------------------------------------
# Each decoder gets the data after the tx counter and returns cloud keys.


def _decode_01(data: bytes) -> dict[str, Any]:
    """Temperature and cable temperature."""
    return {"t1": _temperature(data, 0), "t2": _temperature(data, 2)}


def _decode_02(data: bytes) -> dict[str, Any]:
    """Temperature."""
    return {"t1": _temperature(data, 0)}


def _decode_03(data: bytes) -> dict[str, Any]:
    """Temperature and humidity."""
    return {"t1": _temperature(data, 0), "h": _humidity(data[3])}


def _decode_04(data: bytes) -> dict[str, Any]:
    """Temperature, humidity and water detector.

    The cloud reports the detector as t2; our water entity reads 1 as wet.
    The byte has bit 1 set and bit 0 clear when wet.
    """
    wet = bool(data[4] & 0x02) or not data[4] & 0x01
    return {
        "t1": _temperature(data, 0),
        "h": _humidity(data[3]),
        "t2": 1 if wet else 0,
    }


def _decode_05(data: bytes) -> dict[str, Any]:
    """Outdoor temperature, indoor temperature, humidity, CO2.

    CO2: bits 0-7 count 50 ppm, bit 8 is overflow.
    """
    co2 = _word(data, 6)
    return {
        "t1": _temperature(data, 2),
        "t2": _temperature(data, 0),
        "h": _humidity(data[5]),
        "ppm": OUT_OF_RANGE if co2 & 0x100 else float((co2 & 0xFF) * 50),
    }


def _decode_06_09(data: bytes) -> dict[str, Any]:
    """Temperature, pool or cable temperature, humidity."""
    return {
        "t1": _temperature(data, 0),
        "t2": _temperature(data, 2),
        "h": _humidity(data[5]),
    }


def _decode_07(data: bytes) -> dict[str, Any]:
    """Indoor temperature and humidity, outdoor temperature and humidity."""
    return {
        "t1": _temperature(data, 0),
        "h": _humidity(data[3]),
        "t2": _temperature(data, 4),
        "h2": _humidity(data[7]),
    }


def _decode_08(data: bytes) -> dict[str, Any]:
    """Rain gauge: temperature and the seesaw's flip counter.

    The temperature word's bits 14-15 tell the seesaw's position, so it has
    no error bits.
    """
    flips = _word(data, 2)
    return {
        "t1": _plain_temperature(_word(data, 0)),
        "r": round(flips * RAIN_MM_PER_FLIP, 3),
        "rf": flips,
    }


def _decode_0a(data: bytes) -> dict[str, Any]:
    """Detector alarm (MA10860): the cloud reports only the temperature.

    Bits 12-15 are alarm flags, so the word has no error bits.
    """
    return {"t1": _plain_temperature(_word(data, 0))}


def _decode_0b(data: bytes) -> dict[str, Any]:
    """Wind: direction (0-15, N clockwise), speed and gust in m/s.

    Byte 0: bits 4-7 direction, bit 1 is bit 8 of the speed, bit 0 bit 8 of
    the gust (as in MMMMobileAlerts' notes and code; python-mobilealerts has
    the two bits the other way round). Only matters above 25.5 m/s.
    """
    flags = data[0]
    return {
        "ws": round((((flags & 0x02) << 7) | data[1]) / 10, 1),
        "wg": round((((flags & 0x01) << 8) | data[2]) / 10, 1),
        "wd": flags >> 4,
    }


def _decode_0e(data: bytes) -> dict[str, Any]:
    """Temperature and humidity in 0.1 % (bits 0-9)."""
    return {"t1": _temperature(data, 0), "h": (_word(data, 2) & 0x3FF) / 10}


def _decode_0f(data: bytes) -> dict[str, Any]:
    """Indoor and outdoor temperature."""
    return {"t1": _temperature(data, 0), "t2": _temperature(data, 2)}


def _decode_10(data: bytes) -> dict[str, Any]:
    """Window/door contact: bit 15 set means open."""
    return {"w": bool(_word(data, 0) & 0x8000)}


def _decode_11(data: bytes) -> dict[str, Any]:
    """Indoor temperature and humidity (t1, h1) plus three remote sensors."""
    return {
        "t1": _temperature(data, 12),
        "h1": _humidity(data[15]),
        "t2": _temperature(data, 0),
        "h2": _humidity(data[3]),
        "t3": _temperature(data, 4),
        "h3": _humidity(data[7]),
        "t4": _temperature(data, 8),
        "h4": _humidity(data[11]),
    }


def _decode_12(data: bytes) -> dict[str, Any]:
    """Humidity guard: humidity averages, temperature, humidity."""
    return {
        "t1": _temperature(data, 4),
        "h": _humidity(data[6]),
        "h3havg": _average_humidity(data[0]),
        "h24havg": _average_humidity(data[1]),
        "h7davg": _average_humidity(data[2]),
        "h30davg": _average_humidity(data[3]),
    }


def _decode_15(data: bytes) -> dict[str, Any]:
    """4-key switch: which key (bits 4-7, 1-4) and how (bits 0-3).

    How: 1 short, 2 double, 3 long, as the cloud's kpNt. The other keys
    report 0 (no key press), as in the cloud's response.
    """
    key, press = data[0] >> 4, data[0] & 0x0F
    return {f"kp{n}t": press if n == key else 0 for n in range(1, 5)}


def _decode_18(data: bytes) -> dict[str, Any]:
    """Temperature, humidity and air pressure in 0.1 hPa."""
    return {
        "t1": _temperature(data, 0),
        "h": _humidity(data[2]),
        "ap": round(_word(data, 3) / 10, 1),
    }


@dataclass(frozen=True, slots=True)
class _Layout:
    decode: Callable[[bytes], dict[str, Any]]
    # Data bytes the decoder reads
    data_size: int
    counter_size: int = 2


_LAYOUTS: Final[dict[int, _Layout]] = {
    0x01: _Layout(_decode_01, 4),
    0x02: _Layout(_decode_02, 2),
    0x03: _Layout(_decode_03, 4),
    0x04: _Layout(_decode_04, 5),
    0x05: _Layout(_decode_05, 8),
    0x06: _Layout(_decode_06_09, 6),
    0x07: _Layout(_decode_07, 8),
    0x08: _Layout(_decode_08, 4),
    0x09: _Layout(_decode_06_09, 6),
    0x0A: _Layout(_decode_0a, 2),
    0x0B: _Layout(_decode_0b, 3, counter_size=3),
    0x0E: _Layout(_decode_0e, 4),
    0x0F: _Layout(_decode_0f, 4),
    0x10: _Layout(_decode_10, 2),
    0x11: _Layout(_decode_11, 16),
    0x12: _Layout(_decode_12, 7),
    0x15: _Layout(_decode_15, 1),
    0x18: _Layout(_decode_18, 5, counter_size=3),
}

SUPPORTED_TYPES: Final = frozenset(_LAYOUTS)

# How often a sensor type sends when nothing happens, from python-mobilealerts
# 0.1.13; 02, 03, 07, 09, 0B, 12 and 18 as measured with a real gateway
# (December 2026; 07 and 12 differ from the library). Missing: types that
# send only on events (contacts, buttons) or whose period isn't known. Also
# the rain sensor (08): said to send every 2 hours when dry, but a real
# one's message while dry came nearly 6 days after the cloud's last reading.
# A sensor may send early when a value jumps (the event bit is set then).
TRANSMIT_PERIODS: Final[dict[int, timedelta]] = {
    0x01: timedelta(minutes=7),
    0x02: timedelta(minutes=7),
    0x03: timedelta(minutes=7),
    0x04: timedelta(minutes=7),
    0x05: timedelta(minutes=7),
    0x06: timedelta(minutes=7),
    0x07: timedelta(minutes=7),
    0x09: timedelta(minutes=3, seconds=30),
    0x0B: timedelta(minutes=7),
    0x0E: timedelta(minutes=3, seconds=30),
    0x0F: timedelta(minutes=7),
    0x11: timedelta(minutes=7),
    0x12: timedelta(minutes=10),
    0x18: timedelta(minutes=6),
}


def transmit_period(device_id: str) -> timedelta | None:
    """How often a device sends when nothing happens; None: unknown or never."""
    return TRANSMIT_PERIODS.get(int(device_id[:2], 16))
