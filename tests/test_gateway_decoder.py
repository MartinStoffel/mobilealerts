"""Tests for decoding gateway uploads (local/decoder.py).

Three kinds of test data:

- **Library vectors**: packets from python-mobilealerts' tests (MIT,
  Copyright (c) 2021 PlusPlus-ua) with the device IDs replaced by invented
  ones and the checksum recomputed. The expected values are the library's
  own expected output, converted to cloud keys, so they don't come from the
  code under test. Two deliberate differences: rain uses the cloud's 0.258 mm
  per flip, and a sensor error is the cloud's 43530.
- **Switch packets** from ha_mobilealerts (MIT, Copyright (c) 2022
  PlusPlus-ua). They use the placeholder ID 15FFFFFFFFFF and keep their
  original checksums, so they check the checksum rule independently.
- **Spec vectors**: invented packets built from the layout tables in
  MMMMobileAlerts' protocol notes, for the sensor types without library
  vectors. Each field is written out with its expected value.
"""

from datetime import UTC, datetime
from typing import Any

import pytest

from custom_components.mobile_alerts.device import DEVICE_MODELS
from custom_components.mobile_alerts.local.decoder import (
    BLOCK_SIZE,
    NOT_CONNECTED,
    OUT_OF_RANGE,
    SUPPORTED_TYPES,
    PacketError,
    decode_block,
    decode_upload,
)
from custom_components.mobile_alerts.models import SOURCE_GATEWAY

TIME = 1765000000  # 2025-12-06 05:46:40 UTC


def _block(
    device_id: str,
    data: str,
    *,
    counter: str = "0001",
    time: int = TIME,
    length: int | None = None,
) -> bytes:
    """Build a 64-byte block: header, time, length, ID, counter, data, checksum."""
    body = bytes.fromhex(device_id + counter + data.replace(" ", ""))
    if length is None:
        length = 6 + len(body)
    block = bytes([(length + 0xBC) & 0xFF]) + time.to_bytes(4, "big")
    block = (block + bytes([length]) + body).ljust(63, b"\0")
    return block + bytes([sum(block) & 0x7F])


def _with_byte(block: bytes, offset: int, value: int) -> bytes:
    """Change one byte and fix the checksum."""
    changed = bytearray(block)
    changed[offset] = value
    changed[63] = sum(changed[:63]) & 0x7F
    return bytes(changed)


# --- Library vectors (anonymised) ---------------------------------------

LIB_18 = (
    "E0618FBA0D2418A0000000B1403D1300FC26282100FC2628210203030404040101010101"
    "01400000000000000000000000000000000000000000000000000064"
)
LIB_02 = (
    "CE618FBA691202A0000000B23697003300351A2F00C813AA0A2F1A020202020102020203"
    "06400000000000000000000000000000000000000000000000000075"
)
LIB_03 = (
    "D2618FBA911603A0000000B31BBE00C40A3000C40A301A00000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000068"
)
LIB_06 = (
    "D6618FBBFE1A06A0000000B6342A00C813AA0A2F00C913AA0A2F1A000000000000000000"
    "0000000000000000000000000000000000000000000000000000006A"
)
LIB_08 = (
    "E161950AB22508A0000000B803FF400900E095189BAD83E58C6AC515C3F3D642C41EC607"
    "C2AC000000000000000000000000000000000000000000000000005B"
)
LIB_11 = (
    "EA63A5BEAA2E11A0000000C100A400C1084300D6083C00D3083C00E8083400C1084400D6"
    "083D00D3083C40EA08341A000000000000000000000000000000003E"
)
LIB_15 = (
    "CE5D8BCB801215FFFFFFFFFF4023128E0B0406000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000003B"
)
LIB_75 = (
    "CE5D8BCB801275FFFFFFFFFF4023128E0B0406000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000001B"
)

# --- Switch packets from ha_mobilealerts (original checksums) -------------

