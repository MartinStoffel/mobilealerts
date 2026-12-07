"""Real gateway data: uploads of an MA10000 through Home Assistant's proxy.

tests/fixtures/gateway_capture.jsonl holds 92 uploads of 39 minutes in
December 2026 (the boot-up message and 91 sensor messages of 16 sensors of
8 types) as captured with debug logging, and the cloud's readings of these
sensors from the same log, anonymised with scripts/anonymise_capture.py:
the gateway's and the sensors' IDs are invented, the values and times are
real. Every upload was forwarded and confirmed by the Mobile Alerts cloud;
its answers are in the file too.

14 messages, of 7 types, are also among the cloud's readings: the decoder
must read them as the cloud did. The rain gauge sent once, 6 days after the
cloud's last reading of it. EXPECTED (the first 21 messages) keeps flags and
tx counters from changing unnoticed.
"""

import asyncio
import json
import re
import socket
import struct
from collections import defaultdict
from datetime import timedelta
from itertools import pairwise
from pathlib import Path
from types import MappingProxyType

import pytest
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant

from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.const import SUBENTRY_GATEWAY
from custom_components.mobile_alerts.device import find_models_for_sensor_type
from custom_components.mobile_alerts.gateways import FORWARD_URL_ENV, GatewaySettings
from custom_components.mobile_alerts.local.decoder import (
    GatewayPacket,
    decode_block,
    transmit_period,
)
from custom_components.mobile_alerts.local.gateway import ProxySetting
from custom_components.mobile_alerts.local.proxy import local_reply
from tests.mock_gateway import boot_message
from tests.setup_helpers import entity_id_for, hub_entry
from tests.test_anonymise_capture import load_anonymiser

FIXTURE = Path(__file__).parent / "fixtures" / "gateway_capture.jsonl"
RECORDS = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
UPLOADS = [record for record in RECORDS if "code" in record]
CLOUD = [record for record in RECORDS if "cloud_device" in record]
GATEWAY = "00CAFE000001"
# The cloud's bookkeeping, not measured values
CLOUD_ONLY = {"ts", "idx", "c", "lb"}

# (device ID, received at (UTC, 2026-12-05), tx counter, flags, values)
EXPECTED = [
    ("03CAFE000001", "21:38:00", 9438, "", {"t1": 19.3, "h": 47.0}),
    ("09CAFE000002", "21:38:26", 6073, "", {"t1": 29.8, "t2": 32.2, "h": 19.0}),
    ("0BCAFE000003", "21:38:45", 389024, "", {"ws": 0.3, "wg": 1.1, "wd": 2}),
    ("03CAFE000004", "21:38:46", 12028, "", {"t1": -1.6, "h": 97.0}),
    ("03CAFE000005", "21:39:09", 4786, "", {"t1": 21.1, "h": 57.0}),
    ("09CAFE000006", "21:39:18", 9008, "", {"t1": 22.8, "t2": 31.4, "h": 32.0}),
    (
        "07CAFE000007",
        "21:40:38",
        40,
        "",
        {"t1": 22.0, "h": 54.0, "t2": 0.4, "h2": 88.0},
    ),
    # Bit 22 of the 3-byte counter (python-mobilealerts reads it alike): on
    # type 09 a message sent early because a value jumped; the MA10238 sets
    # it on every message, one period apart all the same
    ("18CAFE000008", "21:40:53", 4581, "event", {"t1": 16.1, "h": 54.0, "ap": 1035.9}),
    ("02CAFE000009", "21:40:58", 13549, "", {"t1": 20.2}),
    ("09CAFE000002", "21:42:01", 6074, "", {"t1": 29.6, "t2": 31.3, "h": 19.0}),
    ("03CAFE00000A", "21:43:16", 1642, "", {"t1": 12.5, "h": 43.0}),
    ("02CAFE00000B", "21:43:46", 3923, "", {"t1": 14.8}),
    ("03CAFE00000C", "21:44:18", 8958, "", {"t1": 19.6, "h": 61.0}),
    (
        "12CAFE00000D",
        "21:44:36",
        5317,
        "",
        {
            "t1": 19.5,
            "h": 52.0,
            "h3havg": 52.0,
            "h24havg": 55.0,
            "h7davg": 55.0,
            "h30davg": 57.0,
        },
    ),
    (
        "12CAFE00000E",
        "21:44:41",
        10359,
        "",
        {
            "t1": 20.7,
            "h": 57.0,
            "h3havg": 56.0,
            "h24havg": 57.0,
            "h7davg": 56.0,
            "h30davg": 58.0,
        },
    ),
    ("03CAFE000001", "21:45:02", 9439, "", {"t1": 19.3, "h": 47.0}),
    ("09CAFE000002", "21:45:37", 6075, "", {"t1": 29.4, "t2": 30.7, "h": 19.0}),
    ("0BCAFE000003", "21:45:47", 389025, "", {"ws": 0.6, "wg": 2.0, "wd": 2}),
    ("03CAFE000004", "21:45:49", 12029, "", {"t1": -1.6, "h": 97.0}),
    ("03CAFE00000F", "21:46:10", 5849, "", {"t1": 20.0, "h": 61.0}),
    ("03CAFE000005", "21:46:12", 4787, "", {"t1": 21.0, "h": 57.0}),
]

