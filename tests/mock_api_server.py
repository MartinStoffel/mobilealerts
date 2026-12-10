#!/usr/bin/env python3
"""Mock Mobile Alerts API Server for testing.

This server simulates the Mobile Alerts API to allow testing of the Home Assistant
integration without requiring real devices or API calls.

Usage:
    python3 tests/mock_api_server.py [--port 8888]

Environment Variables:
    MOCK_API_PORT: Port to run the server on (default: 8888)

Behaviour:
    Every poll returns fresh timestamps and slightly changed t1/h values, so a
    frozen entity is easy to spot in Home Assistant.

Control endpoints (for manual testing, see "scripts/Manual Testing Scripts.md"):
    GET  /control   Current state (mode, dropped devices, low-battery devices).
    POST /control   JSON body with one or more of:
                      {"mode": "ok" | "http400" | "http500" | "http429" | "success_false" | "timeout"}
                      {"drop": "<device id>"}         device missing from responses
                      {"restore": "<device id>"}      undo "drop"
                      {"low_battery": "<device id>"}  report low battery
                      {"battery_ok": "<device id>"}   undo "low_battery"
                      {"stale": "<device id>"}        last reading 3 days old
                      {"fresh": "<device id>"}        undo "stale"
                      {"web": "ok" | "blocked" | "busy" | "down" | "changed"}  web viewer
                      {"web_busy_after": N}           "busy" from the web viewer
                                                      request after the next N
                      {"gateway": "ok" | "http500" | "timeout"}  gateway uploads
                      {"clear_requests": true}        empty the request logs
                      {"reset": true}                 back to defaults
    GET  /requests  The last requests: time, requested device ids, mode; the
                    last web viewer requests; the last gateway uploads.

Web viewer (like measurements.mobile-alerts.eu, for "Choose from phone ID"
and scripts/backfill_statistics.py):
    GET  /          Start page with the phone ID form.
    POST /          phoneid=123456789012: overview of that phone's sensors
                    (VIEWER_SENSORS: invented app names, plus a device the API
                    has no data for). Any other phone ID: the start page again.
    GET  /Home/MeasurementDetails?deviceid=...   A device's values of today.
    POST /Home/MeasurementDetails   deviceid, from, to ("dd.mm.yyyy HH:MM"),
                    area: the values in that range, newest first.
    Device pages show invented history: a message every 7 minutes on a daily
    wave, kept 90 days (18 months for types 01, 08, 09, 0B, 0E), page times
    at UTC+1. The newest row is the device's last reading from the API.
    Like the real site, all answer 403 without a browser User-Agent.
    Control "web": "blocked" = 403, "busy" = 429 (Retry-After: 60), "down" =
    503, "changed" = a page with neither sensors nor form nor table.
    "web_busy_after": N answers the next N requests, then turns "busy".

Gateway uploads (like www.data199.com, for the gateway proxy, 3.1):
    PUT  /gateway/put   Logs the upload and confirms it with a 24-byte answer
                        (maserver's format: first word 420, so it differs
                        from the integration's own confirmation).
    Control "gateway": "http500" = HTTP 500, "timeout" = answers late.
    Point the integration here: MOBILE_ALERTS_GATEWAY_FORWARD_URL=
    http://localhost:8888/gateway/put

Test devices (id: model, measurement keys):
- 090005AC99E1: MA10100 Thermometer (t1)
- 090005AC99E2: MA10300 Thermo-Hygrometer (t1, t2, h)
- 090005AC99E3: MA10230 Room Climate Station (t1, h, humidity averages)
- 090005AC99E4: MA10238 Air Pressure Station (t1, h, ap)
- 030005AC99E8: MA10200 Thermo-Hygrometer (t1, h)        <- model question
- 0B0005AC99E6: MA10660 Anemometer (ws, wg, wd)
- 180005AC99E7: MA10870 Voltage Monitor (t1, t2=AC power) <- model question
- 107EEEB46F00: MA10300 with cable sensor (t2 = cable temperature)
- 107EEEB46F02: MA10350 Water Detector (t2 = water)      <- model question
- 150005AC99E5: MA10650 Rain Gauge (t1, r, rf)
- 1200099803A1: MA10800 Window/Door Contact (w)
- 1200099803A2: MA10880 Wireless Switch (kp1t ... kp4c)
- 0F0005AC99F1: values no model has (unsupported)
"""

import argparse
import asyncio
import copy
import html
import json
import logging
import math
import os
import signal
import struct
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from aiohttp import web

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
_LOGGER = logging.getLogger(__name__)

