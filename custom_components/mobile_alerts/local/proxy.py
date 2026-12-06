"""Receive what Mobile Alerts gateways upload: a small HTTP proxy (3.1).

A gateway set up in Home Assistant uses this server as its HTTP proxy. It
sends its data as ``PUT http://<data server>/gateway/put`` with the header
``HTTP_IDENTIFY: <serial>:<gateway ID>:<code>``; code 00 is the 15-byte
message after a boot, C0 carries 64-byte sensor messages (decoder.py).

For each upload of a gateway set up here:

- the sensor messages go to the hub (``GatewayRoute.on_upload``)
- forwarding on: the upload goes on to the data server from the gateway's
  own settings (never to the address in the request, so this is not an open
  proxy), through the gateway's original HTTP proxy if it had one, and the
  data server's answer goes back to the gateway. If the data server can't be
  reached, the gateway gets an error, no confirmation: it keeps the data and
  sends it again with its next upload.
- forwarding off: the server confirms the upload itself.

Uploads of gateways not set up here are refused.

Capture: with debug logging on, every upload is logged as one line of JSON
on the logger ``custom_components.mobile_alerts.capture``: the gateway's
headers and data and the answer it got. scripts/anonymise_capture.py turns
such a log into test data without the gateway's and the sensors' IDs.

One server per port, shared by the hub and the "Add gateway" dialog
(:func:`async_get_proxy_server`). It stops a few seconds after its last
gateway is gone, so a reload of the hub doesn't drop the port.

Reply format and the boot-up message from python-mobilealerts (MIT,
Copyright (c) 2021 PlusPlus-ua); the protocol from MMMMobileAlerts' notes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

import aiohttp
from aiohttp import hdrs, web
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later

from ..const import DOMAIN

_LOGGER: Final = logging.getLogger(__name__)
# custom_components.mobile_alerts.capture: one line per upload (see above)
_CAPTURE: Final = logging.getLogger(f"{__name__.rsplit('.', 2)[0]}.capture")

IDENTIFY_HEADER: Final = "HTTP_IDENTIFY"
CODE_BOOT: Final = "00"
CODE_SENSORS: Final = "C0"

# Seconds to wait for the data server: the gateway waits for the answer
FORWARD_TIMEOUT: Final = 10.0
# Unconfirmed data piles up in the gateway (64 bytes per message)
MAX_UPLOAD_BYTES: Final = 4 * 1024 * 1024
# Seconds a server without gateways keeps running (a reload adds them again)
STOP_DELAY: Final = 5.0
# Anyone on the network can send requests, also in any gateway's name: a
# warning about them at most every WARN_INTERVAL seconds (the rest at debug
# level), and only the last MAX_REFUSED refused gateway IDs are remembered
WARN_INTERVAL: Final = 600.0
MAX_REFUSED: Final = 32
_GATEWAY_ID: Final = re.compile(r"[0-9A-F]{12}")

# Not passed on to the data server: set anew for the forwarded request
_NOT_FORWARDED: Final = frozenset(
    header.lower()
    for header in (
        hdrs.CONNECTION,
        hdrs.CONTENT_LENGTH,
        hdrs.HOST,
        hdrs.KEEP_ALIVE,
        hdrs.PROXY_AUTHORIZATION,
        "Proxy-Connection",
        hdrs.TE,
        hdrs.TRAILER,
        hdrs.TRANSFER_ENCODING,
        hdrs.UPGRADE,
    )
)

PROXY_SERVERS: Final = "proxy_servers"
# Who answered an upload: the data server (its answer relayed), Home Assistant
# (forwarding off), nobody (the data server wasn't reached)
ANSWERED_BY_DATA_SERVER: Final = "data_server"
ANSWERED_BY_HOME_ASSISTANT: Final = "home_assistant"
ANSWERED_BY_NOBODY: Final = "nobody"


def local_reply(now: float | None = None) -> bytes:
    """The confirmation when the data isn't forwarded (24 bytes).

    The Mobile Alerts cloud's answer, as a real gateway got it (captured in
    December 2026) and as python-mobilealerts sends it: the UTC time, which
    the gateway takes over, between fixed values.
    """
    timestamp = int(time.time() if now is None else now)
    return struct.pack(">IIIIII", 1, 0, timestamp, 1, 0x1761D480, 1)


@dataclass(frozen=True, slots=True)
class GatewayRoute:
    """What to do with the uploads of one gateway.

    forward_url: where to forward them, None to confirm them here.
    upstream_proxy: the gateway's original HTTP proxy ("http://host:port"),
    used for forwarding.
    on_upload: gets the code (CODE_BOOT, CODE_SENSORS, ...) and the body.
    on_contact: gets the address each upload came from.
    on_answer: gets who answered the upload (ANSWERED_BY_*) and the status.
    """

    gateway_id: str
    forward_url: str | None
    upstream_proxy: str | None
    on_upload: Callable[[str, bytes], None]
    on_contact: Callable[[str], None] | None = None
    on_answer: Callable[[str, int], None] | None = None


class _RareWarning:
    """A warning at most every WARN_INTERVAL; meanwhile at debug level."""

    def __init__(self) -> None:
        self._last: float | None = None
        self._skipped = 0

    def log(self, message: str, *args: object) -> None:
        now = time.monotonic()
        if self._last is not None and now - self._last < WARN_INTERVAL:
            self._skipped += 1
            _LOGGER.debug(message, *args)
            return
        if self._skipped:
            message += " (%d more like this since the last warning, at debug level)"
            args = (*args, self._skipped)
        self._last = now
        self._skipped = 0
        _LOGGER.warning(message, *args)


class ProxyServer:
    """The HTTP server gateways send their data to, on one port."""

    def __init__(self, hass: HomeAssistant, port: int) -> None:
        self.hass = hass
        self.port = port
        self._routes: dict[str, GatewayRoute] = {}
        self._runner: web.AppRunner | None = None
        self._session: aiohttp.ClientSession | None = None
        self._stop_later: CALLBACK_TYPE | None = None
        self._unsub_close: CALLBACK_TYPE | None = None
        # Gateway IDs refused, the one refused longest ago first
        self._refused: dict[str, None] = {}
        self._refused_warning = _RareWarning()
        self._unexpected_warning = _RareWarning()
        self._forward_failing: set[str] = set()

    @property
    def gateway_ids(self) -> set[str]:
        """The gateways whose uploads are taken."""
        return set(self._routes)

    async def async_start(self) -> None:
        """Listen on all addresses.

        Raises:
            OSError: the port can't be used (e.g. in use)
        """
        app = web.Application(client_max_size=MAX_UPLOAD_BYTES)
        # Every path: the gateway's request names its data server's URL
        app.router.add_route("*", "/{path:.*}", self._async_handle)
        runner = web.AppRunner(app, handle_signals=False, access_log=None)
        await runner.setup()
        try:
            # IPv4 only: gateways have no IPv6
            await web.TCPSite(runner, "0.0.0.0", self.port).start()
        except BaseException:
            # Also when cancelled: the port may be bound already
            await runner.cleanup()
            raise
        self._runner = runner
        # The gateway's own headers are passed on: no Home Assistant
        # User-Agent (HA's session adds one to every request)
        self._session = aiohttp.ClientSession(
            connector=async_get_clientsession(self.hass).connector,
            connector_owner=False,
            skip_auto_headers=(hdrs.USER_AGENT, hdrs.ACCEPT_ENCODING),
        )
        self._unsub_close = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_CLOSE, self._async_on_close
        )
        _LOGGER.debug("Gateway proxy listening on port %d", self.port)

    async def _async_on_close(self, event: Event) -> None:
        self._unsub_close = None
        await self.async_stop()

    async def async_stop(self) -> None:
        """Stop listening."""
        if self._stop_later is not None:
            self._stop_later()
            self._stop_later = None
        if self._unsub_close is not None:
            self._unsub_close()
            self._unsub_close = None
        servers = self.hass.data.get(DOMAIN, {}).get(PROXY_SERVERS, {})
        if servers.get(self.port) is self:
            del servers[self.port]
        if self._session is not None:
            await self._session.close()
            self._session = None
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            _LOGGER.debug("Gateway proxy on port %d stopped", self.port)

    @callback
    def async_add_gateway(self, route: GatewayRoute) -> CALLBACK_TYPE:
        """Take this gateway's uploads; returns the function to stop that."""
        if self._stop_later is not None:
            self._stop_later()
            self._stop_later = None
        self._routes[route.gateway_id] = route
        self._refused.pop(route.gateway_id, None)

        @callback
        def remove() -> None:
            if self._routes.get(route.gateway_id) is route:
                del self._routes[route.gateway_id]
            if not self._routes and self._stop_later is None:
                self._stop_later = async_call_later(
                    self.hass, STOP_DELAY, self._async_stop_if_idle
                )

        return remove

    async def _async_stop_if_idle(self, _now: object) -> None:
        self._stop_later = None
        if not self._routes:
            await self.async_stop()

    async def _async_handle(self, request: web.Request) -> web.StreamResponse:
        """Handle one request of a gateway."""
        identify = request.headers.get(IDENTIFY_HEADER, "").split(":")
        if (
            request.method != hdrs.METH_PUT
            or len(identify) != 3
            or not _GATEWAY_ID.fullmatch(identify[1].upper())
        ):
            self._unexpected_warning.log(
                "Unexpected %s request for %.100s from %s; MOBILE-ALERTS gateways "
                "send PUT requests with an %s header",
                request.method,
                request.path,
                request.remote,
                IDENTIFY_HEADER,
            )
            return web.Response(status=400)
        gateway_id, code = identify[1].upper(), identify[2].upper()
        route = self._routes.get(gateway_id)
        if route is None:
            if gateway_id not in self._refused:
                self._refused[gateway_id] = None
                while len(self._refused) > MAX_REFUSED:
                    del self._refused[next(iter(self._refused))]
                self._refused_warning.log(
                    "Refusing data of gateway %s from %s: it isn't set up in Home "
                    "Assistant (MOBILE-ALERTS > Add gateway)",
                    gateway_id,
                    request.remote,
                )
            return web.Response(status=403)
        body = await request.read()
        _LOGGER.debug(
            "Gateway %s (%s): code %s, %d bytes",
            gateway_id,
            request.remote,
            code,
            len(body),
        )
        try:
            if route.on_contact is not None and request.remote:
                route.on_contact(request.remote)
            route.on_upload(code, body)
        except Exception:
            # The data still goes on to the cloud
            _LOGGER.exception("Error handling an upload of gateway %s", gateway_id)
        if route.forward_url is None:
            response = web.Response(
                body=local_reply(), content_type="application/octet-stream"
            )
            answered_by = ANSWERED_BY_HOME_ASSISTANT
        elif (forwarded := await self._async_forward(route, request, body)) is None:
            response = web.Response(status=502)
            answered_by = ANSWERED_BY_NOBODY
        else:
            response = forwarded
            answered_by = ANSWERED_BY_DATA_SERVER
        if route.on_answer is not None:
            try:
                route.on_answer(answered_by, response.status)
            except Exception:
                _LOGGER.exception("Error handling the answer to gateway %s", gateway_id)
        if _CAPTURE.isEnabledFor(logging.DEBUG):
            _log_capture(gateway_id, code, request, body, response, answered_by)
        return response

    async def _async_forward(
        self, route: GatewayRoute, request: web.Request, body: bytes
    ) -> web.Response | None:
        """Send the upload on to the data server; relay its answer.

        None: the data server wasn't reached.
        """
        assert route.forward_url is not None
        assert self._session is not None
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in _NOT_FORWARDED
        }
        try:
            async with (
                asyncio.timeout(FORWARD_TIMEOUT),
                self._session.put(
                    route.forward_url,
                    data=body,
                    headers=headers,
                    proxy=route.upstream_proxy,
                    allow_redirects=False,
                ) as response,
            ):
                content = await response.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            self._forward_failed(
                route,
                "Couldn't pass the data of gateway %s on to %s (%s); the gateway "
                "keeps it and sends it again",
                err.__class__.__name__ if not str(err) else err,
            )
            return None
        if response.status != 200:
            # Not confirmed either: the gateway keeps the data
            self._forward_failed(
                route,
                "The data server %s answered gateway %s with HTTP %d; the gateway "
                "keeps the data and sends it again",
                response.status,
                server_first=True,
            )
        elif route.gateway_id in self._forward_failing:
            self._forward_failing.discard(route.gateway_id)
            _LOGGER.info(
                "Passing the data of gateway %s on to %s works again",
                route.gateway_id,
                route.forward_url,
            )
        reply_headers = {}
        if content_type := response.headers.get(hdrs.CONTENT_TYPE):
            reply_headers[hdrs.CONTENT_TYPE] = content_type
        return web.Response(status=response.status, body=content, headers=reply_headers)

    def _forward_failed(
        self,
        route: GatewayRoute,
        message: str,
        detail: object,
        *,
        server_first: bool = False,
    ) -> None:
        """Warn once until forwarding works again (each upload would repeat it)."""
        if route.gateway_id in self._forward_failing:
            return
        self._forward_failing.add(route.gateway_id)
        names = (
            (route.forward_url, route.gateway_id)
            if server_first
            else (route.gateway_id, route.forward_url)
        )
        _LOGGER.warning(message, *names, detail)


