"""Tests for reading a phone's device list from the web viewer (web_viewer.py).

The parser is tested on invented pages shaped like the real site's; the
client over HTTP against tests/mock_api_server.py (fixture ``mock_api``).
"""

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mobile_alerts import web_viewer
from custom_components.mobile_alerts.web_viewer import (
    PhoneSensor,
    UnknownPhoneIdError,
    WebViewerError,
    async_fetch_phone_sensors,
    parse_sensor_list,
)
from tests.mock_api_server import VIEWER_PHONE_ID, VIEWER_SENSORS

MENU = """<div class="navbar"><a href="/">Mobile Alerts</a>
<a href="/Home/SensorsOverview?phoneid=111122223333">Sensors</a>
<a href="/Home/Actions?phoneid=111122223333">Actions</a></div>"""


def _sensor(href: str, name: str) -> str:
    return f"""<div class="sensor"> <div class="sensor-header"> <h3> <a href="{href}">{name}</a> </h3>
<div class="sensor-component"> <h5>Temperatur</h5> <h4>21,3 C</h4> </div> </div> </div>"""


def _details(device_id: str) -> str:
    return (
        f"/Home/MeasurementDetails?deviceid={device_id}"
        "&amp;vendorid=00000000-0000-0000-0000-000000000000&amp;appbundle=x.y"
    )


def _page(*content: str) -> str:
    return "<html><body>" + "\n".join(content) + "</body></html>"


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_names_and_ids_from_sensor_headers():
    """Name = link text (entities decoded, spaces collapsed), ID upper case."""
    page = _page(
        MENU,
        _sensor(_details("0a0005ac99d1"), "K&#252;che"),
        _sensor(_details("0A0005AC99D2"), "\n   Wohnzimmer / Sofa &amp; Co\n"),
        _sensor(_details("0A0005AC99D3"), "<span>Gar</span>ten"),
        _sensor(_details("0A0005AC99D4"), ""),
    )

    assert parse_sensor_list(page) == [
        PhoneSensor("0A0005AC99D1", "Küche"),
        PhoneSensor("0A0005AC99D2", "Wohnzimmer / Sofa & Co"),
        PhoneSensor("0A0005AC99D3", "Garten"),
        PhoneSensor("0A0005AC99D4", ""),
    ]


def test_odd_links_are_ignored():
    """Only links to a sensor's details with a 12 hex digit ID count, once each."""
    page = _page(
        MENU,
        _sensor(_details("0A0005AC99D1"), "First"),
        _sensor(_details("0A0005AC99D1"), "Same device again"),
        _sensor(_details("0A0005AC99"), "Too short"),
        _sensor(_details("0A0005AC99ZZ"), "Not hex"),
        _sensor("/Home/MeasurementDetails?vendorid=x", "No ID"),
        _sensor("/Home/Other?deviceid=0A0005AC99D5", "Other page"),
        _sensor("/home/measurementdetails?deviceid=0A0005AC99D6", "Lower case path"),
    )

    assert parse_sensor_list(page) == [
        PhoneSensor("0A0005AC99D1", "First"),
        PhoneSensor("0A0005AC99D6", "Lower case path"),
    ]


def test_overview_without_sensors():
    """The overview of a phone without sensors: an empty list."""
    assert parse_sensor_list(_page(MENU, "<p>No sensors</p>")) == []


def test_start_page_means_unknown_phone_id():
    """The start page again (wrong phone ID): no sensors, the form."""
    page = _page(
        '<div class="navbar"><a href="/">Mobile Alerts</a></div>',
        '<p class="text-danger">Die angegebene Phone ID ist unbekannt</p>',
        '<form action="/" method="post"><input id="phoneid" name="phoneid" '
        'type="number" value="" /></form>',
    )

    with pytest.raises(UnknownPhoneIdError):
        parse_sensor_list(page)


@pytest.mark.parametrize(
    "page",
    [
        "",
        "Service Unavailable",
        _page("<h1>Our new dashboard</h1>", '<a href="/">Home</a>'),
    ],
)
def test_changed_page(page):
    """Neither a sensor list nor the form: the website changed."""
    with pytest.raises(WebViewerError, match="unexpected page"):
        parse_sensor_list(page)


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


async def test_fetch_from_viewer(hass: HomeAssistant, mock_api):
    """Start page, then the form: the phone's sensors, as a browser."""
    sensors = await async_fetch_phone_sensors(hass, VIEWER_PHONE_ID)

    assert {sensor.device_id: sensor.name for sensor in sensors} == VIEWER_SENSORS
    log = list(mock_api.state.web_requests)
    # The mock refuses requests without a browser User-Agent
    assert [(entry["method"], entry["browser"]) for entry in log] == [
        ("GET", True),
        ("POST", True),
    ]
    assert len(mock_api.state.requests) == 0  # no API request


async def test_fetch_unknown_phone_id(hass: HomeAssistant, mock_api):
    """A phone ID the website doesn't know."""
    with pytest.raises(UnknownPhoneIdError):
        await async_fetch_phone_sensors(hass, "999")


@pytest.mark.parametrize(
    ("web", "message"),
    [
        ("blocked", "HTTP 403: the website refused the request"),
        ("down", "HTTP 503"),
        ("changed", "unexpected page"),
    ],
)
async def test_fetch_failures(hass: HomeAssistant, mock_api, web, message):
    """Website refused, down or changed: WebViewerError."""
    mock_api.state.web = web

    with pytest.raises(WebViewerError, match=message):
        await async_fetch_phone_sensors(hass, VIEWER_PHONE_ID)


async def test_fetch_unreachable(hass: HomeAssistant, mock_api, monkeypatch):
    """No connection: WebViewerError."""
    monkeypatch.setattr(web_viewer, "WEB_URL", "http://127.0.0.1:9")

    with pytest.raises(WebViewerError, match="connection failed"):
        await async_fetch_phone_sensors(hass, VIEWER_PHONE_ID)


async def test_fetch_timeout(hass: HomeAssistant, mock_api, monkeypatch):
    """No answer in time: WebViewerError."""
    monkeypatch.setattr(web_viewer, "REQUEST_TIMEOUT", 0)

    with pytest.raises(WebViewerError, match="no answer within"):
        await async_fetch_phone_sensors(hass, VIEWER_PHONE_ID)
