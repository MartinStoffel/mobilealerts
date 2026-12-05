"""Tests for scripts/anonymise_capture.py: captured uploads with invented IDs.

The "real" IDs here are invented too, like every ID in the tests.
"""

import dataclasses
import importlib.util
import json
import struct
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from custom_components.mobile_alerts.local.decoder import (
    PacketError,
    decode_block,
    decode_upload,
)
from tests.mock_gateway import (
    boot_message,
    sensor_block,
    temperature_word,
    type09_block,
)

SCRIPT = Path(__file__).parent.parent / "scripts" / "anonymise_capture.py"

GATEWAY = "0A1B2C3D4E01"
SENSOR = "090005AC99E2"  # type 09
OTHER = "0300A1B2C3D4"  # type 03
UNHEARD = "0B0000000003"  # the cloud knows it, the gateway doesn't
T = 1_765_000_000
REPLY = "000001A4000000006933B1C0000000001761D4800000000F"


def load_anonymiser() -> ModuleType:
    spec = importlib.util.spec_from_file_location("anonymise_capture", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def type03_block(device_id: str, received_at: int, tx_counter: int) -> bytes:
    return sensor_block(
        device_id,
        received_at,
        struct.pack(">HHH", tx_counter, temperature_word(20.5), 45),
    )


def capture_line(
    code: str,
    body: bytes,
    *,
    status: int = 200,
    reply: str = REPLY,
    answered_by: str = "data_server",
    headers: dict[str, str] | None = None,
) -> str:
    """A capture line as Home Assistant's log has it."""
    capture = {
        "gateway": GATEWAY,
        "code": code,
        "headers": {
            "Host": "www.data199.com",
            "HTTP_IDENTIFY": f"80{GATEWAY[6:]}:{GATEWAY}:{code}",
            "Content-Type": "application/octet-stream",
            **(headers or {}),
        },
        "body": body.hex().upper(),
        "status": status,
        "reply": reply,
        "answered_by": answered_by,
    }
    return (
        "2026-12-05 21:31:06.068 DEBUG (MainThread) "
        f"[custom_components.mobile_alerts.capture] Upload {json.dumps(capture)}\n"
    )


def cloud_line(device_id: str, measurement: object) -> str:
    """A cloud reading as Home Assistant's log has it (api.py, debug)."""
    return (
        "2026-12-05 21:32:00.000 DEBUG (MainThread) "
        f"[custom_components.mobile_alerts.api] Device {device_id}: "
        f"measurement={measurement}\n"
    )


FIRST = type09_block(SENSOR, T, 7, 21.5, 16.0, 55) + type03_block(OTHER, T + 5, 3)
SECOND = type09_block(SENSOR, T + 210, 8, 21.7, 16.0, 54)
LOG = [
    "2026-12-05 21:30:00.000 INFO (MainThread) [homeassistant.setup] Setting up http\n",
    capture_line("00", boot_message(GATEWAY, T), answered_by="home_assistant"),
    capture_line("C0", FIRST),
    (
        "2026-12-05 21:31:07.000 DEBUG (MainThread) [custom_components.mobile_alerts"
        f".local.proxy] Gateway {GATEWAY} (192.168.1.50): code C0, 128 bytes\n"
    ),
    capture_line("C0", SECOND, status=500, reply="", headers={"X-Id": GATEWAY.lower()}),
]


def without_id(packet):
    return dataclasses.replace(packet, device_id="", raw=b"")


def test_ids_replaced_values_kept() -> None:
    """Every ID is invented, the same one each time; the values stay."""
    uploads, anonymiser, skipped = load_anonymiser().anonymise(LOG)

    assert skipped == 0
    assert [u["code"] for u in uploads] == ["00", "C0", "C0"]
    assert {u["gateway"] for u in uploads} == {"00CAFE000001"}
    assert uploads[1]["headers"]["HTTP_IDENTIFY"] == "80000001:00CAFE000001:C0"
    assert uploads[2]["headers"]["X-Id"] == "00CAFE000001"
    assert bytes.fromhex(uploads[0]["body"]) == boot_message("00CAFE000001", T)
    first = decode_upload(bytes.fromhex(uploads[1]["body"]))
    second = decode_upload(bytes.fromhex(uploads[2]["body"]))
    # The sensor type (first byte) stays; checksums are right
    assert [p.device_id for p in first + second] == [
        "09CAFE000001",
        "03CAFE000002",
        "09CAFE000001",
    ]
    originals = decode_upload(FIRST) + decode_upload(SECOND)
    assert [without_id(p) for p in first + second] == [without_id(p) for p in originals]
    assert [(u["status"], u["reply"], u["answered_by"]) for u in uploads] == [
        (200, REPLY, "home_assistant"),
        (200, REPLY, "data_server"),
        (500, "", "data_server"),
    ]
    assert anonymiser.real_ids_in(json.dumps(uploads)) == 0
    text = json.dumps(uploads).upper()
    for real in (GATEWAY, SENSOR, OTHER, f"80{GATEWAY[6:]}"):
        assert real not in text


def test_wrong_checksum_stays_wrong() -> None:
    """A block that was broken stays broken (as the gateway sent it)."""
    broken = bytearray(type03_block(OTHER, T, 1))
    broken[63] ^= 0x01
    good = type09_block(SENSOR, T, 2, 20.0, 15.0, 50)

    (upload,), _, _ = load_anonymiser().anonymise(
        [capture_line("C0", bytes(broken) + good)]
    )

    body = bytes.fromhex(upload["body"])
    with pytest.raises(PacketError, match="checksum"):
        decode_block(body[:64])
    assert decode_block(body[64:]).device_id == "09CAFE000002"


@pytest.mark.parametrize(
    "line",
    [
        capture_line("C0", FIRST[:100]),  # not 64-byte blocks
        capture_line("C0", FIRST).replace('"body"', '"data"'),
        capture_line("C0", FIRST).replace('"gateway": "', '"gateway": "XYZ'),
        capture_line("C0", FIRST)[:-20] + "\n",  # cut off
    ],
    ids=["not blocks", "no body", "bad gateway", "cut off"],
)
def test_bad_capture_line_skipped(line: str) -> None:
    """A line that can't be read is skipped, the others are written."""
    uploads, _, skipped = load_anonymiser().anonymise(
        [line, capture_line("C0", SECOND)]
    )

    assert skipped == 1
    assert len(uploads) == 1


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    """The script as the user runs it: plain Python, nothing of the repository."""
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_script_writes_anonymised_lines(tmp_path: Path) -> None:
    """The output file gets one line per upload; the summary has no IDs."""
    log = tmp_path / "home-assistant.log"
    log.write_text("".join(LOG), encoding="utf-8")
    output = tmp_path / "capture.jsonl"

    result = run_script(str(log), "-o", str(output))

    assert result.returncode == 0, result.stderr
    lines = output.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["code"] for line in lines] == ["00", "C0", "C0"]
    assert result.stderr.splitlines() == [
        "3 uploads from 1 gateway(s), by code: 00 1, C0 2",
        "2 sensors, types: 03, 09",
        (
            "Answers: home_assistant HTTP 200 x1, data_server HTTP 200 x1, "
            "data_server HTTP 500 x1"
        ),
        "0 cloud readings of sensors the gateway heard",
    ]
    assert result.stdout == ""