def _log_capture(
    gateway_id: str,
    code: str,
    request: web.Request,
    body: bytes,
    response: web.Response,
    answered_by: str,
) -> None:
    """Log an upload and the answer as one line of JSON (capture).

    answered_by: data_server (its answer relayed), home_assistant (confirmed
    here, forwarding off) or nobody (the data server wasn't reached).
    """
    reply = response.body if isinstance(response.body, bytes) else b""
    _CAPTURE.debug(
        "Upload %s",
        json.dumps(
            {
                "gateway": gateway_id,
                "code": code,
                "headers": dict(request.headers),
                "body": body.hex().upper(),
                "status": response.status,
                "reply": reply.hex().upper(),
                "answered_by": answered_by,
            }
        ),
    )


async def async_get_proxy_server(hass: HomeAssistant, port: int) -> ProxyServer:
    """The proxy server on this port, started if not running.

    Raises:
        OSError: the port can't be used
    """
    servers: dict[int, ProxyServer | asyncio.Future[ProxyServer]] = (
        hass.data.setdefault(DOMAIN, {}).setdefault(PROXY_SERVERS, {})
    )
    while (existing := servers.get(port)) is not None:
        if isinstance(existing, ProxyServer):
            return existing
        # Being started by another caller
        try:
            return await asyncio.shield(existing)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if not existing.cancelled() or (task is not None and task.cancelling()):
                raise
            # That caller was cancelled, not this one: start it here
    starting: asyncio.Future[ProxyServer] = hass.loop.create_future()
    servers[port] = starting
    server = ProxyServer(hass, port)
    try:
        await server.async_start()
    except BaseException as err:
        del servers[port]
        if isinstance(err, asyncio.CancelledError):
            starting.cancel()
        else:
            starting.set_exception(err)
            # Nobody else may be waiting: don't log "exception never retrieved"
            starting.exception()
        raise
    servers[port] = server
    starting.set_result(server)
    return server