HA_15_KEY1_SHORT = (
    "CE5D8A6E0E1215FFFFFFFFFF4019114A090204000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000016"
)
HA_15_KEY2_SHORT = (
    "CE5D8BC69E1215FFFFFFFFFF401A210A4A0204000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000011"
)
HA_15_KEY1_LONG = (
    "CE5D8BC9301215FFFFFFFFFF401D13CB0A0305000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000001E"
)


def _keys(pressed: int, how: int) -> dict[str, int]:
    return {f"kp{n}t": how if n == pressed else 0 for n in range(1, 5)}


# (name, block, expected measurement); one entry per sensor type at least
VECTORS: list[tuple[str, bytes, dict[str, Any]]] = [
    # Library: "Temperature: 25.2°C, Humidity: 38%, Air pressure: 1027.3 hPa"
    ("lib-18", bytes.fromhex(LIB_18), {"t1": 25.2, "h": 38.0, "ap": 1027.3}),
    # Library: "Temperature: 5.1°C"
    ("lib-02", bytes.fromhex(LIB_02), {"t1": 5.1}),
    # Library: "Temperature: 19.6°C, Humidity: 48%"
    ("lib-03", bytes.fromhex(LIB_03), {"t1": 19.6, "h": 48.0}),
    # Library: "Temperature: 20.0°C, Humidity: 47%, Pool temperature: error"
    (
        "lib-06",
        bytes.fromhex(LIB_06),
        {"t1": 20.0, "t2": NOT_CONNECTED, "h": 47.0},
    ),
    # Library: "Temperature: 0.9°C, Rain: 56.0 mm" = 224 flips of 0.25 mm;
    # the cloud counts 0.258 mm per flip
    ("lib-08", bytes.fromhex(LIB_08), {"t1": 0.9, "r": 57.792, "rf": 224}),
    # Library: indoor 23.2°C 52%, external 1: 19.3°C 67%, 2: 21.4°C 60%,
    # 3: 21.1°C 60%
    (
        "lib-11",
        bytes.fromhex(LIB_11),
        {
            "t1": 23.2,
            "h1": 52.0,
            "t2": 19.3,
            "h2": 67.0,
            "t3": 21.4,
            "h3": 60.0,
            "t4": 21.1,
            "h4": 60.0,
        },
    ),
    # Library: "Key pressed: green, Key press type: double"
    ("lib-15", bytes.fromhex(LIB_15), _keys(1, 2)),
    ("ha-15-key1-short", bytes.fromhex(HA_15_KEY1_SHORT), _keys(1, 1)),
    ("ha-15-key2-short", bytes.fromhex(HA_15_KEY2_SHORT), _keys(2, 1)),
    ("ha-15-key1-long", bytes.fromhex(HA_15_KEY1_LONG), _keys(1, 3)),
    # Spec: temperature 24.0, cable -2.6 (2048 - 26 = 0x7E6), previous values
    (
        "spec-01",
        _block("01A0000000A1", "00F0 07E6 00EF 07E5"),
        {"t1": 24.0, "t2": -2.6},
    ),
    # Spec: 21.0 °C, humidity 0x37 = 55 %, water byte 0xAA: bit 1 set = wet
    (
        "spec-04-wet",
        _block("04A0000000A1", "00D2 0A37 AA 00D1 0A37 A9"),
        {"t1": 21.0, "h": 55.0, "t2": 1},
    ),
    # Spec: water byte 0xA9: bit 0 set = dry
    (
        "spec-04-dry",
        _block("04A0000000A1", "00D2 0A37 A9 00D2 0A37 A9"),
        {"t1": 21.0, "h": 55.0, "t2": 0},
    ),
    # Spec: outdoor 5.0, indoor 22.0, humidity 45 %, CO2 18 x 50 ppm
    (
        "spec-05",
        _block("05A0000000A1", "0032 00DC 0A2D 0012 0032 00DC 0A2D"),
        {"t1": 22.0, "t2": 5.0, "h": 45.0, "ppm": 900.0},
    ),
    # Spec: CO2 bit 8 = overflow
    (
        "spec-05-co2-overflow",
        _block("05A0000000A1", "0032 00DC 0A2D 0100 0032 00DC 0A2D"),
        {"t1": 22.0, "t2": 5.0, "h": 45.0, "ppm": OUT_OF_RANGE},
    ),
    # Spec: indoor 21.5 °C 42 %, outdoor -1.0 °C (0x7F6) 90 %
    (
        "spec-07",
        _block("07A0000000A1", "00D7 0A2A 07F6 0A5A 00D7 0A2A 07F6 0A5A"),
        {"t1": 21.5, "h": 42.0, "t2": -1.0, "h2": 90.0},
    ),
    # Spec: 22.5 °C with bit 14 set (unknown, ignored), cable 10.0, 60 %
    (
        "spec-09",
        _block("09A0000000A1", "40E1 0064 0A3C 00E1 0064 0A3C"),
        {"t1": 22.5, "t2": 10.0, "h": 60.0},
    ),
    # Spec: alarm flags in bits 12-15 (all set), temperature 0x0C8 = 20.0
    ("spec-0a", _block("0AA0000000A1", "F0C8"), {"t1": 20.0}),
    # Spec: 3-byte counter; direction 6 (ESE), speed 3.0, gust 5.0 m/s,
    # 0xD2 x 2 s since the last message, then 4 previous states
    (
        "spec-0b",
        _block(
            "0BA0000000A1",
            "601E32D2 601E32D2 601E32D2 601E32D2 601E32D2",
            counter="000123",
        ),
        {"ws": 3.0, "wg": 5.0, "wd": 6},
    ),
    # Spec: direction 15, bit 1 = speed bit 8 (0x12C = 30.0), bit 0 = gust
    # bit 8 (0x105 = 26.1)
    (
        "spec-0b-high-bits",
        _block("0BA0000000A1", "F32C05D2", counter="000124"),
        {"ws": 30.0, "wg": 26.1, "wd": 15},
    ),
    # Spec: direction 12 (W), only bit 0 = gust bit 8: speed 0xFA = 25.0,
    # gust 0x10A = 26.6 m/s
    (
        "spec-0b-gust-bit",
        _block("0BA0000000A1", "C1FA0AD2", counter="000125"),
        {"ws": 25.0, "wg": 26.6, "wd": 12},
    ),
    # Spec: 20.0 °C, humidity bits 0-9 0x216 = 53.4 %; bits 10-15 (unknown)
    # set: ignored
    (
        "spec-0e",
        _block("0EA0000000A1", "00C8 FE16 00 00C8 0216 00"),
        {"t1": 20.0, "h": 53.4},
    ),
    # Spec: indoor 20.0 °C, outdoor bit 13 = overflow
    (
        "spec-0f",
        _block("0FA0000000A1", "00C8 2000 00C8 2000"),
        {"t1": 20.0, "t2": OUT_OF_RANGE},
    ),
    # Spec: bit 15 = open; bits 13-14 time unit, bits 0-12 time
    ("spec-10-open", _block("10A0000000A1", "8005 2005 8005 2005"), {"w": True}),
    ("spec-10-closed", _block("10A0000000A1", "2005 8005 2005 8005"), {"w": False}),
    # Spec: averages 42, 43, 44 %, 30 days bit 7 = not calculated yet;
    # 23.0 °C, 45 %
    (
        "spec-12",
        _block("12A0000000A1", "2A 2B 2C AD 00E6 2D 0000000000000000"),
        {
            "t1": 23.0,
            "h": 45.0,
            "h3havg": 42.0,
            "h24havg": 43.0,
            "h7davg": 44.0,
            "h30davg": None,
        },
    ),
]