# Test device definitions
TEST_DEVICES: dict[str, dict[str, Any]] = {
    "090005AC99E1": {
        "name": "MA10100 - Thermometer",
        "model": "MA10100",
        "measurement": {
            "idx": 100,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 22.5,
        },
    },
    "090005AC99E2": {
        "name": "MA10300 - Thermo-Hygrometer",
        "model": "MA10300",
        "measurement": {
            "idx": 200,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 21.3,
            "t2": 11.0,
            "h": 45.0,
        },
    },
    "090005AC99E3": {
        "name": "MA10230 - Room Climate Station",
        "model": "MA10230",
        "measurement": {
            "idx": 230,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 20.8,
            "h": 48.0,
            "h3havg": 47.5,
            "h24havg": 46.2,
            "h7davg": 45.8,
            "h30davg": 44.5,
        },
    },
    "090005AC99E4": {
        "name": "MA10238 - Air pressure Sensor",
        "model": "MA10238",
        "measurement": {
            "idx": 230,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 20.8,
            "h": 48.0,
            "ap": 1013.2,
            "apcr1": 0.2,
            "apcr2": 0.5,
            "apcr3": 0.8,
            "apcr4": 1.0,
            "apcr5": 1.2,
            "apcr6": 1.5,
            "apcf1": 0.1,
            "apcf2": 0.3,
            "apcf3": 0.4,
            "apcf4": 0.6,
            "apcf5": 0.7,
            "apcf6": 0.9,
        },
    },
    "030005AC99E8": {
        "name": "MA10200 - Thermo-Hygrometer",
        "model": "MA10200",
        "measurement": {
            "idx": 1200,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 23.4,
            "h": 51.0,
        },
    },
    "0B0005AC99E6": {
        "name": "MA10660 - Anemometer",
        "model": "MA10660",
        "measurement": {
            "idx": 660,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "ws": 3.2,  # Wind speed in m/s
            "wg": 5.8,  # Gust in m/s
            "wd": 6,  # Direction 0-15 (6 = ESE, 135 degrees)
        },
    },
    "180005AC99E7": {
        "name": "MA10870 - Voltage Monitor",
        "model": "MA10870",
        "measurement": {
            "idx": 870,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 6.5,
            "t2": 0,  # AC power status, not a temperature
        },
    },
    "107EEEB46F00": {
        "name": "MA10300 - Thermo-Hygrometer with Cable Sensor",
        "model": "MA10300",
        "measurement": {
            "idx": 300,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 19.7,  # Internal temperature
            "t2": 18.2,  # Cable temperature (NOT water!)
            "h": 42.0,
        },
    },
    "107EEEB46F02": {
        "name": "MA10350 - Thermo-Hygrometer with Water Detector",
        "model": "MA10350",
        "measurement": {
            "idx": 350,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "t1": 22.1,  # Internal temperature
            "t2": 1,  # Water level (0=no water, 1=water detected) - SAME KEY as MA10300!
            "h": 38.5,
        },
    },
    "1200099803A1": {
        "name": "MA10800 - Window/Door Contact",
        "model": "MA10800",
        "measurement": {
            "idx": 800,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "w": False,  # Window closed
            "wsct": True,  # Window sensor connected
            "wutt": True,  # Battery ok
        },
    },
    "150005AC99E5": {
        "name": "MA10650 - Wireless Rain Gauge",
        "model": "MA10650",
        "measurement": {
            "idx": 29303,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "lb": False,  # Low battery
            "sc": True,  # Status change
            "t1": 4.1,  # Temperature in celsius
            "r": 254.646,  # Total rainfall in mm (never resets), at RAIN_EPOCH
            "rf": 987,  # Rain flip counter (never resets) - 1 flip = 0.258mm
            "rr": 0.258,  # Rain rate in mm (this update interval)
        },
    },
    "1200099803A2": {
        "name": "MA10880 - Wireless Switch",
        "model": "MA10880",
        "measurement": {
            "idx": 880,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "kp1t": 1,  # Key press 1 type
            "kp1c": 42,  # Key press 1 counter
            "kp2t": 2,  # Key press 2 type
            "kp2c": 15,  # Key press 2 counter
            "kp3t": 3,  # Key press 3 type
            "kp3c": 8,  # Key press 3 counter
            "kp4t": 4,  # Key press 4 type
            "kp4c": 23,  # Key press 4 counter
        },
    },
    "0F0005AC99F1": {
        "name": "Unsupported sensor",
        "model": None,
        "measurement": {
            "idx": 1,
            "ts": int(datetime.now(timezone.utc).timestamp()),
            "c": int(datetime.now(timezone.utc).timestamp()) + 5,
            "xq1": 7,  # a key no model has
        },
    },
}

# Web viewer: the phone ID it knows and that phone's sensors as named in the
# app (invented names, with characters HTML must escape).
VIEWER_PHONE_ID = "123456789012"
VIEWER_DEAD_DEVICE = "0A0005AC99D0"  # listed, but the API has no data for it
VIEWER_SENSORS: dict[str, str] = {
    "090005AC99E1": "Gewächshaus",
    "090005AC99E2": "Küche",
    "090005AC99E3": "Wohnzimmer / Sofa",
    "090005AC99E4": "Büro & Werkstatt",
    "030005AC99E8": "Schlafzimmer",
    "0B0005AC99E6": "Dach Wind",
    "180005AC99E7": "Kühltruhe Strom",
    "107EEEB46F00": "Teich (Kabel)",
    "107EEEB46F02": "Keller Wasser",
    "150005AC99E5": "Garten Regen",
    "1200099803A1": "Haustür",
    "1200099803A2": "Schalter Flur",
    "0F0005AC99F1": "Neuer Sensor",
    VIEWER_DEAD_DEVICE: "Alte Station",
}
WEB_MODES = ("ok", "blocked", "busy", "down", "changed")