def test_script_writes_to_standard_output(tmp_path: Path) -> None:
    log = tmp_path / "home-assistant.log"
    log.write_text("".join(LOG), encoding="utf-8")

    result = run_script(str(log))

    assert result.returncode == 0, result.stderr
    assert len(result.stdout.splitlines()) == 3
    assert GATEWAY not in result.stdout


@pytest.mark.parametrize(
    "line",
    [
        capture_line("C1", b"\x01" + bytes.fromhex(SENSOR)),  # unknown data
        capture_line("C0", SECOND, headers={"X-Serial": f"80{GATEWAY[6:]}"}),
        capture_line("C0", SECOND, headers={"X-Note": OTHER.lower()}),
        cloud_line(SENSOR, {"t1": 21.5, "note": OTHER}),
    ],
    ids=["sensor ID", "gateway serial", "lower case", "cloud reading"],
)
def test_real_id_left_writes_nothing(tmp_path: Path, line: str) -> None:
    """A real ID in data the script doesn't know: nothing is written."""
    log = tmp_path / "home-assistant.log"
    log.write_text("".join(LOG) + line, encoding="utf-8")
    output = tmp_path / "capture.jsonl"

    result = run_script(str(log), "-o", str(output))

    assert result.returncode == 1
    assert "1 real ID(s) would still be in the output" in result.stderr
    assert SENSOR not in result.stderr
    assert GATEWAY[6:] not in result.stderr
    assert not output.exists()
    assert result.stdout == ""


READING = {"idx": 7, "ts": T, "c": T + 30, "lb": False, "t1": 21.5, "h": 55.0}


def test_cloud_readings_get_the_same_ids() -> None:
    """The cloud's readings get the sensors' invented IDs, each once."""
    module = load_anonymiser()
    lines = [
        *LOG,
        cloud_line(SENSOR.lower(), READING),
        cloud_line(SENSOR, READING),  # the same reading again
        cloud_line(SENSOR, {**READING, "idx": 8, "t1": 21.7}),
        cloud_line(OTHER, None),  # no measurement
        cloud_line("0B0000000001", READING),  # not heard by the gateway
        cloud_line("0B0000000002", READING),
        cloud_line("0B0000000002", READING),
    ]
    _, anonymiser, _ = module.anonymise(lines)

    readings, left_out = module.cloud_readings(lines, anonymiser)

    assert readings == [
        {"cloud_device": "09CAFE000001", "measurement": READING},
        {
            "cloud_device": "09CAFE000001",
            "measurement": {**READING, "idx": 8, "t1": 21.7},
        },
    ]
    assert left_out == 2


def test_unreadable_cloud_reading_skipped(capsys: pytest.CaptureFixture) -> None:
    module = load_anonymiser()
    lines = [*LOG, cloud_line(SENSOR, "{'t1': 21.5"), cloud_line(SENSOR, READING)]
    _, anonymiser, _ = module.anonymise(lines)

    readings, left_out = module.cloud_readings(lines, anonymiser)

    assert [r["measurement"] for r in readings] == [READING]
    assert left_out == 0
    assert capsys.readouterr().err == "Skipped a cloud reading that can't be read\n"


def test_script_writes_cloud_readings(tmp_path: Path) -> None:
    """The cloud's readings follow the uploads; the summary counts them."""
    log = tmp_path / "home-assistant.log"
    log.write_text(
        "".join(LOG) + cloud_line(SENSOR, READING) + cloud_line(UNHEARD, READING),
        encoding="utf-8",
    )

    result = run_script(str(log))

    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert records[3:] == [{"cloud_device": "09CAFE000001", "measurement": READING}]
    assert UNHEARD not in result.stdout
    assert result.stderr.splitlines()[3] == (
        "1 cloud readings of sensors the gateway heard, "
        "1 sensor(s) it didn't hear left out"
    )


def test_log_without_captures(tmp_path: Path) -> None:
    log = tmp_path / "home-assistant.log"
    log.write_text(LOG[0], encoding="utf-8")

    result = run_script(str(log))

    assert result.returncode == 1
    assert "No captured uploads in this log" in result.stderr