# Measurement keys per sensor type in the cloud API documentation
# (docs/api_documentation.md)
API_KEYS: dict[int, set[str]] = {
    0x01: {"t1", "t2"},
    0x02: {"t1"},
    0x03: {"t1", "h"},
    0x04: {"t1", "t2", "h"},
    0x05: {"t1", "t2", "h", "ppm"},
    0x06: {"t1", "t2", "h"},
    0x07: {"t1", "t2", "h", "h2"},
    0x08: {"t1", "r", "rf"},
    0x09: {"t1", "t2", "h"},
    0x0A: {"t1"},
    0x0B: {"ws", "wg", "wd"},
    0x0E: {"t1", "h"},
    0x0F: {"t1", "t2"},
    0x10: {"w"},
    0x11: {"t1", "t2", "t3", "t4", "h1", "h2", "h3", "h4"},
    0x12: {"t1", "h", "h3havg", "h24havg", "h7davg", "h30davg"},
    0x15: {f"kp{n}{kind}" for n in range(1, 5) for kind in "tc"} | {"sc"},
    0x17: {"t1", "t2"},
    0x18: {"t1", "h", "ap"},
    0x20: {"t1"},
}
# Cloud keys a gateway message doesn't carry: the cloud counts key presses
API_KEYS_NOT_DECODED: dict[int, set[str]] = {
    0x15: {"kp1c", "kp2c", "kp3c", "kp4c", "sc"},
}


