"""Tests for adding devices from the phone ID (both flows).

The device list comes from the mock web viewer, the readings from the mock
API (tests/mock_api_server.py, fixture ``mock_api``).
"""

import logging
from datetime import timedelta
from types import MappingProxyType
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState, ConfigSubentry
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.const import (
    CONF_DEVICES,
    CONF_MODEL_ID,
    CONF_PHONE_ID,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from tests.mock_api_server import (
    TEST_DEVICES,
    VIEWER_DEAD_DEVICE,
    VIEWER_PHONE_ID,
    VIEWER_SENSORS,
)
from tests.setup_helpers import (
    entity_id_for,
    hub_entry,
    setup_hub,
    setup_yaml,
    start_add_device,
    subentry_for,
)

ROOM_CLIMATE = "090005AC99E3"  # MA10230 "Wohnzimmer / Sofa"
PRESSURE = "090005AC99E4"  # MA10238 "Büro & Werkstatt"
WIND = "0B0005AC99E6"  # MA10660 "Dach Wind"
VOLTAGE = "180005AC99E7"  # MA10101 or MA10870 "Kühltruhe Strom"
WATER = "107EEEB46F02"  # MA10300 or MA10350 "Keller Wasser"
THERMO_HYGRO = "090005AC99E2"  # MA10300 by its sensor type (09) "Küche"
UNSUPPORTED = "0F0005AC99F1"  # "Neuer Sensor"
SUPPORTED = [device_id for device_id in VIEWER_SENSORS if device_id in TEST_DEVICES]
SUPPORTED.remove(UNSUPPORTED)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


async def _hub_flow_phone_step(hass: HomeAssistant):
    """Add the integration, choose "Choose from my phone ID"."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "phone"}
    )


def _subentry(device_id: str, model_id: str) -> ConfigSubentry:
    return ConfigSubentry(
        data=MappingProxyType({CONF_DEVICE_ID: device_id, CONF_MODEL_ID: model_id}),
        subentry_type=SUBENTRY_DEVICE,
        title=f"Dev {device_id}",
        unique_id=device_id,
    )


def _options(result) -> dict[str, str]:
    """The select step's devices: id -> label."""
    selector = result["data_schema"].schema[CONF_DEVICES]
    return {option["value"]: option["label"] for option in selector.config["options"]}


def _preselected(result) -> list[str]:
    key = next(iter(result["data_schema"].schema))
    return key.description["suggested_value"]


# ---------------------------------------------------------------------------
# The hub from the phone ID
# ---------------------------------------------------------------------------


async def test_hub_from_phone_id(hass: HomeAssistant, mock_api):
    """Choose 3 of the list: the hub with 3 devices named as in the app.

    One web viewer fetch and one API request for the list; the hub's setup
    uses the readings of that request.
    """
    result = await _hub_flow_phone_step(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "phone"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )

    assert result["step_id"] == "select"
    options = _options(result)
    assert list(options) == SUPPORTED  # in the website's order
    assert options[ROOM_CLIMATE].startswith(
        f"Wohnzimmer / Sofa · {ROOM_CLIMATE} · MA10230 · "
    )
    assert f" · {WATER} · MA10300 / MA10350 / MA10700 · " in options[WATER]
    assert _preselected(result) == SUPPORTED  # all reported just now
    assert result["description_placeholders"] == {
        "no_data": f"Alte Station ({VIEWER_DEAD_DEVICE})",
        "unsupported": f"Neuer Sensor ({UNSUPPORTED})",
    }
    assert [len(mock_api.state.web_requests), len(mock_api.state.requests)] == [2, 1]
    assert mock_api.state.requests[0]["deviceids"] == [
        device_id for device_id in VIEWER_SENSORS
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICES: [WIND, ROOM_CLIMATE, PRESSURE]}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    assert [
        (subentry.unique_id, subentry.title, dict(subentry.data))
        for subentry in entry.subentries.values()
    ] == [
        (
            ROOM_CLIMATE,
            "Wohnzimmer / Sofa",
            {CONF_DEVICE_ID: ROOM_CLIMATE, CONF_MODEL_ID: "MA10230"},
        ),
        (
            PRESSURE,
            "Büro & Werkstatt",
            {CONF_DEVICE_ID: PRESSURE, CONF_MODEL_ID: "MA10238"},
        ),
        (WIND, "Dach Wind", {CONF_DEVICE_ID: WIND, CONF_MODEL_ID: "MA10660"}),
    ]
    assert len(mock_api.state.web_requests) == 2
    assert len(mock_api.state.requests) == 1  # the list's
    for unique_id in (f"{ROOM_CLIMATE}t1", f"{PRESSURE}ap", f"{WIND}ws"):
        assert hass.states.get(entity_id_for(hass, unique_id)).state != "unavailable"


async def test_model_from_sensor_type(hass: HomeAssistant, mock_api):
    """The device ID's sensor type rules out models of other types."""
    result = await _hub_flow_phone_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICES: [THERMO_HYGRO]}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = result["result"].subentries.values()
    assert subentry.data[CONF_MODEL_ID] == "MA10300"


