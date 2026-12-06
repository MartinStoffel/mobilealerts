"""Tests for the gateway proxy server (local/proxy.py).

Gateways are played by tests/mock_gateway.py (raw HTTP as the gateway sends
it, through its proxy); the cloud by tests/mock_api_server.py.
"""

import asyncio
import json
import logging
import socket
import time
from collections.abc import AsyncIterator
from datetime import timedelta

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.local import proxy as proxy_module
from custom_components.mobile_alerts.local.proxy import (
    MAX_REFUSED,
    PROXY_SERVERS,
    STOP_DELAY,
    GatewayRoute,
    ProxyServer,
    async_get_proxy_server,
    local_reply,
)
from tests.mock_gateway import (
    MockGateways,
    build_config,
    http_put,
    type09_block,
)
from tests.test_anonymise_capture import load_anonymiser

GW = "0A1B2C3D4E01"
OTHER_GW = "0A1B2C3D4E02"
SENSOR = "090005AC99E2"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def cloud_url() -> str:
    """The mock API's /gateway/put (the mock_api fixture set API_URL)."""
    return MobileAlertsApi.API_URL.replace(
        "/api/pv1/device/lastmeasurement", "/gateway/put"
    )


class Uploads(list):
    """Collects (code, body) of the uploads a route gets."""

    def __call__(self, code: str, body: bytes) -> None:
        self.append((code, body))


def route(
    uploads: Uploads | None = None,
    *,
    gateway_id: str = GW,
    forward_url: str | None = None,
    upstream_proxy: str | None = None,
) -> GatewayRoute:
    return GatewayRoute(
        gateway_id=gateway_id,
        forward_url=forward_url,
        upstream_proxy=upstream_proxy,
        on_upload=uploads if uploads is not None else Uploads(),
    )


async def put(
    server: ProxyServer,
    body: bytes = b"",
    *,
    code: str = "C0",
    gateway_id: str = GW,
) -> tuple[int, bytes]:
    """Upload as the gateway does: to its data server, through the proxy."""
    return await http_put(
        ("127.0.0.1", server.port),
        "www.data199.com",
        f"80{gateway_id[6:]}:{gateway_id}:{code}",
        body,
    )


def block(tx_counter: int = 1, received_at: int | None = None) -> bytes:
    return type09_block(
        SENSOR, received_at or int(time.time()), tx_counter, 21.5, 16.0, 55
    )


@pytest.fixture
async def server(
    hass: HomeAssistant, socket_enabled: None
) -> AsyncIterator[ProxyServer]:
    server = await async_get_proxy_server(hass, free_port())
    yield server
    await server.async_stop()


async def test_local_reply(server: ProxyServer) -> None:
    """Forwarding off: the upload is confirmed here, with the time in it."""
    uploads = Uploads()
    server.async_add_gateway(route(uploads))
    body = block()  # once: block() takes the current second

    status, reply = await put(server, body)

    assert status == 200
    assert len(reply) == 24
    assert int.from_bytes(reply[:4], "big") == 1
    assert abs(int.from_bytes(reply[8:12], "big") - time.time()) < 5
    assert uploads == [("C0", body)]


def test_local_reply_is_the_clouds() -> None:
    """The cloud's answer to a real gateway (December 2026), another time."""
    now = 1_765_000_000

    assert local_reply(now) == bytes.fromhex(
        f"00000001 00000000 {now:08X} 00000001 1761D480 00000001"
    )


async def test_forward_relays_cloud_answer(server: ProxyServer, mock_api) -> None:
    """Forwarding on: the gateway gets the cloud's answer, unchanged.

    The request named www.data199.com; it went to the configured address
    (tests can't reach the internet), with the gateway's own headers.
    """
    uploads = Uploads()
    server.async_add_gateway(route(uploads, forward_url=cloud_url()))
    body = block() + block(2)

    status, reply = await put(server, body)

    assert status == 200
    assert int.from_bytes(reply[:4], "big") == 420  # the mock cloud's format
    (upload,) = mock_api.state.gateway_uploads
    assert upload["identify"] == f"803D4E01:{GW}:C0"
    assert upload["content_type"] == "application/octet-stream"
    assert upload["user_agent"] is None
    assert upload["host"] == cloud_url().split("/")[2]  # not the gateway's Host
    assert upload["body"] == body.hex().upper()
    assert uploads == [("C0", body)]


