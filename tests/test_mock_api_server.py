"""Tests for the mock API server used in manual testing (tests/mock_api_server.py)."""

import pytest

from custom_components.mobile_alerts.web_viewer import (
    BROWSER_HEADERS,
    UnknownPhoneIdError,
    parse_sensor_list,
)
from tests.mock_api_server import (
    STALE_AGE_SECONDS,
    VIEWER_PHONE_ID,
    VIEWER_SENSORS,
    MockAPIServer,
)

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
        json={
            "mode": "http429",
            "drop": THERMOMETER,
            "low_battery": THERMO_HYGRO,
            "gateway": "http500",
            "web_busy_after": 3,
        },
    )
    await client.put("/gateway/put", data=b"x")

    response = await client.post("/control", json={"reset": True})

    assert await response.json() == {
        "mode": "ok",
        "dropped": [],
        "low_battery": [],
        "stale": [],
        "poll_count": 0,
        "web": "ok",
        "web_busy_after": None,
        "gateway": "ok",
        "logged_gateway_uploads": 0,
        "logged_requests": 0,
        "logged_web_requests": 0,
    }


async def test_stale_device(client):
    """A stale device's reading is 3 days old; fresh undoes it."""
    await client.post("/control", json={"stale": THERMOMETER})
    _, body = await _poll(client, THERMOMETER, THERMO_HYGRO)
    stale, fresh = body["devices"]
    assert fresh["lastseen"] - stale["lastseen"] == STALE_AGE_SECONDS
    assert stale["measurement"]["c"] == stale["lastseen"]

    await client.post("/control", json={"fresh": THERMOMETER})
    _, body = await _poll(client, THERMOMETER, THERMO_HYGRO)
    assert body["devices"][0]["lastseen"] == body["devices"][1]["lastseen"]


# ---------------------------------------------------------------------------
# Web viewer
# ---------------------------------------------------------------------------


async def _viewer(client, phone_id=None, headers=BROWSER_HEADERS):
    if phone_id is None:
        response = await client.get("/", headers=headers)
    else:
        response = await client.post("/", data={"phoneid": phone_id}, headers=headers)
    return response.status, await response.text()


async def test_viewer_lists_the_phone_sensors(client):
    """The known phone ID gets its sensors, readable by the integration's parser."""
    status, page = await _viewer(client, VIEWER_PHONE_ID)

    assert status == 200
    sensors = parse_sensor_list(page)
    assert {sensor.device_id: sensor.name for sensor in sensors} == VIEWER_SENSORS
    assert "Büro &amp; Werkstatt" in page  # escaped like a real page


async def test_viewer_start_page_for_unknown_phone_id(client):
    """Start page and unknown phone ID: the phone ID form."""
    for phone_id in (None, "999"):
        status, page = await _viewer(client, phone_id)
        assert status == 200
        with pytest.raises(UnknownPhoneIdError):
            parse_sensor_list(page)


async def test_viewer_refuses_non_browsers(client):
    """Like the real site: 403 without a browser User-Agent."""
    for phone_id in (None, VIEWER_PHONE_ID):
        status, _ = await _viewer(client, phone_id, headers={"User-Agent": "curl/8"})
        assert status == 403


@pytest.mark.parametrize(
    ("web", "status"),
    [("blocked", 403), ("busy", 429), ("down", 503), ("changed", 200)],
)
async def test_viewer_faults(client, web, status):
    """The web control breaks the viewer; a changed page has neither list nor form."""
    await client.post("/control", json={"web": web})

    got, page = await _viewer(client, VIEWER_PHONE_ID)

    assert got == status
    if web == "changed":
        assert "MeasurementDetails" not in page
        assert 'name="phoneid"' not in page


async def test_viewer_request_log(client):
    """Viewer requests are logged apart from API requests, and cleared with them."""
    await _viewer(client)
    await _viewer(client, VIEWER_PHONE_ID, headers={"User-Agent": "curl/8"})

    log = (await (await client.get("/requests")).json())["web_requests"]
    assert [(entry["method"], entry["browser"]) for entry in log] == [
        ("GET", True),
        ("POST", False),
    ]

    await client.post("/control", json={"clear_requests": True})
    assert (await (await client.get("/requests")).json())["web_requests"] == []


async def test_viewer_busy_after(client):
    """web_busy_after answers that many requests, then 429 with Retry-After."""
    response = await client.post("/control", json={"web_busy_after": 2})
    assert (await response.json())["web_busy_after"] == 2

    statuses = []
    for _ in range(4):
        response = await client.get("/", headers=BROWSER_HEADERS)
        statuses.append((response.status, response.headers.get("Retry-After")))

    assert statuses == [(200, None), (200, None), (429, "60"), (429, "60")]
    state = await (await client.get("/control")).json()
    assert (state["web"], state["web_busy_after"]) == ("busy", None)


@pytest.mark.parametrize("count", [-1, "2", 1.5, True, None])
async def test_viewer_busy_after_refused(client, count):
    """web_busy_after is a number of requests, 0 or more."""
    response = await client.post("/control", json={"web_busy_after": count})

    assert response.status == 400
    assert (await response.json())["web_busy_after"] is None


async def test_unknown_web_mode(client):
    """An unknown web mode is refused."""
    response = await client.post("/control", json={"web": "sideways"})

    assert response.status == 400
    assert (await response.json())["web"] == "ok"


async def test_gateway_upload(client):
    """An upload is logged and confirmed in the cloud's format (not ours)."""
    response = await client.put(
        "/gateway/put",
        data=bytes(64),
        headers={
            "HTTP_IDENTIFY": "80123456:0A1B2C123456:C0",
            "Content-Type": "application/octet-stream",
        },
    )

    assert response.status == 200
    body = await response.read()
    assert len(body) == 24
    assert int.from_bytes(body[:4], "big") == 420
    log = (await (await client.get("/requests")).json())["gateway_uploads"]
    assert [(u["identify"], u["bytes"], u["mode"]) for u in log] == [
        ("80123456:0A1B2C123456:C0", 64, "ok")
    ]
    assert log[0]["content_type"] == "application/octet-stream"


async def test_gateway_upload_fails(client):
    """Control "gateway": "http500" refuses uploads; unknown modes are errors."""
    response = await client.post("/control", json={"gateway": "http500"})
    assert (await response.json())["gateway"] == "http500"

    assert (await client.put("/gateway/put", data=b"")).status == 500

    response = await client.post("/control", json={"gateway": "broken"})
    assert response.status == 400
    assert (await response.json())["gateway"] == "http500"