async def test_ambiguous_models_asked_one_by_one(hass: HomeAssistant, mock_api):
    """Each device with several matching models gets the model question."""
    result = await _hub_flow_phone_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICES: [WATER, ROOM_CLIMATE, VOLTAGE]}
    )

    # In list order, with the name from the app
    assert result["step_id"] == "select_model"
    assert result["description_placeholders"] == {
        "device_id": f"Kühltruhe Strom ({VOLTAGE})"
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL_ID: "MA10870"}
    )
    assert result["step_id"] == "select_model"
    assert result["description_placeholders"] == {
        "device_id": f"Keller Wasser ({WATER})"
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL_ID: "MA10350"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert [
        (subentry.unique_id, subentry.data[CONF_MODEL_ID])
        for subentry in result["result"].subentries.values()
    ] == [(ROOM_CLIMATE, "MA10230"), (VOLTAGE, "MA10870"), (WATER, "MA10350")]
    entity_id_for(hass, f"{VOLTAGE}ac_power")
    entity_id_for(hass, f"{WATER}water")


async def test_stale_devices_not_preselected(hass: HomeAssistant, mock_api):
    """Offered, but not preselected: no report in the last 24 hours."""
    mock_api.state.stale.add(WIND)

    result = await _hub_flow_phone_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )

    assert WIND in _options(result)
    assert WIND not in _preselected(result)
    assert len(_preselected(result)) == len(SUPPORTED) - 1


@pytest.mark.parametrize("user_input", [{CONF_DEVICES: []}, {}])
async def test_choose_nothing(hass: HomeAssistant, mock_api, user_input):
    """At least one device; an emptied list is not the preselection."""
    result = await _hub_flow_phone_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["step_id"] == "select"
    assert result["errors"] == {"base": "select_at_least_one"}


async def test_spaces_in_phone_id(hass: HomeAssistant, mock_api):
    """Spaces (e.g. pasted in groups) don't matter."""
    spaced = " ".join(VIEWER_PHONE_ID[i : i + 4] for i in range(0, 12, 4))
    result = await _hub_flow_phone_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: f" {spaced} "}
    )

    assert result["step_id"] == "select"


@pytest.mark.parametrize(
    ("phone_id", "web", "mode", "error"),
    [
        ("12345678901a", "ok", "ok", "invalid_phone_id"),
        ("12345678901", "ok", "ok", "invalid_phone_id"),
        ("1234567890123", "ok", "ok", "invalid_phone_id"),
        ("", "ok", "ok", "invalid_phone_id"),
        ("999999999999", "ok", "ok", "phone_unknown"),
        (VIEWER_PHONE_ID, "blocked", "ok", "web_viewer_error"),
        (VIEWER_PHONE_ID, "down", "ok", "web_viewer_error"),
        (VIEWER_PHONE_ID, "changed", "ok", "web_viewer_error"),
        (VIEWER_PHONE_ID, "ok", "http500", "api_error"),
    ],
)
async def test_phone_step_errors(
    hass: HomeAssistant, mock_api, phone_id, web, mode, error
):
    """Problems with the phone ID, the website or the API show on the form."""
    mock_api.state.web = web
    mock_api.state.mode = mode
    result = await _hub_flow_phone_step(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: phone_id}
    )

    assert result["step_id"] == "phone"
    assert result["errors"] == {"base": error}
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_device_id_works_when_website_fails(hass: HomeAssistant, mock_api):
    """The website refuses: entering the device ID still works."""
    mock_api.state.web = "blocked"
    result = await _hub_flow_phone_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    assert result["errors"] == {"base": "web_viewer_error"}
    hass.config_entries.flow.async_abort(result["flow_id"])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "device"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_phone_id_is_not_kept(hass: HomeAssistant, mock_api, caplog):
    """The phone ID is in no log line, no entry and no flow state."""
    with caplog.at_level(logging.DEBUG):
        mock_api.state.web = "blocked"
        result = await _hub_flow_phone_step(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
        )
        mock_api.state.web = "ok"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
        )
        flow = hass.config_entries.flow._progress[result["flow_id"]]
        assert VIEWER_PHONE_ID not in repr(vars(flow))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICES: [ROOM_CLIMATE]}
        )
        await hass.async_block_till_done()

    assert "Could not read the device list" in caplog.text  # logged, without it
    assert VIEWER_PHONE_ID not in caplog.text
    assert VIEWER_PHONE_ID not in repr(result["result"].as_dict())


# ---------------------------------------------------------------------------
# Add devices to the hub from the phone ID
# ---------------------------------------------------------------------------