async def test_cloud_error_is_relayed(
    server: ProxyServer, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """The cloud refuses: so does the proxy; the values are used anyway.

    Warned about once, and told when it works again.
    """
    mock_api.state.gateway = "http500"
    uploads = Uploads()
    server.async_add_gateway(route(uploads, forward_url=cloud_url()))

    assert (await put(server, block()))[0] == 500
    assert (await put(server, block()))[0] == 500

    assert len(uploads) == 2
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "answered gateway" in r.message
    ]
    assert len(warnings) == 1
    assert f"{cloud_url()} answered gateway {GW} with HTTP 500" in warnings[0].message
    mock_api.state.gateway = "ok"
    assert (await put(server, block()))[0] == 200
    assert "works again" in caplog.text


async def test_cloud_unreachable(
    server: ProxyServer, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """No cloud: HTTP 502, no confirmation; logged once, and when it works again."""
    dead = f"http://127.0.0.1:{free_port()}/gateway/put"
    server.async_add_gateway(route(forward_url=dead))

    assert (await put(server, block()))[0] == 502
    assert (await put(server, block()))[0] == 502
    failures = [r for r in caplog.records if "Couldn't pass the data" in r.message]
    assert len(failures) == 1
    assert failures[0].levelno == logging.WARNING

    server.async_add_gateway(route(forward_url=cloud_url()))
    assert (await put(server, block()))[0] == 200
    assert "works again" in caplog.text


async def test_cloud_too_slow(
    server: ProxyServer, mock_api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cloud doesn't answer in time: HTTP 502."""
    monkeypatch.setattr(proxy_module, "FORWARD_TIMEOUT", 0.1)
    mock_api.timeout_delay = 1
    mock_api.state.gateway = "timeout"
    server.async_add_gateway(route(forward_url=cloud_url()))

    assert (await put(server, block()))[0] == 502


async def test_forward_through_original_proxy(server: ProxyServer, mock_api) -> None:
    """A gateway that had an HTTP proxy: forwarding goes through it."""
    upstream = cloud_url().removesuffix("/gateway/put")
    server.async_add_gateway(
        route(forward_url="http://cloud.invalid/gateway/put", upstream_proxy=upstream)
    )

    status, reply = await put(server, block())

    assert status == 200
    assert int.from_bytes(reply[:4], "big") == 420
    assert len(mock_api.state.gateway_uploads) == 1


async def test_unknown_gateway_refused(
    server: ProxyServer, caplog: pytest.LogCaptureFixture
) -> None:
    """A gateway not set up here gets HTTP 403; warned about once."""
    uploads = Uploads()
    server.async_add_gateway(route(uploads))

    assert (await put(server, block(), gateway_id=OTHER_GW))[0] == 403
    assert (await put(server, block(), gateway_id=OTHER_GW))[0] == 403

    assert uploads == []
    assert caplog.text.count(f"Refusing data of gateway {OTHER_GW}") == 1


def warnings(caplog: pytest.LogCaptureFixture, text: str) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and text in record.getMessage()
    ]


async def test_unknown_gateways_warned_rarely(
    server: ProxyServer,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anyone on the network can send in any gateway's name.

    One warning per WARN_INTERVAL (the rest at debug level), and only the
    last MAX_REFUSED gateway IDs are remembered.
    """
    for number in range(MAX_REFUSED + 5):
        gateway_id = f"0A1B2C3D{number:04X}"
        assert (await put(server, block(), gateway_id=gateway_id))[0] == 403

    assert len(warnings(caplog, "Refusing data of gateway")) == 1
    assert len(server._refused) == MAX_REFUSED
    monkeypatch.setattr(proxy_module, "WARN_INTERVAL", 0)
    assert (await put(server, block(), gateway_id=OTHER_GW))[0] == 403
    assert warnings(caplog, "Refusing data of gateway")[1].endswith(
        f"({MAX_REFUSED + 4} more like this since the last warning, at debug level)"
    )
    assert (await put(server, block(), gateway_id="0A1B2C3D4E03"))[0] == 403
    assert warnings(caplog, "Refusing data of gateway")[2].endswith("Add gateway)")


async def test_unexpected_requests_warned_rarely(
    server: ProxyServer, caplog: pytest.LogCaptureFixture
) -> None:
    """Requests that aren't uploads (e.g. a port scan): one warning."""
    async with aiohttp.ClientSession() as session:
        for _ in range(3):
            async with session.get(f"http://127.0.0.1:{server.port}/") as response:
                assert response.status == 400

    assert len(warnings(caplog, "Unexpected GET request")) == 1


async def test_gateway_id_any_case(server: ProxyServer) -> None:
    """The gateway ID in the header may be lower case."""
    uploads = Uploads()
    server.async_add_gateway(route(uploads))

    assert (await put(server, block(), gateway_id=GW.lower()))[0] == 200
    assert len(uploads) == 1


@pytest.mark.parametrize(
    ("method", "headers"),
    [
        ("GET", {"HTTP_IDENTIFY": f"803D4E01:{GW}:C0"}),
        ("PUT", {}),
        ("PUT", {"HTTP_IDENTIFY": GW}),
        ("PUT", {"HTTP_IDENTIFY": f"803D4E01:{GW}0:C0"}),  # not a gateway ID
        ("PUT", {"HTTP_IDENTIFY": "803D4E01:0A1B2C3D4E0G:C0"}),
        ("PUT", {"HTTP_IDENTIFY": f"803D4E01:{'0' * 4000}:C0"}),
    ],
)
async def test_not_a_gateway_upload(
    server: ProxyServer, method: str, headers: dict[str, str]
) -> None:
    """Other requests: HTTP 400, nothing handled."""
    uploads = Uploads()
    server.async_add_gateway(route(uploads))

    async with (
        aiohttp.ClientSession() as session,
        session.request(
            method, f"http://127.0.0.1:{server.port}/gateway/put", headers=headers
        ) as response,
    ):
        assert response.status == 400
    assert uploads == []


async def test_handler_error_still_confirms(
    server: ProxyServer, caplog: pytest.LogCaptureFixture
) -> None:
    """An error handling the values doesn't cost the gateway its answer."""

    def broken(code: str, body: bytes) -> None:
        raise RuntimeError("boom")

    server.async_add_gateway(
        GatewayRoute(
            gateway_id=GW, forward_url=None, upstream_proxy=None, on_upload=broken
        )
    )

    status, reply = await put(server, block())

    assert status == 200
    assert len(reply) == 24
    assert "Error handling an upload of gateway" in caplog.text


async def test_gateway_resends_until_confirmed(server: ProxyServer, mock_api) -> None:
    """Data the cloud didn't confirm comes again with the next upload."""
    lan = MockGateways.with_gateways(
        build_config(GW, use_proxy=True, proxy_host="127.0.0.1", proxy_port=server.port)
    )
    uploads = Uploads()
    server.async_add_gateway(route(uploads, forward_url=cloud_url()))
    first, second = block(1), block(2)

    mock_api.state.gateway = "http500"
    assert not await lan.upload(GW, first)
    mock_api.state.gateway = "ok"
    assert await lan.upload(GW, second)

    assert [body for _, body in uploads] == [first, first + second]
    assert [u["bytes"] for u in mock_api.state.gateway_uploads] == [64, 128]
    assert lan.gateway(GW).pending == b""
    lan.stop()


# --- One server per port ---------------------------------------------------


async def test_one_server_per_port(hass: HomeAssistant, server: ProxyServer) -> None:
    """Asking again for the port gives the running server."""
    assert await async_get_proxy_server(hass, server.port) is server


async def test_stops_after_last_gateway(
    hass: HomeAssistant, server: ProxyServer
) -> None:
    """Without gateways the server stops after STOP_DELAY, not at once."""
    remove = server.async_add_gateway(route())
    remove()
    assert (await put(server, block()))[0] == 403  # still listening

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=STOP_DELAY + 1))
    await hass.async_block_till_done()

    assert (await put(server, block()))[0] == 0  # nobody listens
    assert server.port not in hass.data["mobile_alerts"][PROXY_SERVERS]