# The hub's model for each sensor type in the capture
MODELS = {
    "02": "MA10100",
    "03": "MA10200",
    "07": "MA10410",
    "08": "MA10650",
    "09": "MA10300",
    "0B": "MA10660",
    "12": "MA10230",
    "18": "MA10238",
}


def messages() -> list[GatewayPacket]:
    """The sensor messages of the capture, decoded one block at a time."""
    packets = []
    for upload in UPLOADS:
        if upload["code"] == "C0":
            body = bytes.fromhex(upload["body"])
            assert len(body) % 64 == 0
            packets += [decode_block(body[i : i + 64]) for i in range(0, len(body), 64)]
    return packets


def test_values() -> None:
    """Every message decodes (right checksums, known types) to these values."""
    decoded = [
        (
            packet.device_id,
            f"{packet.received_at:%H:%M:%S}",
            packet.tx_counter,
            "low battery" if packet.low_battery else "event" if packet.by_event else "",
            dict(packet.measurement),
        )
        for packet in messages()
    ]

    assert decoded[: len(EXPECTED)] == EXPECTED
    assert len(decoded) == 91
    assert all(packet.supported for packet in messages())
    assert {f"{packet.received_at:%Y-%m-%d}" for packet in messages()} == {"2026-12-05"}


def test_decoder_reads_as_the_cloud() -> None:
    """Messages the cloud also has: the same values (wind speeds come as text)."""
    decoded = {
        (packet.device_id, int(packet.received_at.timestamp())): packet
        for packet in messages()
    }
    types = set()
    for reading in CLOUD:
        cloud = reading["measurement"]
        packet = decoded.get((reading["cloud_device"], cloud["ts"]))
        if packet is None:
            continue  # sent before the capture began
        types.add(packet.device_id[:2])
        assert {key: float(cloud[key]) for key in packet.measurement} == dict(
            packet.measurement
        ), packet.device_id
        # Pressure trends are the cloud's (kept from its reading), all else read
        extra = set(cloud) - set(packet.measurement) - CLOUD_ONLY
        assert all(re.fullmatch(r"apc[fr][1-6]", key) for key in extra)
    assert types == {"02", "03", "07", "09", "0B", "12", "18"}
    assert len(CLOUD) == 17


def test_rain_gauge_counts_as_the_cloud() -> None:
    """The rain gauge's message while dry: the cloud's flip count of days ago.

    It sends while dry too (no event), but the cloud's newest reading was
    nearly 6 days old: such messages are rare, or rarely reach the gateway.
    No rain since, so the counter is the same.
    """
    (packet,) = [p for p in messages() if p.device_id.startswith("08")]
    (cloud,) = [
        r["measurement"] for r in CLOUD if r["cloud_device"] == packet.device_id
    ]

    assert not packet.by_event
    assert packet.measurement["rf"] == cloud["rf"] == 16748
    assert packet.measurement["r"] == cloud["r"]
    assert packet.measurement["t1"] != cloud["t1"]
    assert packet.received_at.timestamp() - cloud["ts"] > 5 * 24 * 3600
    assert transmit_period(packet.device_id) is None  # never unavailable


def test_models_from_messages() -> None:
    """Choose from gateway: each sensor's messages give its model.

    Type 03 also matches two models whose type isn't known: asked for.
    """
    for packet in messages():
        models = [
            model_id
            for model_id, _ in find_models_for_sensor_type(
                packet.sensor_type, dict(packet.measurement)
            )
        ]
        expected = MODELS[packet.device_id[:2]]
        if packet.sensor_type == 0x03:
            assert models == [expected, "MA10241", "TFA_30.3303.02"]
        else:
            assert models == [expected], packet.device_id


def test_messages_one_period_apart() -> None:
    """A sensor's messages come one transmit period apart (some get lost).

    A message with the event bit may come early: both type 09 sensors sent
    one early when their probe temperature jumped by 2.1 °C, one of them by
    25 s (the other's 7 s are within the tolerance).
    """
    by_sensor: dict[str, list[GatewayPacket]] = defaultdict(list)
    for packet in messages():
        by_sensor[packet.device_id].append(packet)
    gaps = lost = early = 0
    for device_id, packets in by_sensor.items():
        period = transmit_period(device_id)
        if period is None:
            continue  # the rain gauge: no fixed period
        for before, after in pairwise(packets):
            sent = after.tx_counter - before.tx_counter
            gap = after.received_at - before.received_at
            due = sent * period
            if after.by_event and gap < due * 0.95:
                assert gap > due - period, (device_id, gap)
                early += 1
            else:
                assert abs(gap - due) <= due * 0.05, (device_id, gap)
            gaps += 1
            lost += sent - 1
    assert (gaps, lost, early) == (75, 3, 1)