@pytest.mark.parametrize(
    ("block", "expected"),
    [pytest.param(block, expected, id=name) for name, block, expected in VECTORS],
)
def test_decodes_measurement(block: bytes, expected: dict[str, Any]) -> None:
    """Each vector decodes to the expected values in cloud keys."""
    packet = decode_block(block)

    assert packet.supported
    assert packet.measurement == expected


def test_vectors_cover_every_supported_type() -> None:
    """Every decoded sensor type has a vector."""
    assert {decode_block(block).sensor_type for _, block, _ in VECTORS} == set(
        SUPPORTED_TYPES
    )


@pytest.mark.parametrize("sensor_type", sorted(SUPPORTED_TYPES))
def test_keys_match_cloud_api(sensor_type: int) -> None:
    """A local reading has the keys the cloud reports for that sensor type."""
    decoded = {
        key
        for _, block, expected in VECTORS
        if decode_block(block).sensor_type == sensor_type
        for key in expected
    }

    assert decoded == API_KEYS[sensor_type] - API_KEYS_NOT_DECODED.get(
        sensor_type, set()
    )


def test_types_without_layout() -> None:
    """Types 17 and 20 are in the cloud API but have no documented layout."""
    assert set(API_KEYS) - SUPPORTED_TYPES == {0x17, 0x20}


# Sensor type of the models in device.py (python-mobilealerts' table; type 17
# from the API documentation)
TYPE_OF_MODEL = {
    "MA10120": 0x01,
    "MA10100": 0x02,
    "MA10200": 0x03,
    "MA10350": 0x04,
    "MA10700": 0x06,
    "MA10410": 0x07,
    "MA10650": 0x08,
    "MA10300": 0x09,
    "MA10660": 0x0B,
    "MA10450": 0x0F,
    "MA10800": 0x10,
    "TFA_30.3060.01:IT": 0x11,
    "MA10230": 0x12,
    "MA10880": 0x15,
    "MA10870": 0x17,
    "MA10238": 0x18,
}
# Model keys that local readings don't have. MA10700 and MA10450 list "h1",
# which the cloud API documentation doesn't have for their sensor types (it
# says "h" for type 06 and only temperatures for type 0F).
MODEL_KEYS_NOT_DECODED = {
    "MA10700": {"h1"},
    "MA10450": {"h1"},
    "MA10880": {"kp1c", "kp2c", "kp3c", "kp4c"},
    "MA10870": {"t1", "t2"},
}