async def test_new_gateway_keeps_server(
    hass: HomeAssistant, server: ProxyServer
) -> None:
    """A gateway added within STOP_DELAY (a reload) keeps the server running."""
    server.async_add_gateway(route())()
    server.async_add_gateway(route())

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=STOP_DELAY + 1))
    await hass.async_block_till_done()

    assert (await put(server, block()))[0] == 200


async def test_delay_counts_from_last_removal(
    hass: HomeAssistant, server: ProxyServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway removed again later gets the full delay, not the first one's."""
    server.async_add_gateway(route())()  # stop due in STOP_DELAY
    remove = server.async_add_gateway(route())
    monkeypatch.setattr(proxy_module, "STOP_DELAY", 60.0)
    remove()  # stop due in 60 s

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=STOP_DELAY + 1))
    await hass.async_block_till_done()

    assert (await put(server, block()))[0] == 403  # still listening


async def test_old_remover_keeps_new_route(server: ProxyServer) -> None:
    """Removing a replaced route doesn't remove the gateway's new one."""
    old_remove = server.async_add_gateway(route())
    new_uploads = Uploads()
    server.async_add_gateway(route(new_uploads))

    old_remove()

    assert (await put(server, block()))[0] == 200
    assert len(new_uploads) == 1


async def test_port_in_use(hass: HomeAssistant, socket_enabled: None) -> None:
    """A port in use: OSError, and a later attempt starts afresh."""
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        port = sock.getsockname()[1]
        with pytest.raises(OSError):
            await async_get_proxy_server(hass, port)
        assert port not in hass.data["mobile_alerts"][PROXY_SERVERS]

    server = await async_get_proxy_server(hass, port)
    await server.async_stop()