# Device pages of the web viewer: page time = UTC + offset (CET); invented
# history, one message every HISTORY_PERIOD seconds on a daily wave.
VIEWER_UTC_OFFSET = timedelta(hours=1)
HISTORY_PERIOD = 420
# Rain: one flip every 3 hours, on the hour (UTC 0:00, 3:00, …), in the API's
# readings and the history alike; the listed flips are those of RAIN_EPOCH
RAIN_FLIP_SECONDS = 3 * 3600
RAIN_EPOCH = 1_767_225_600  # 2026-01-01 00:00 UTC
RAIN_PER_FLIP = 0.258  # mm
VIEWER_PRO_TYPES = frozenset({0x01, 0x08, 0x09, 0x0B, 0x0E})
VIEWER_STANDARD_DAYS = 90
VIEWER_PRO_DAYS = 548  # 18 months
# Pages of these types offer dates back to 2014, as the real site's type 18;
# their invented history starts VIEWER_UNLIMITED_DAYS back
VIEWER_UNLIMITED_TYPES = frozenset({0x18})
VIEWER_EARLIEST = datetime(2014, 1, 1, tzinfo=timezone.utc)
VIEWER_UNLIMITED_DAYS = 120
# Columns in the real site's order for a weather station: humidity before
# the second temperature (so tools must not rely on the API's key order)
VIEWER_COLUMNS: dict[str, tuple[str, str, float]] = {  # label, unit, wave
    "t1": ("Temperatur", " C", 3.0),
    "h": ("Luftfeuchte", "%", 5.0),
    "t2": ("Temperatur Kabel", " C", 2.0),
    "h3havg": ("Avg Hum 3H", "%", 0.0),
    "h24havg": ("Avg Hum 24H", "%", 0.0),
    "h7davg": ("Avg Hum 7D", "%", 0.0),
    "h30davg": ("Avg Hum 30D", "%", 0.0),
    "ap": ("Luftdruck", " hPa", 4.0),
    "ws": ("Windgeschwindigkeit", " km/h", 1.0),  # the API's m/s, in km/h
    "wg": ("Böe", " km/h", 1.5),
    "wd": ("Windrichtung", "", 0.0),
    "r": ("Regen", " mm", 0.0),
    "rf": ("", "", 0.0),  # in the history only
    "w": ("Kontakt", "", 0.0),
}
# Not on the pages: the real site shows a rain gauge's total, not its flips
VIEWER_NOT_SHOWN = frozenset({"rf"})
# Wind directions: "Norden" as on the real site; east, south and west by analogy
VIEWER_DIRECTIONS = (
    "Norden",
    "Nordnordost",
    "Nordost",
    "Ostnordost",
    "Osten",
    "Ostsüdost",
    "Südost",
    "Südsüdost",
    "Süden",
    "Südsüdwest",
    "Südwest",
    "Westsüdwest",
    "Westen",
    "Westnordwest",
    "Nordwest",
    "Nordnordwest",
)
# Values the site shows as text (the formats aren't known): flags, contact
VIEWER_TEXT_VALUES = {("MA10350", "t2"): "nein", ("MA10870", "t2"): "ein"}
GATEWAY_MODES = ("ok", "http500", "timeout")


def cloud_reply(now: float | None = None) -> bytes:
    """The data server's confirmation of an upload (maserver's format).

    Not the real cloud's format (that's local_reply's in local/proxy.py) on
    purpose: tests tell an answer passed on from Home Assistant's own.
    """
    timestamp = int(time.time() if now is None else now)
    return struct.pack(">IIIIII", 420, 0, timestamp, 0, 0x1761D480, 15)


MODES = ("ok", "http400", "http500", "http429", "success_false", "timeout")

# Values added to t1/h on successive polls, so every poll shows a change.
DRIFT_STEPS = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.4, 0.3, 0.2, 0.1)
# Only keys that are always real measurements. t2 can be a flag (MA10350
# water, MA10870 AC power) and must not drift.
DRIFT_KEYS = ("t1", "h")
# Values the real API sends as text, e.g. "ws": "0.6" (seen in its answers)
TEXT_KEYS = ("ws", "wg")

# Longer than the integration's 30 s request timeout.
DEFAULT_TIMEOUT_DELAY = 35.0

REQUEST_LOG_SIZE = 50

# How old the readings of "stale" devices are
STALE_AGE_SECONDS = 3 * 24 * 3600