@pytest.mark.parametrize("model_id", sorted(TYPE_OF_MODEL))
def test_model_entities_get_local_values(model_id: str) -> None:
    """A model's entities find their keys in local readings, gaps listed."""
    decoded = {
        key
        for _, block, expected in VECTORS
        if decode_block(block).sensor_type == TYPE_OF_MODEL[model_id]
        for key in expected
    }

    missing = DEVICE_MODELS[model_id]["measurement_keys"] - decoded
    assert missing == MODEL_KEYS_NOT_DECODED.get(model_id, set())


def test_header_fields() -> None:
    """Device ID, receive time, counter and flags come from the header."""
    packet = decode_block(bytes.fromhex(LIB_18))

    assert packet.device_id == "18A0000000B1"
    assert packet.sensor_type == 0x18
    # Library: "last event: 2021-11-13 13:13:49" (3-byte counter 0x403D13)
    assert packet.received_at == datetime(2021, 11, 13, 13, 13, 49, tzinfo=UTC)
    assert packet.by_event is True
    assert packet.low_battery is False
    assert packet.tx_counter == 0x3D13
    assert packet.raw == bytes.fromhex(LIB_18)


@pytest.mark.parametrize(
    ("counter", "low_battery", "by_event", "tx_counter"),
    [
        ("0005", False, False, 5),
        ("4005", False, True, 5),
        ("8005", True, False, 5),
        ("FFFF", True, True, 0x3FFF),
    ],
)
def test_counter_flags(
    counter: str, low_battery: bool, by_event: bool, tx_counter: int
) -> None:
    """Bit 15: low battery, bit 14: sent because of an event, rest: counter."""
    packet = decode_block(_block("02A0000000A1", "00C8 00C8", counter=counter))

    assert (packet.low_battery, packet.by_event, packet.tx_counter) == (
        low_battery,
        by_event,
        tx_counter,
    )


def test_three_byte_counter_flags() -> None:
    """Types 0B and 18: bit 23 low battery, bit 22 event, 22-bit counter."""
    packet = decode_block(_block("18A0000000A1", "00C8 2D 27DC", counter="C00007"))

    assert (packet.low_battery, packet.by_event, packet.tx_counter) == (True, True, 7)
    assert packet.measurement == {"t1": 20.0, "h": 45.0, "ap": 1020.4}


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("0000", 0.0),
        ("03FF", 102.3),
        ("0400", -102.4),
        ("07FF", -0.1),
        ("0F9C", -10.0),  # bit 11 (unknown) set: ignored
        ("C0C8", 20.0),  # bits 14 and 15 (unknown) set: ignored
        ("1000", NOT_CONNECTED),  # bit 12: sensor error ("---")
        ("2000", OUT_OF_RANGE),  # bit 13: overflow ("OFL")
        ("3000", NOT_CONNECTED),  # both: the error wins
    ],
)
def test_temperature_values(word: str, expected: float) -> None:
    """Signed 11-bit 0.1 °C, with the error bits as the cloud's values."""
    packet = decode_block(_block("02A0000000A1", word + "0000"))

    assert packet.measurement == {"t1": expected}


def test_rain_has_no_error_bits() -> None:
    """Rain gauge: bits 14-15 of the temperature tell the seesaw's position."""
    packet = decode_block(_block("08A0000000A1", "B0C8 0000 0000"))

    assert packet.measurement == {"t1": 20.0, "r": 0.0, "rf": 0}


def test_rain_rounds_like_the_cloud() -> None:
    """r is flips x 0.258 mm, rounded to the cloud's 3 decimals."""
    packet = decode_block(_block("08A0000000A1", "00C8 03DB 0000"))

    # 987 flips (the API documentation's example: 44 flips = 11.352 mm)
    assert packet.measurement == {"t1": 20.0, "r": 254.646, "rf": 987}