async def test_started_once_when_asked_together(
    hass: HomeAssistant, socket_enabled: None
) -> None:
    """Two callers at the same time share one server."""
    port = free_port()
    first = hass.async_create_task(async_get_proxy_server(hass, port))
    second = hass.async_create_task(async_get_proxy_server(hass, port))

    assert await first is await second
    await (await first).async_stop()


async def test_cancelled_start_leaves_nothing_behind(
    hass: HomeAssistant, socket_enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelled while starting (e.g. the dialog was closed): port free again.

    A caller waiting for that start then starts the server itself.
    """
    port = free_port()
    listening = asyncio.Event()
    start = aiohttp.web.TCPSite.start

    async def start_and_hang(site: aiohttp.web.TCPSite) -> None:
        await start(site)
        listening.set()
        await asyncio.Event().wait()  # cancelled here, with the port bound

    monkeypatch.setattr(aiohttp.web.TCPSite, "start", start_and_hang)
    first = hass.async_create_task(async_get_proxy_server(hass, port))
    await listening.wait()
    waiting = hass.async_create_task(async_get_proxy_server(hass, port))
    await asyncio.sleep(0)
    monkeypatch.setattr(aiohttp.web.TCPSite, "start", start)

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    async with asyncio.timeout(5):
        server = await waiting

    assert hass.data["mobile_alerts"][PROXY_SERVERS][port] is server
    assert server.port == port
    await server.async_stop()


# --- Capture -----------------------------------------------------------------

CAPTURE_LOGGER = "custom_components.mobile_alerts.capture"


def captured(caplog: pytest.LogCaptureFixture) -> list[dict]:
    """The capture lines logged: one JSON object per upload."""
    lines = []
    for record in caplog.records:
        if record.name == CAPTURE_LOGGER:
            prefix, _, text = record.getMessage().partition(" ")
            assert prefix == "Upload"
            assert record.levelno == logging.DEBUG
            lines.append(json.loads(text))
    return lines


async def test_capture_forwarded(
    server: ProxyServer, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """Debug logging on: the upload and the cloud's answer, as one JSON line."""
    caplog.set_level(logging.DEBUG, logger=CAPTURE_LOGGER)
    server.async_add_gateway(route(forward_url=cloud_url()))
    body = block() + block(2)

    status, reply = await put(server, body)

    assert captured(caplog) == [
        {
            "gateway": GW,
            "code": "C0",
            "headers": {
                "Host": "www.data199.com",
                "HTTP_IDENTIFY": f"803D4E01:{GW}:C0",
                "Content-Type": "application/octet-stream",
                "Content-Length": "128",
                "Connection": "close",
            },
            "body": body.hex().upper(),
            "status": status,
            "reply": reply.hex().upper(),
            "answered_by": "data_server",
        }
    ]
    assert status == 200
    assert len(reply) == 24


async def test_capture_cloud_error(
    server: ProxyServer, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """The cloud's error answer is captured as it came."""
    caplog.set_level(logging.DEBUG, logger=CAPTURE_LOGGER)
    mock_api.state.gateway = "http500"
    server.async_add_gateway(route(forward_url=cloud_url()))

    status, reply = await put(server, block())

    (line,) = captured(caplog)
    assert (line["status"], line["answered_by"]) == (500, "data_server")
    assert line["reply"] == reply.hex().upper()
    assert status == 500


async def test_capture_local_reply(
    server: ProxyServer, caplog: pytest.LogCaptureFixture
) -> None:
    """Forwarding off: Home Assistant's own confirmation is captured."""
    caplog.set_level(logging.DEBUG, logger=CAPTURE_LOGGER)
    server.async_add_gateway(route())

    _, reply = await put(server, block(), code="00")

    (line,) = captured(caplog)
    assert line["code"] == "00"
    assert (line["status"], line["answered_by"]) == (200, "home_assistant")
    assert line["reply"] == reply.hex().upper()
    assert len(reply) == 24


async def test_capture_cloud_unreachable(
    server: ProxyServer, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """No cloud: captured with HTTP 502 and no answer."""
    caplog.set_level(logging.DEBUG, logger=CAPTURE_LOGGER)
    server.async_add_gateway(
        route(forward_url=f"http://127.0.0.1:{free_port()}/gateway/put")
    )

    await put(server, block())

    (line,) = captured(caplog)
    assert (line["status"], line["reply"], line["answered_by"]) == (502, "", "nobody")


async def test_no_capture_without_debug_logging(
    server: ProxyServer,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Debug logging off: nothing is captured, not even converted to hex."""
    caplog.set_level(logging.INFO, logger=CAPTURE_LOGGER)
    monkeypatch.setattr(proxy_module, "_log_capture", None)  # not called
    server.async_add_gateway(route())

    assert (await put(server, block()))[0] == 200

    assert captured(caplog) == []


async def test_capture_feeds_anonymiser(
    server: ProxyServer, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """A captured upload, written as Home Assistant logs it, is read by the script."""
    caplog.set_level(logging.DEBUG, logger=CAPTURE_LOGGER)
    server.async_add_gateway(route(forward_url=cloud_url()))
    await put(server, block())
    log = [
        logging.Formatter(
            "%(asctime)s.%(msecs)03d %(levelname)s (%(threadName)s) [%(name)s] "
            "%(message)s"
        ).format(record)
        for record in caplog.records
    ]

    uploads, _, skipped = load_anonymiser().anonymise(log)

    assert skipped == 0
    (upload,) = uploads
    assert upload["gateway"] == "00CAFE000001"
    assert upload["answered_by"] == "data_server"
    assert GW not in json.dumps(upload)
    assert SENSOR not in json.dumps(upload)
