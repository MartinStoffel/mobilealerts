"""Tests for the mock API server used in manual testing (tests/mock_api_server.py)."""

import pytest

from tests.mock_api_server import MockAPIServer

API_PATH = "/api/pv1/device/lastmeasurement"
THERMO_HYGRO = "090005AC99E2"  # t1, t2, h
THERMOMETER = "090005AC99E1"  # t1 only
WATER = "107EEEB46F02"  # t2 is a water flag and must never drift


@pytest.fixture
async def client(aiohttp_client, socket_enabled):
    """Return a test client for a fresh mock server."""
    server = MockAPIServer(timeout_delay=0)
    return await aiohttp_client(server.app)


async def _poll(client, *device_ids):
    response = await client.post(API_PATH, json={"deviceids": ",".join(device_ids)})
    return response.status, await response.json()


async def test_response_has_device_level_fields(client):
    """Devices carry lastseen/lowbattery like the real API."""
    status, body = await _poll(client, THERMO_HYGRO, THERMOMETER)

    assert status == 200
    assert body["success"] is True
    assert [d["deviceid"] for d in body["devices"]] == [THERMO_HYGRO, THERMOMETER]
    device = body["devices"][0]
    assert device["lastseen"] == device["measurement"]["c"]
    assert device["lowbattery"] is False
    assert device["measurement"]["lb"] is False
    assert device["measurement"]["ts"] < device["measurement"]["c"]


async def test_values_change_between_polls(client):
    """t1 and h drift so a frozen entity is visible; t2 flags never drift."""
    _, first = await _poll(client, THERMO_HYGRO, WATER)
    _, second = await _poll(client, THERMO_HYGRO, WATER)

    before, after = (
        first["devices"][0]["measurement"],
        second["devices"][0]["measurement"],
    )
    assert after["t1"] != before["t1"]
    assert after["h"] != before["h"]
    assert after["idx"] > before["idx"]
    assert first["devices"][1]["measurement"]["t2"] == 1
    assert second["devices"][1]["measurement"]["t2"] == 1


async def test_unknown_device_is_omitted(client):
    """Unknown ids are left out of the response."""
    _, body = await _poll(client, "FFFFFFFFFFFF", THERMOMETER)

    assert [d["deviceid"] for d in body["devices"]] == [THERMOMETER]


@pytest.mark.parametrize(
    ("mode", "expected_status"),
    [("http400", 400), ("http500", 500), ("http429", 429), ("success_false", 200)],
)
async def test_fault_modes(client, mode, expected_status):
    """Fault modes produce the matching API failure, and "ok" recovers."""
    response = await client.post("/control", json={"mode": mode})
    assert response.status == 200
    assert (await response.json())["mode"] == mode

    response = await client.post(API_PATH, json={"deviceids": THERMOMETER})
    assert response.status == expected_status
    if mode == "success_false":
        body = await response.json()
        assert body["success"] is False
        assert body["errorcode"] == 99

    await client.post("/control", json={"mode": "ok"})
    status, body = await _poll(client, THERMOMETER)
    assert status == 200
    assert body["success"] is True


async def test_timeout_mode_still_answers(client):
    """Timeout mode delays (0 s here) and then answers normally."""
    await client.post("/control", json={"mode": "timeout"})

    status, body = await _poll(client, THERMOMETER)

    assert status == 200
    assert len(body["devices"]) == 1


async def test_unknown_mode_is_rejected(client):
    """Invalid control values return 400 and change nothing."""
    response = await client.post("/control", json={"mode": "broken"})

    assert response.status == 400
    assert (await response.json())["mode"] == "ok"


async def test_drop_and_restore_device(client):
    """A dropped device is missing from responses until restored."""
    await client.post("/control", json={"drop": THERMO_HYGRO.lower()})
    _, body = await _poll(client, THERMO_HYGRO, THERMOMETER)
    assert [d["deviceid"] for d in body["devices"]] == [THERMOMETER]

    await client.post("/control", json={"restore": THERMO_HYGRO})
    _, body = await _poll(client, THERMO_HYGRO, THERMOMETER)
    assert [d["deviceid"] for d in body["devices"]] == [THERMO_HYGRO, THERMOMETER]


async def test_drop_unknown_device_is_rejected(client):
    """Only known test devices can be dropped."""
    response = await client.post("/control", json={"drop": "FFFFFFFFFFFF"})

    assert response.status == 400


async def test_low_battery_toggle(client):
    """Low battery is reported at device level and in the measurement."""
    await client.post("/control", json={"low_battery": THERMOMETER})
    _, body = await _poll(client, THERMOMETER)
    assert body["devices"][0]["lowbattery"] is True
    assert body["devices"][0]["measurement"]["lb"] is True

    await client.post("/control", json={"battery_ok": THERMOMETER})
    _, body = await _poll(client, THERMOMETER)
    assert body["devices"][0]["lowbattery"] is False


async def test_request_log(client):
    """Every API call is logged with its device ids and mode, and can be cleared."""
    await _poll(client, THERMO_HYGRO, THERMOMETER)
    await client.post("/control", json={"mode": "http500"})
    await _poll(client, THERMOMETER)

    response = await client.get("/requests")
    log = (await response.json())["requests"]
    assert [entry["deviceids"] for entry in log] == [
        [THERMO_HYGRO, THERMOMETER],
        [THERMOMETER],
    ]
    assert [entry["mode"] for entry in log] == ["ok", "http500"]

    response = await client.post("/control", json={"clear_requests": True})
    assert (await response.json())["logged_requests"] == 0
    response = await client.get("/requests")
    assert (await response.json())["requests"] == []


async def test_reset(client):
    """Reset restores all defaults."""
    await client.post(
        "/control",
        json={"mode": "http429", "drop": THERMOMETER, "low_battery": THERMO_HYGRO},
    )

    response = await client.post("/control", json={"reset": True})

    assert await response.json() == {
        "mode": "ok",
        "dropped": [],
        "low_battery": [],
        "poll_count": 0,
        "logged_requests": 0,
    }