def test_unknown_type_keeps_header() -> None:
    """Types without a layout still give the device ID, time and battery."""
    packet = decode_block(bytes.fromhex(LIB_75))

    assert packet.device_id == "75FFFFFFFFFF"
    assert not packet.supported
    assert packet.measurement == {}
    assert packet.received_at == datetime(2019, 9, 25, 20, 18, 8, tzinfo=UTC)


def test_wrong_checksum() -> None:
    """A block whose checksum doesn't match is refused."""
    block = bytearray(bytes.fromhex(LIB_03))
    block[14] ^= 0x01

    with pytest.raises(PacketError, match="checksum"):
        decode_block(bytes(block))


def test_checksum_with_bit_7_set() -> None:
    """The checksum has 7 bits: a last byte with bit 7 set never matches."""
    block = bytearray(bytes.fromhex(LIB_03))
    block[63] |= 0x80

    with pytest.raises(PacketError, match="checksum"):
        decode_block(bytes(block))


@pytest.mark.parametrize("size", [0, 63, 65, 128])
def test_wrong_size(size: int) -> None:
    """Only single 64-byte blocks are decoded."""
    with pytest.raises(PacketError, match="bytes instead of 64"):
        decode_block(bytes(size))


@pytest.mark.parametrize("length", [0, 13, 64, 0xFF])
def test_impossible_package_length(length: int) -> None:
    """The package length must cover the counter and fit in the block."""
    block = _with_byte(bytes.fromhex(LIB_03), 5, length)

    with pytest.raises(PacketError, match="package length"):
        decode_block(block)


def test_package_too_short_for_type() -> None:
    """A package that ends before the sensor type's values is refused."""
    # Type 03 needs 4 data bytes (temperature, humidity); length 16 gives 2
    block = _with_byte(bytes.fromhex(LIB_03), 5, 16)

    with pytest.raises(PacketError, match="2 data bytes, sensor type 03 needs 4"):
        decode_block(block)


def test_upload_of_several_blocks(caplog: pytest.LogCaptureFixture) -> None:
    """Valid blocks are decoded in order; bad ones and leftovers are skipped."""
    bad = bytearray(bytes.fromhex(LIB_02))
    bad[20] ^= 0xFF
    body = (
        bytes.fromhex(LIB_03)
        + bytes(bad)
        + bytes.fromhex(LIB_18)
        + bytes.fromhex(LIB_75)
        + b"\x01" * 10
    )

    with caplog.at_level("DEBUG"):
        packets = decode_upload(body)

    assert [packet.device_id for packet in packets] == [
        "03A0000000B3",
        "18A0000000B1",
        "75FFFFFFFFFF",
    ]
    assert "wrong checksum" in caplog.text
    assert "ignoring the last 10" in caplog.text


def test_empty_upload() -> None:
    """No blocks, no packets."""
    assert decode_upload(b"") == []
    assert BLOCK_SIZE == 64


def test_to_reading() -> None:
    """A local reading looks like a cloud reading: keys, ts, battery, source."""
    packet = decode_block(_block("03A0000000A1", "00C8 0A2D 00C8 0A2D", counter="8001"))

    reading = packet.to_reading()

    measurement = {"ts": TIME, "t1": 20.0, "h": 45.0}
    assert reading.device_id == "03A0000000A1"
    assert reading.measurement == measurement
    assert reading.last_seen == datetime.fromtimestamp(TIME, UTC)
    assert reading.low_battery is True
    assert reading.source == SOURCE_GATEWAY
    assert reading.attributes == {
        "deviceid": "03A0000000A1",
        "lastseen": TIME,
        "lowbattery": True,
        "measurement": measurement,
    }


def test_reading_of_unknown_type() -> None:
    """Without a layout the reading has only the time."""
    reading = decode_block(bytes.fromhex(LIB_75)).to_reading()

    assert reading.measurement == {"ts": 0x5D8BCB80}
    assert reading.low_battery is False