@dataclass
class MockState:
    """Mutable state of the mock server, changed via /control."""

    mode: str = "ok"
    dropped: set[str] = field(default_factory=set)
    low_battery: set[str] = field(default_factory=set)
    stale: set[str] = field(default_factory=set)
    poll_count: int = 0
    web: str = "ok"
    web_busy_after: int | None = None  # requests still answered, then "busy"
    gateway: str = "ok"
    gateway_uploads: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=REQUEST_LOG_SIZE)
    )
    requests: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=REQUEST_LOG_SIZE)
    )
    web_requests: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=REQUEST_LOG_SIZE)
    )
    # The last measurement the API returned per device: the newest row of
    # its web viewer page
    served: dict[str, dict[str, Any]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Return the state as JSON-serializable dict."""
        return {
            "mode": self.mode,
            "dropped": sorted(self.dropped),
            "low_battery": sorted(self.low_battery),
            "stale": sorted(self.stale),
            "poll_count": self.poll_count,
            "web": self.web,
            "web_busy_after": self.web_busy_after,
            "gateway": self.gateway,
            "logged_gateway_uploads": len(self.gateway_uploads),
            "logged_requests": len(self.requests),
            "logged_web_requests": len(self.web_requests),
        }


def _viewer_page(content: str, menu: str = "") -> str:
    """A web viewer page around some content (structure like the real site)."""
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8" /><title>Mobile Alerts</title></head>
<body>
<div class="navbar"><a href="/">Mobile Alerts</a>{menu}</div>
<div class="container body-content">
{content}
<footer><a href="/Home/Imprint">Imprint</a></footer>
</div></body></html>"""


def _viewer_start_page(message: str = "") -> str:
    """Start page with the phone ID form, optionally with a message."""
    notice = f'<p class="text-danger">{html.escape(message)}</p>' if message else ""
    return _viewer_page(
        f"""{notice}
<form action="/" method="post">
<input class="form-control" id="phoneid" maxlength="12" name="phoneid" type="number" value="" />
<button type="submit" class="btn btn-primary btn-lg">Show</button>
</form>"""
    )


def _viewer_overview(phone_id: str) -> str:
    """Overview of a phone's sensors: per sensor a header linking its details."""
    sensors = "\n".join(
        f"""<div class="sensor"> <div class="sensor-header"> <h3> <a href="/Home/MeasurementDetails?deviceid={device_id}&amp;vendorid=00000000-0000-0000-0000-000000000000&amp;appbundle=de.synertronixx.remotemonitor">{html.escape(name)}</a> </h3> <div class="sensor-component"> <h5>Timestamp</h5> <h4>05.12.2026 14:03:00</h4> </div> </div> </div>"""
        for device_id, name in VIEWER_SENSORS.items()
    )
    menu = "".join(
        f'<a href="/Home/{page}?phoneid={phone_id}">{page}</a>'
        for page in ("SensorsOverview", "Actions")
    )
    return _viewer_page(sensors, menu)


def _rain(values: dict[str, Any], moment: float) -> None:
    """A rain gauge's flips and total at a moment."""
    values["rf"] += int((moment - RAIN_EPOCH) // RAIN_FLIP_SECONDS)
    values["r"] = round(values["rf"] * RAIN_PER_FLIP, 3)


def _viewer_cell(model: str | None, key: str, value: Any) -> str:
    """A value as the device page shows it: "21,3 C", "45,0%", text for flags."""
    if (model, key) in VIEWER_TEXT_VALUES:
        return VIEWER_TEXT_VALUES[(model, key)]
    if key == "w":
        return "offen" if value else "geschlossen"
    if key == "wd":  # 0-15 from north, as words (the page is German)
        return VIEWER_DIRECTIONS[int(value) % 16]
    unit = VIEWER_COLUMNS[key][1]
    if unit == " km/h":  # wind speeds: the API sends m/s
        value *= 3.6
    return f"{value:.1f}".replace(".", ",") + unit


def _viewer_details(
    device_id: str,
    columns: list[str],
    rows: list[tuple[float, list[str]]],
    start: datetime,
    end: datetime,
    area: str,
    earliest: datetime,
) -> str:
    """A device page: the form (hidden fields, range, area), the table, and
    the script that limits the date pickers to the earliest date (page clock)."""
    head = "".join(
        f'<th class="measurement">{html.escape(VIEWER_COLUMNS[key][0])}</th>'
        for key in columns
    )
    body = "\n".join(
        '<tr><td class="timestamp">'
        + (datetime.fromtimestamp(stamp, timezone.utc) + VIEWER_UTC_OFFSET).strftime(
            "%d.%m.%Y %H:%M:%S"
        )
        + "</td>"
        + "".join(f'<td class="measurement">{html.escape(cell)}</td>' for cell in cells)
        + "</tr>"
        for stamp, cells in rows
    )
    areas = "".join(
        f'<label class="btn btn-default"><input id="area{n}" name="area" '
        f'type="radio" value="{value}"{" checked" if value == area else ""}>'
        f"{label}</label>"
        for n, (value, label) in enumerate(
            (("day", "Tag"), ("week", "Woche"), ("month", "Monat")), 1
        )
    )
    return _viewer_page(
        f"""<form class="form-inline" id="MeasurementDetails" method="post">
<div class="well">
<input id="deviceid" name="deviceid" type="hidden" value="{device_id}">
<input id="vendorid" name="vendorid" type="hidden" value="00000000-0000-0000-0000-000000000000">
<input id="appbundle" name="appbundle" type="hidden" value="de.synertronixx.remotemonitor">
<input id="from" name="from" type="text" value="{start:%d.%m.%Y %H:%M}">
<input id="to" name="to" type="text" value="{end:%d.%m.%Y %H:%M}">
<div id="areapanel" class="btn-group">{areas}</div>
<button class="btn btn-primary" type="submit" name="command" value="refresh">Aktualisieren</button>
</div>
<table class="table table-striped">
<tr><th class="timestamp">Zeitpunkt</th>{head}</tr>
{body}
</table>
</form>
<script type="text/javascript">
$(function () {{
    var minDate = moment.unix({int(earliest.timestamp())});
    minDate = minDate.subtract(minDate.utcOffset(), 'minutes');
    $("#from").datetimepicker({{ minDate: minDate }});
    $("#to").datetimepicker({{ minDate: minDate }});
}});
</script>"""
    )


class MockAPIServer:
    """Mock Mobile Alerts API Server."""

    def __init__(self, port: int = 8888, timeout_delay: float = DEFAULT_TIMEOUT_DELAY):
        """Initialize the mock API server."""
        self.port = port
        self.timeout_delay = timeout_delay
        self.state = MockState()
        self.history_period = HISTORY_PERIOD
        self.viewer_since: dict[str, float] = {}  # a device's first message (UTC s)
        self.app = web.Application()
        self.runner = None
        self.site = None
        self._setup_routes()

    def _setup_routes(self) -> None:
        """Setup API routes."""
        self.app.router.add_post("/api/pv1/device/lastmeasurement", self.handle_api)
        self.app.router.add_post("/api/pv1/device/register", self.handle_register)
        self.app.router.add_get("/health", self.handle_health)
        self.app.router.add_get("/control", self.handle_get_control)
        self.app.router.add_post("/control", self.handle_post_control)
        self.app.router.add_get("/requests", self.handle_requests)
        self.app.router.add_get("/", self.handle_viewer_start)
        self.app.router.add_post("/", self.handle_viewer_form)
        self.app.router.add_get("/Home/MeasurementDetails", self.handle_viewer_details)
        self.app.router.add_post("/Home/MeasurementDetails", self.handle_viewer_details)
        self.app.router.add_put("/gateway/put", self.handle_gateway_put)

    def _device_payload(self, device_id: str, now: int) -> dict[str, Any]:
        """Build the response entry for one device, like the real API."""
        # Deep copy so the static test data is never modified
        device_data = copy.deepcopy(TEST_DEVICES[device_id])
        low_battery = device_id in self.state.low_battery
        if device_id in self.state.stale:
            now -= STALE_AGE_SECONDS
        device_data["id"] = device_id
        device_data["deviceid"] = device_id
        device_data["lastseen"] = now
        device_data["lowbattery"] = low_battery

        measurement = device_data["measurement"]
        measurement["idx"] = measurement.get("idx", 0) + self.state.poll_count
        measurement["ts"] = now - 5  # measured shortly before ...
        measurement["c"] = now  # ... it was received by the server
        if "rf" in measurement:
            _rain(measurement, measurement["ts"])
        measurement["lb"] = low_battery
        drift = DRIFT_STEPS[self.state.poll_count % len(DRIFT_STEPS)]
        for key in DRIFT_KEYS:
            value = measurement.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                measurement[key] = round(value + drift, 1)
        self.state.served[device_id] = copy.deepcopy(measurement)
        for key in TEXT_KEYS:  # as the real API sends them
            if key in measurement:
                measurement[key] = str(measurement[key])
        return device_data

    async def handle_api(self, request: web.Request) -> web.Response:
        """Handle lastmeasurement API calls."""
        try:
            data = await request.json()
            device_ids = [
                device_id.strip().upper()
                for device_id in str(data.get("deviceids", "")).split(",")
                if device_id.strip()
            ]
            mode = self.state.mode
            self.state.requests.append(
                {
                    "time": datetime.now(timezone.utc).isoformat(),
                    "deviceids": device_ids,
                    "phoneid": data.get("phoneid"),
                    "mode": mode,
                }
            )
            _LOGGER.info("API: request for %s (mode=%s)", device_ids, mode)

            if mode == "http400":
                return web.json_response(
                    {"success": False, "error": "Mock HTTP 400"}, status=400
                )
            if mode == "http500":
                return web.json_response(
                    {"success": False, "error": "Mock HTTP 500"}, status=500
                )
            if mode == "http429":
                return web.Response(status=429, text="Too Many Requests")
            if mode == "success_false":
                return web.json_response(
                    {
                        "success": False,
                        "errorcode": 99,
                        "errormessage": "Mock error (mode success_false)",
                    }
                )
            if mode == "timeout":
                await asyncio.sleep(self.timeout_delay)

            self.state.poll_count += 1
            now = int(datetime.now(timezone.utc).timestamp())
            devices = []
            for device_id in device_ids:
                if device_id not in TEST_DEVICES:
                    _LOGGER.warning("API: Device %s not found", device_id)
                elif device_id in self.state.dropped:
                    _LOGGER.info("API: Device %s dropped (control)", device_id)
                else:
                    devices.append(self._device_payload(device_id, now))

            response = {"success": True, "devices": devices}
            _LOGGER.debug("API Response: %s", json.dumps(response, indent=2))
            return web.json_response(response)

        except Exception as err:  # noqa: BLE001 - mock server safety net
            _LOGGER.error("API Error: %s", err)
            return web.json_response({"success": False, "error": str(err)}, status=500)

    async def handle_get_control(self, request: web.Request) -> web.Response:
        """Return the current control state."""
        return web.json_response(self.state.as_dict())

    async def handle_post_control(self, request: web.Request) -> web.Response:
        """Change the mock's behaviour (fault injection for manual tests)."""
        try:
            body = await request.json()
        except json.JSONDecodeError:
            return web.json_response({"errors": ["body must be JSON"]}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"errors": ["body must be an object"]}, status=400)

        errors: list[str] = []
        if body.get("reset"):
            self.state = MockState()
        if body.get("clear_requests"):
            self.state.requests.clear()
            self.state.web_requests.clear()
            self.state.gateway_uploads.clear()
        if "gateway" in body:
            if body["gateway"] in GATEWAY_MODES:
                self.state.gateway = body["gateway"]
            else:
                errors.append(
                    f"unknown gateway mode {body['gateway']!r}, "
                    f"use one of {GATEWAY_MODES}"
                )
        if "web" in body:
            if body["web"] in WEB_MODES:
                self.state.web = body["web"]
            else:
                errors.append(
                    f"unknown web mode {body['web']!r}, use one of {WEB_MODES}"
                )
        if "web_busy_after" in body:
            count = body["web_busy_after"]
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                self.state.web_busy_after = count
            else:
                errors.append("web_busy_after: a number of requests, 0 or more")
        if "mode" in body:
            if body["mode"] in MODES:
                self.state.mode = body["mode"]
            else:
                errors.append(f"unknown mode {body['mode']!r}, use one of {MODES}")
        for key, target, add in (
            ("drop", self.state.dropped, True),
            ("restore", self.state.dropped, False),
            ("low_battery", self.state.low_battery, True),
            ("battery_ok", self.state.low_battery, False),
            ("stale", self.state.stale, True),
            ("fresh", self.state.stale, False),
        ):
            if key not in body:
                continue
            device_id = str(body[key]).strip().upper()
            if device_id not in TEST_DEVICES:
                errors.append(f"{key}: unknown device {device_id!r}")
            elif add:
                target.add(device_id)
            else:
                target.discard(device_id)

        if errors:
            return web.json_response(
                {"errors": errors, **self.state.as_dict()}, status=400
            )
        _LOGGER.info("Control: %s", self.state.as_dict())
        return web.json_response(self.state.as_dict())

    async def handle_requests(self, request: web.Request) -> web.Response:
        """Return the request log (oldest first)."""
        return web.json_response(
            {
                "requests": list(self.state.requests),
                "web_requests": list(self.state.web_requests),
                "gateway_uploads": list(self.state.gateway_uploads),
            }
        )

    async def handle_gateway_put(self, request: web.Request) -> web.Response:
        """A gateway upload, forwarded by the integration's proxy."""
        body = await request.read()
        mode = self.state.gateway
        self.state.gateway_uploads.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "identify": request.headers.get("HTTP_IDENTIFY", ""),
                "content_type": request.headers.get("Content-Type", ""),
                "user_agent": request.headers.get("User-Agent"),
                "host": request.host,
                "bytes": len(body),
                "body": body.hex().upper(),
                "mode": mode,
            }
        )
        _LOGGER.info(
            "Gateway upload %s: %d bytes (%s)",
            request.headers.get("HTTP_IDENTIFY", "?"),
            len(body),
            mode,
        )
        if mode == "http500":
            return web.Response(status=500)
        if mode == "timeout":
            await asyncio.sleep(self.timeout_delay)
        return web.Response(body=cloud_reply(), content_type="application/octet-stream")

    def _viewer_refusal(self, request: web.Request) -> web.Response | None:
        """Log a web viewer request; the refusal if it isn't answered normally.

        Compare the result with None: before aiohttp 3.12 a Response is falsy
        (an empty mapping), so `if refusal := ...` would skip the refusal.
        """
        browser = "Mozilla/5.0" in request.headers.get("User-Agent", "")
        if self.state.web_busy_after is not None:
            if self.state.web_busy_after == 0:
                self.state.web, self.state.web_busy_after = "busy", None
            else:
                self.state.web_busy_after -= 1
        self.state.web_requests.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "method": request.method,
                "path": request.path,
                "browser": browser,
                "web": self.state.web,
            }
        )
        _LOGGER.info(
            "Web viewer: %s %s (browser=%s, web=%s)",
            request.method,
            request.path,
            browser,
            self.state.web,
        )
        if not browser or self.state.web == "blocked":
            return web.Response(
                status=403,
                text=_viewer_page("<h1>403 Forbidden</h1>"),
                content_type="text/html",
            )
        if self.state.web == "busy":
            return web.Response(
                status=429, text="Too Many Requests", headers={"Retry-After": "60"}
            )
        if self.state.web == "down":
            return web.Response(status=503, text="Service Unavailable")
        if self.state.web == "changed":
            return web.Response(
                text=_viewer_page("<p>Our new dashboard is coming soon.</p>"),
                content_type="text/html",
            )
        return None

    async def handle_viewer_start(self, request: web.Request) -> web.Response:
        """Web viewer start page: the phone ID form."""
        if (refusal := self._viewer_refusal(request)) is not None:
            return refusal
        return web.Response(text=_viewer_start_page(), content_type="text/html")

    async def handle_viewer_form(self, request: web.Request) -> web.Response:
        """Web viewer form: the phone's sensors, or the start page again."""
        if (refusal := self._viewer_refusal(request)) is not None:
            return refusal
        phone_id = (await request.post()).get("phoneid", "")
        if phone_id != VIEWER_PHONE_ID:
            return web.Response(
                text=_viewer_start_page("The given phone ID is unknown."),
                content_type="text/html",
            )
        return web.Response(text=_viewer_overview(phone_id), content_type="text/html")

    def viewer_history(
        self, device_id: str, start: float, end: float
    ) -> list[tuple[float, dict[str, Any]]]:
        """A device's messages from start to end (UTC seconds), oldest first.

        Invented: one every history_period seconds on a daily wave around the
        device's values, from the earliest date its page offers (or
        VIEWER_UNLIMITED_DAYS back, or viewer_since); rain as the API's,
        a flip every RAIN_FLIP_SECONDS. Ends with the device's last reading
        from the API, if it was asked for.
        """
        device = TEST_DEVICES[device_id]
        now = time.time()
        served = self.state.served.get(device_id)
        since = self.viewer_since.get(device_id)
        if since is None and int(device_id[:2], 16) in VIEWER_UNLIMITED_TYPES:
            since = now - VIEWER_UNLIMITED_DAYS * 86400
        elif since is None:
            since = (self.viewer_earliest(device_id) - VIEWER_UTC_OFFSET).timestamp()
        start = max(start, since)
        last = min(end, served["ts"] if served else now)
        period = self.history_period
        phase = int(device_id, 16) % period
        stamp = math.ceil((start - phase) / period) * period + phase
        history = []
        while stamp < last:
            wave = math.sin(2 * math.pi * (stamp % 86400) / 86400)
            values = {
                key: round(value + VIEWER_COLUMNS[key][2] * wave, 1)
                if isinstance(value, float)
                else value
                for key, value in device["measurement"].items()
                if key in VIEWER_COLUMNS
            }
            if "rf" in values:
                _rain(values, stamp)
            history.append((float(stamp), values))
            stamp += period
        if served and start <= served["ts"] < end:
            history.append(
                (
                    float(served["ts"]),
                    {key: served[key] for key in served if key in VIEWER_COLUMNS},
                )
            )
        return history

    async def handle_viewer_details(self, request: web.Request) -> web.Response:
        """A device page: today's values (GET) or a range from the form (POST)."""
        if (refusal := self._viewer_refusal(request)) is not None:
            return refusal
        # Page times: the page's clock read as UTC (page time = UTC + offset)
        if request.method == "GET":
            device_id = request.query.get("deviceid", "")
            today = (datetime.now(timezone.utc) + VIEWER_UTC_OFFSET).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            start, end, area = today, today + timedelta(days=1), "day"
        else:
            form = await request.post()
            device_id = str(form.get("deviceid", ""))
            try:
                start, end = (
                    datetime.strptime(
                        f"{form.get(name, '')} +0000", "%d.%m.%Y %H:%M %z"
                    )
                    for name in ("from", "to")
                )
            except ValueError:
                return web.Response(status=400, text="Bad Request")
            area = str(form.get("area", "day"))
        model = (TEST_DEVICES.get(device_id) or {}).get("model")
        columns = [
            key
            for key in VIEWER_COLUMNS
            if key in (TEST_DEVICES.get(device_id) or {}).get("measurement", {})
            and key not in VIEWER_NOT_SHOWN
        ]
        rows = []
        if device_id in TEST_DEVICES:
            utc_start, utc_end = (
                (moment - VIEWER_UTC_OFFSET).timestamp() for moment in (start, end)
            )
            rows = [
                (stamp, [_viewer_cell(model, key, values.get(key)) for key in columns])
                for stamp, values in reversed(
                    self.viewer_history(device_id, utc_start, utc_end)
                )
            ]
        earliest = (
            self.viewer_earliest(device_id) if device_id in TEST_DEVICES else start
        )
        return web.Response(
            text=_viewer_details(device_id, columns, rows, start, end, area, earliest),
            content_type="text/html",
        )

    def viewer_earliest(self, device_id: str) -> datetime:
        """The earliest date a device's page offers (page clock), as the real
        site's: 90 days back at the day's start, 18 months for the Pro types,
        2014 for the unlimited ones."""
        kind = int(device_id[:2], 16)
        if kind in VIEWER_UNLIMITED_TYPES:
            return VIEWER_EARLIEST
        days = VIEWER_PRO_DAYS if kind in VIEWER_PRO_TYPES else VIEWER_STANDARD_DAYS
        today = (datetime.now(timezone.utc) + VIEWER_UTC_OFFSET).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return today - timedelta(days=days)

    async def handle_register(self, request: web.Request) -> web.Response:
        """Handle device registration."""
        try:
            data = await request.json()
            device_id = data.get("deviceid", "").strip().upper()

            if device_id in TEST_DEVICES:
                _LOGGER.info("Register: Device %s registered successfully", device_id)
                return web.json_response({"success": True, "deviceid": device_id})
            else:
                _LOGGER.warning("Register: Device %s not found", device_id)
                return web.json_response(
                    {"success": False, "error": "Device not found"}, status=404
                )

        except Exception as err:  # noqa: BLE001 - mock server safety net
            _LOGGER.error("Register Error: %s", err)
            return web.json_response({"success": False, "error": str(err)}, status=500)

    async def handle_health(self, request: web.Request) -> web.Response:
        """Health check endpoint."""
        return web.json_response(
            {
                "status": "healthy",
                "devices": list(TEST_DEVICES.keys()),
                "device_count": len(TEST_DEVICES),
                "mode": self.state.mode,
            }
        )

    async def start(self) -> None:
        """Start the mock API server."""
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "0.0.0.0", self.port)
        await self.site.start()

        _LOGGER.info("=" * 70)
        _LOGGER.info("Mock Mobile Alerts API Server started")
        _LOGGER.info("=" * 70)
        _LOGGER.info("Server running on: http://0.0.0.0:%d", self.port)
        _LOGGER.info("Health check: http://localhost:%d/health", self.port)
        _LOGGER.info("")
        _LOGGER.info("Available test devices:")
        for device_id, device_info in TEST_DEVICES.items():
            _LOGGER.info(
                "  - %s: %s",
                device_id,
                device_info.get("name", "Unknown"),
            )
        _LOGGER.info("")
        _LOGGER.info("Configure Home Assistant to use this mock server:")
        _LOGGER.info(
            "  export MOBILE_ALERTS_API_URL=http://localhost:%d/api/pv1/device/lastmeasurement",
            self.port,
        )
        _LOGGER.info("")
        _LOGGER.info("Fault injection, e.g.:")
        _LOGGER.info(
            '  curl -X POST localhost:%d/control -d \'{"mode": "http500"}\'',
            self.port,
        )
        _LOGGER.info("  curl localhost:%d/requests", self.port)
        _LOGGER.info("")
        _LOGGER.info(
            "Web viewer for phone ID %s: export MOBILE_ALERTS_WEB_URL=http://localhost:%d",
            VIEWER_PHONE_ID,
            self.port,
        )
        _LOGGER.info("=" * 70)

    async def stop(self) -> None:
        """Stop the mock API server."""
        if self.runner:
            await self.runner.cleanup()
            _LOGGER.info("Mock API Server stopped")


async def run_server(port: int = 8888) -> None:
    """Run the mock API server."""
    server = MockAPIServer(port=port)
    await server.start()

    # Handle shutdown gracefully
    def signal_handler(signum: int, frame: Any) -> None:
        _LOGGER.info("Received signal %d, shutting down...", signum)
        asyncio.create_task(server.stop())
        sys.exit(0)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # Keep server running
    try:
        await asyncio.sleep(float("inf"))
    except KeyboardInterrupt:
        await server.stop()


def main() -> None:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Mock Mobile Alerts API Server for testing"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("MOCK_API_PORT", "8888")),
        help="Port to run the server on (default: 8888)",
    )
    args = parser.parse_args()

    asyncio.run(run_server(port=args.port))


if __name__ == "__main__":
    main()