async def test_add_offers_only_new_devices(hass: HomeAssistant, mock_api):
    """Devices in the hub or in YAML are not offered and not read."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    await setup_yaml(hass, [{"device_id": PRESSURE, "name": "Y", "type": "ap"}])
    before = len(mock_api.state.requests)

    result = await start_add_device(hass, entry, way="phone")
    assert result["step_id"] == "phone"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )

    options = _options(result)
    assert ROOM_CLIMATE not in options
    assert PRESSURE not in options
    assert len(options) == len(SUPPORTED) - 2
    (request,) = list(mock_api.state.requests)[before:]
    assert ROOM_CLIMATE not in request["deviceids"]
    assert PRESSURE not in request["deviceids"]


async def test_add_several_devices(hass: HomeAssistant, mock_api):
    """Several devices at once: added with the list's readings, no reload."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    coordinator = entry.runtime_data.coordinator
    before = len(mock_api.state.requests)

    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICES: [WIND, PRESSURE, WATER]}
    )
    assert result["step_id"] == "select_model"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL_ID: "MA10350"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "devices_added"
    assert result["description_placeholders"] == {
        "count": "3",
        "devices": "Büro & Werkstatt, Dach Wind, Keller Wasser",
    }
    assert subentry_for(entry, WATER).data[CONF_MODEL_ID] == "MA10350"
    assert subentry_for(entry, WIND).title == "Dach Wind"
    assert len(mock_api.state.requests) == before + 1  # the list's
    assert entry.runtime_data.coordinator is coordinator
    for unique_id in (f"{ROOM_CLIMATE}t1", f"{PRESSURE}ap", f"{WIND}ws"):
        assert hass.states.get(entity_id_for(hass, unique_id)).state != "unavailable"


async def test_add_one_device(hass: HomeAssistant, mock_api):
    """One device: created like with the device ID."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICES: [WIND]}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Dach Wind"
    assert subentry_for(entry, WIND).data[CONF_MODEL_ID] == "MA10660"


async def test_dialog_open_too_long(hass: HomeAssistant, mock_api, freezer):
    """The list stayed open longer than a poll interval: its readings are too
    old, the hub reads the new device itself."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    before = len(mock_api.state.requests)
    freezer.tick(timedelta(minutes=10, seconds=1))
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICES: [WIND]}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The hub's request for it (a poll may follow: the clock jumped)
    assert mock_api.state.requests[before]["deviceids"] == [WIND]
    assert hass.states.get(entity_id_for(hass, f"{WIND}ws")).state != "unavailable"


async def test_device_added_meanwhile_in_another_dialog(hass: HomeAssistant, mock_api):
    """A listed device was added meanwhile (another dialog): choosing it is
    refused and it's no longer listed; nothing was added."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    hass.config_entries.async_add_subentry(entry, _subentry(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICES: [PRESSURE, WIND]}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "already_configured"}
    assert WIND not in _options(result)
    assert PRESSURE in _options(result)
    assert len(entry.subentries) == 2  # Wohnzimmer, Dach Wind


async def test_device_added_while_model_question_open(hass: HomeAssistant, mock_api):
    """A chosen device added meanwhile (while the model question was open):
    only the others are added, and the message names only those."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICES: [PRESSURE, WIND, WATER]}
    )
    assert result["step_id"] == "select_model"
    hass.config_entries.async_add_subentry(entry, _subentry(WIND, "MA10660"))
    await hass.async_block_till_done(wait_background_tasks=True)

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL_ID: "MA10350"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert result["reason"] == "devices_added"
    assert result["description_placeholders"]["count"] == "2"
    assert "Dach Wind" not in result["description_placeholders"]["devices"]
    assert subentry_for(entry, WIND).title == f"Dev {WIND}"  # the other one
    assert subentry_for(entry, WATER).data[CONF_MODEL_ID] == "MA10350"


async def test_phone_devices_unexpected_error(hass: HomeAssistant, mock_api):
    """An unexpected error reading the phone's devices: a form error."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    result = await start_add_device(hass, entry, way="phone")

    with patch.object(MobileAlertsApi, "async_fetch", side_effect=KeyError("x")):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown_error"}


async def test_all_devices_already_added(hass: HomeAssistant, mock_api):
    """Nothing new on the phone: an error, not an empty list."""
    entry = hub_entry(*((device_id, "MA10100") for device_id in VIEWER_SENSORS))
    entry.add_to_hass(hass)

    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )

    assert result["errors"] == {"base": "no_new_devices"}


async def test_only_devices_that_cant_be_added(hass: HomeAssistant, mock_api):
    """Only devices without data or unsupported ones left: an error."""
    entry = hub_entry(*((device_id, "MA10100") for device_id in SUPPORTED))
    entry.add_to_hass(hass)

    result = await start_add_device(hass, entry, way="phone")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_PHONE_ID: VIEWER_PHONE_ID}
    )

    assert result["errors"] == {"base": "no_addable_devices"}