def test_cloud_answers_like_home_assistant() -> None:
    """The cloud confirmed each upload with local_reply's format, its time now."""
    received = iter(messages())
    for upload in UPLOADS:
        reply = bytes.fromhex(upload["reply"])
        sent_at = int.from_bytes(reply[8:12], "big")
        assert (upload["status"], upload["answered_by"]) == (200, "data_server")
        assert reply == local_reply(sent_at)
        if upload["code"] == "C0":
            assert 0 <= sent_at - next(received).received_at.timestamp() < 60


def test_boot_message() -> None:
    """The boot-up message: size, the gateway's clock, its ID, 1, 50."""
    boot = UPLOADS[0]
    body = bytes.fromhex(boot["body"])
    size, clock, gateway_id, one, fifty = struct.unpack(">BI6sHH", body)
    reply_time = int.from_bytes(bytes.fromhex(boot["reply"])[8:12], "big")

    assert boot["code"] == "00"
    assert (size, gateway_id.hex().upper(), one, fifty) == (15, GATEWAY, 1, 50)
    assert 0 <= reply_time - clock < 60
    assert body == boot_message(GATEWAY, clock)  # the mock gateway sends the same


def test_only_invented_ids() -> None:
    """The fixture is the anonymiser's output: running it again changes nothing."""
    prefix = "2026-12-05 21:37:42.956 DEBUG (MainThread) [custom_components"
    lines = [
        f"{prefix}.mobile_alerts.capture] Upload {json.dumps(upload)}"
        for upload in UPLOADS
    ] + [
        f"{prefix}.mobile_alerts.api] Device {reading['cloud_device']}: "
        f"measurement={reading['measurement']!r}"
        for reading in CLOUD
    ]
    script = load_anonymiser()

    uploads, anonymiser, skipped = script.anonymise(lines)
    cloud, left_out = script.cloud_readings(lines, anonymiser)

    assert (skipped, left_out) == (0, 0)
    assert uploads == UPLOADS
    assert cloud == CLOUD
    assert set(anonymiser.gateways) == {GATEWAY}
    assert all(
        re.fullmatch(r"[0-9A-F]{2}CAFE[0-9A-F]{6}", s) for s in anonymiser.sensors
    )
    for upload in UPLOADS:
        assert (
            upload["headers"]["HTTP_IDENTIFY"] == f"80000001:{GATEWAY}:{upload['code']}"
        )


# --- Replayed through the proxy into the hub --------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def replay(port: int, upload: dict) -> tuple[int, bytes]:
    """Send an upload as the gateway sent it: its headers, in its order."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = "PUT http://www.data199.com/gateway/put HTTP/1.1\r\n" + "".join(
        f"{name}: {value}\r\n" for name, value in upload["headers"].items()
    )
    writer.write(head.encode() + b"\r\n" + bytes.fromhex(upload["body"]))
    await writer.drain()
    response = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    status_line, _, rest = response.partition(b"\r\n")
    return int(status_line.split()[1]), rest.partition(b"\r\n\r\n")[2]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


async def test_replay_updates_entities(
    hass: HomeAssistant, mock_api, monkeypatch: pytest.MonkeyPatch, unload_all
) -> None:
    """The real uploads, sent again: forwarded unchanged, entities updated."""
    # The capture is from 5 December 2026: without this, its messages are more
    # than a day old from the 7th on and not used (the limit has its own tests)
    monkeypatch.setattr(
        "custom_components.mobile_alerts.gateways.MAX_MESSAGE_AGE",
        timedelta(days=36500),
    )
    monkeypatch.setenv(
        FORWARD_URL_ENV,
        MobileAlertsApi.API_URL.replace(
            "/api/pv1/device/lastmeasurement", "/gateway/put"
        ),
    )
    sensors = sorted({packet.device_id for packet in messages()})
    entry = hub_entry(*[(device_id, MODELS[device_id[:2]]) for device_id in sensors])
    entry.add_to_hass(hass)
    port = free_port()
    settings = GatewaySettings(
        gateway_id=GATEWAY,
        host="127.0.0.1",
        server="www.data199.com",
        proxy_host="127.0.0.1",
        proxy_port=port,
        forward=True,
        original=ProxySetting(enabled=False, host="192.168.1.1", port=8080),
    )
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(settings.as_data()),
            subentry_type=SUBENTRY_GATEWAY,
            title="Gateway 80000001",
            unique_id=GATEWAY,
        ),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for upload in UPLOADS:
        status, reply = await replay(port, upload)
        assert status == 200
        assert len(reply) == 24
    await hass.async_block_till_done()

    # The mock cloud keeps the last 50
    forwarded = list(mock_api.state.gateway_uploads)
    assert len(forwarded) == 50
    assert [u["body"] for u in forwarded] == [u["body"] for u in UPLOADS[-50:]]
    assert [u["identify"] for u in forwarded] == [
        u["headers"]["HTTP_IDENTIFY"] for u in UPLOADS[-50:]
    ]
    last = {packet.device_id: packet for packet in messages()}
    checked = 0
    for device_id, packet in last.items():
        for key in ("t1", "t2", "h", "h2"):
            if key in packet.measurement:
                state = hass.states.get(entity_id_for(hass, f"{device_id}{key}"))
                assert state.state == str(packet.measurement[key]), (device_id, key)
                checked += 1
    assert checked == 31  # the rain gauge's t1 too
