"""Tests for the config flows: the hub with its first device, and Add device.

Here the device ID way; choosing from the phone ID: tests/test_phone_flow.py.
Devices are read from tests/mock_api_server.py (fixture ``mock_api``).
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.config_flow import (
    DeviceSubentryFlow,
    MobileAlertsConfigFlow,
)
from custom_components.mobile_alerts.const import (
    CONF_MODEL_ID,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    HUB_TITLE,
    HUB_UNIQUE_ID,
    LEGACY_ENTRY_VERSION,
    SUBENTRY_DEVICE,
    SUBENTRY_GATEWAY,
)
from custom_components.mobile_alerts.device import DEVICE_MODELS
from custom_components.mobile_alerts.gateway_flow import GatewaySubentryFlow
from custom_components.mobile_alerts.models import Reading
from tests.setup_helpers import (
    entity_id_for,
    hub_entry,
    poll,
    setup_hub,
    setup_yaml,
    start_add_device,
    subentry_for,
    ui_entry,
)

MANIFEST = json.loads(
    (
        Path(__file__).parent.parent / "custom_components/mobile_alerts/manifest.json"
    ).read_text(encoding="utf-8")
)
ROOM_CLIMATE = "090005AC99E3"  # MA10230, recognized without a question
PRESSURE = "090005AC99E4"  # MA10238
WATER = "107EEEB46F02"  # MA10300 or MA10350: the model question
THERMO_HYGRO = "090005AC99E2"  # MA10300 by its values and sensor type (09)
UNKNOWN = "FFFFFFFFFFFF"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub's coordinator after each test."""


async def _start_hub_flow(hass: HomeAssistant):
    """Add the integration, choose "Enter a device ID"."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    if result["type"] is not FlowResultType.MENU:
        return result
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "device"}
    )


async def test_flows_start_with_menu(hass: HomeAssistant, mock_api):
    """Both flows offer the device ID and the phone ID.

    Setting up Mobile Alerts also offers a gateway first, or nothing yet.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["device", "phone", "add_gateway", "later"]

    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    result = await start_add_device(hass, entry, way=None)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["device", "phone"]


async def test_set_up_later(hass: HomeAssistant, mock_api):
    """Nothing yet: the hub without devices; the cloud isn't asked."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "later"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == HUB_UNIQUE_ID
    assert entry.title == HUB_TITLE
    assert dict(entry.subentries) == {}
    assert entry.state is ConfigEntryState.LOADED
    await poll(hass, mock_api)
    assert not mock_api.state.requests

    result = await start_add_device(hass, entry, way="device")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
    )
    await hass.async_block_till_done()
    assert subentry_for(entry, ROOM_CLIMATE).data[CONF_MODEL_ID] == "MA10230"


# ---------------------------------------------------------------------------
# The hub with its first device
# ---------------------------------------------------------------------------


async def test_hub_with_first_device(hass: HomeAssistant, mock_api):
    """Adding the integration creates the hub, the device as its subentry."""
    result = await _start_hub_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE.lower(), CONF_NAME: "Living"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.version == CONFIG_ENTRY_VERSION
    assert entry.unique_id == HUB_UNIQUE_ID
    assert entry.title == HUB_TITLE
    assert dict(entry.data) == {}
    (subentry,) = entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_DEVICE
    assert subentry.title == "Living"
    assert subentry.unique_id == ROOM_CLIMATE
    assert dict(subentry.data) == {
        CONF_DEVICE_ID: ROOM_CLIMATE,
        CONF_MODEL_ID: "MA10230",
    }
    assert entry.state is ConfigEntryState.LOADED
    assert (
        hass.states.get(entity_id_for(hass, f"{ROOM_CLIMATE}t1")).state != "unavailable"
    )
    # The dialog's: the hub's setup uses its reading
    assert [r["deviceids"] for r in mock_api.state.requests] == [[ROOM_CLIMATE]]


async def test_device_name_defaults_to_model(hass: HomeAssistant, mock_api):
    """Without a name, the device is named after its model."""
    result = await _start_hub_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
    )
    await hass.async_block_till_done()

    (subentry,) = result["result"].subentries.values()
    assert subentry.title == DEVICE_MODELS["MA10230"]["display_name"]


async def test_hub_asks_for_ambiguous_model(hass: HomeAssistant, mock_api):
    """Models with the same values: the user chooses."""
    result = await _start_hub_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: WATER, CONF_NAME: "Basement"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "select_model"
    assert result["description_placeholders"] == {"device_id": f"Basement ({WATER})"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL_ID: "MA10350"}
    )
    await hass.async_block_till_done()

    (subentry,) = result["result"].subentries.values()
    assert subentry.title == "Basement"
    assert subentry.data[CONF_MODEL_ID] == "MA10350"
    entity_id_for(hass, f"{WATER}water")


async def test_only_one_hub(hass: HomeAssistant, mock_api):
    """A second hub can't be added; devices go into the existing one.

    "single_config_entry": Home Assistant hides "Add entry" and refuses
    another "Add integration" with its own message.
    """
    await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))

    result = await _start_hub_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"
    assert MANIFEST["single_config_entry"] is True


async def test_leftover_entry_blocks_hub(hass: HomeAssistant, mock_api):
    """A leftover entry (e.g. from ha_mobilealerts) has to be deleted first.

    Its repair notice says so (foreign_config_entry).
    """
    MockConfigEntry(
        domain=DOMAIN, version=LEGACY_ENTRY_VERSION, title="Old", data={}
    ).add_to_hass(hass)

    result = await _start_hub_flow(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_only_one_hub_dialog(hass: HomeAssistant, mock_api):
    """A second "Add integration" while the first is open: a message."""
    first = await _start_hub_flow(hass)
    assert first["type"] is FlowResultType.FORM

    second = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert second["type"] is FlowResultType.ABORT
    assert second["reason"] == "already_in_progress"


@pytest.mark.parametrize(
    ("device_id", "mode", "error"),
    [
        ("", "ok", "invalid_device_id"),
        ("  ", "ok", "invalid_device_id"),
        ("090005AC99", "ok", "invalid_device_id_format"),
        (UNKNOWN, "ok", "device_not_found"),
        (ROOM_CLIMATE, "http500", "api_error"),
        (ROOM_CLIMATE, "http429", "api_error"),
    ],
)
async def test_hub_flow_errors(hass: HomeAssistant, mock_api, device_id, mode, error):
    """Problems with the device ID or the cloud show on the form."""
    mock_api.state.mode = mode
    result = await _start_hub_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: device_id}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def test_unexpected_error(hass: HomeAssistant, mock_api):
    """A bug while reading the device shows a generic error."""
    result = await _start_hub_flow(hass)

    with patch(
        "custom_components.mobile_alerts.api.MobileAlertsApi.async_fetch",
        side_effect=RuntimeError("boom"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
        )

    assert result["errors"] == {"base": "unknown_error"}


async def test_device_without_values(hass: HomeAssistant, mock_api):
    """A device the cloud knows but without current values can't be recognized."""
    result = await _start_hub_flow(hass)

    def without_values(device):
        return Reading(device_id=device["deviceid"], measurement={})

    with patch(
        "custom_components.mobile_alerts.models.Reading.from_cloud",
        side_effect=without_values,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
        )

    assert result["errors"] == {"base": "device_offline_no_data"}


async def test_device_in_unconverted_old_entry(hass: HomeAssistant, mock_api):
    """A 2.x entry that wasn't converted (yet) still owns its device."""
    entry = await setup_hub(hass, (PRESSURE, "MA10238"))
    ui_entry(ROOM_CLIMATE, "MA10230").add_to_hass(hass)  # after the migration ran

    result = await start_add_device(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
    )

    assert result["errors"] == {"base": "already_configured"}


async def test_device_in_yaml(hass: HomeAssistant, mock_api):
    """A YAML device: remove it there first (both would provide its entities)."""
    await setup_yaml(hass, [{"device_id": ROOM_CLIMATE, "name": "Y", "type": "t1"}])
    result = await _start_hub_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: ROOM_CLIMATE}
    )

    assert result["errors"] == {"base": "yaml_configured"}


# ---------------------------------------------------------------------------
# Add device
# ---------------------------------------------------------------------------


async def test_add_device(hass: HomeAssistant, mock_api):
    """Add device creates a subentry; its entities appear.

    One request, the dialog's: the hub adds the device with its reading.
    """
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    mock_api.state.requests.clear()

    result = await start_add_device(hass, entry)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "device"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: PRESSURE, CONF_NAME: "Hall"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = subentry_for(entry, PRESSURE)
    assert subentry.title == "Hall"
    assert dict(subentry.data) == {CONF_DEVICE_ID: PRESSURE, CONF_MODEL_ID: "MA10238"}
    assert hass.states.get(entity_id_for(hass, f"{PRESSURE}ap")).state != "unavailable"
    assert (
        hass.states.get(entity_id_for(hass, f"{ROOM_CLIMATE}t1")).state != "unavailable"
    )
    assert [r["deviceids"] for r in mock_api.state.requests] == [[PRESSURE]]


async def test_add_device_asks_for_ambiguous_model(hass: HomeAssistant, mock_api):
    """Add device asks for the model like the first device."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    mock_api.state.requests.clear()

    result = await start_add_device(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: WATER}
    )
    assert result["step_id"] == "select_model"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_MODEL_ID: "MA10300"}
    )
    await hass.async_block_till_done()

    subentry = subentry_for(entry, WATER)
    assert subentry.title == DEVICE_MODELS["MA10300"]["display_name"]
    assert subentry.data[CONF_MODEL_ID] == "MA10300"
    assert hass.states.get(entity_id_for(hass, f"{WATER}t2")).state != "unavailable"
    assert [r["deviceids"] for r in mock_api.state.requests] == [[WATER]]


@pytest.mark.parametrize(
    ("device_id", "error"),
    [(ROOM_CLIMATE, "already_configured"), (PRESSURE, "yaml_configured")],
)
async def test_add_device_already_configured(
    hass: HomeAssistant, mock_api, device_id, error
):
    """Devices in the hub or in YAML are refused."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    await setup_yaml(hass, [{"device_id": PRESSURE, "name": "Y", "type": "ap"}])

    result = await start_add_device(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: device_id}
    )

    assert result["errors"] == {"base": error}


async def test_add_device_only_on_the_hub(hass: HomeAssistant):
    """2.x device entries get no Add device (nor Add gateway)."""
    assert MobileAlertsConfigFlow.async_get_supported_subentry_types(hub_entry()) == {
        SUBENTRY_DEVICE: DeviceSubentryFlow,
        SUBENTRY_GATEWAY: GatewaySubentryFlow,
    }
    assert (
        MobileAlertsConfigFlow.async_get_supported_subentry_types(
            ui_entry(ROOM_CLIMATE, "MA10230")
        )
        == {}
    )


# ---------------------------------------------------------------------------
# Change a device
async def test_model_from_sensor_type(hass: HomeAssistant, mock_api):
    """The device ID's sensor type rules out models of other types.

    MA10300, MA10350 and MA10700 send the same values; 09 is the MA10300's.
    """
    result = await _start_hub_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: THERMO_HYGRO}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = result["result"].subentries.values()
    assert subentry.data[CONF_MODEL_ID] == "MA10300"


# ---------------------------------------------------------------------------


async def _start_reconfigure(hass: HomeAssistant, entry, device_id: str):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE),
        context={
            "source": SOURCE_RECONFIGURE,
            "subentry_id": subentry_for(entry, device_id).subentry_id,
        },
    )


def _model_choices(result) -> list[str]:
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_MODEL_ID)
    return list(schema[key].container)


async def test_change_model_and_name(hass: HomeAssistant, mock_api):
    """A wrong model choice can be corrected; the entities follow."""
    entry = await setup_hub(hass, (WATER, "MA10300"))

    result = await _start_reconfigure(hass, entry, WATER)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert _model_choices(result) == ["MA10300", "MA10350", "MA10700"]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Basement", CONF_MODEL_ID: "MA10350"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = subentry_for(entry, WATER)
    assert subentry.title == "Basement"
    assert subentry.data[CONF_MODEL_ID] == "MA10350"
    assert hass.states.get(entity_id_for(hass, f"{WATER}water")).state != "unavailable"


async def test_change_model_choices_by_sensor_type(hass: HomeAssistant, mock_api):
    """The model choices are narrowed by the sensor type, too."""
    entry = await setup_hub(hass, (THERMO_HYGRO, "MA10300"))

    result = await _start_reconfigure(hass, entry, THERMO_HYGRO)

    assert _model_choices(result) == ["MA10300"]


async def test_change_offline_device_without_model(hass: HomeAssistant, mock_api):
    """No current values and no known model: only the name can change."""
    entry = await setup_hub(hass, (ROOM_CLIMATE, "MA10230"))
    hass.config_entries.async_update_subentry(
        entry,
        subentry_for(entry, ROOM_CLIMATE),
        data={CONF_DEVICE_ID: UNKNOWN},
    )
    await hass.async_block_till_done()

    result = await _start_reconfigure(hass, entry, ROOM_CLIMATE)
    assert list(result["data_schema"].schema) == [CONF_NAME]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Old"}
    )

    assert result["reason"] == "reconfigure_successful"
    assert subentry_for(entry, ROOM_CLIMATE).title == "Old"


async def test_change_name_of_device_without_model(hass: HomeAssistant, mock_api):
    """A device without a model (from before 2.0): the model is offered but
    not preset, so changing the name doesn't set one."""
    entry = hub_entry((WATER, "MA10300"))
    entry.add_to_hass(hass)
    subentry = subentry_for(entry, WATER)
    hass.config_entries.async_update_subentry(
        entry, subentry, data={CONF_DEVICE_ID: WATER, "type": "t1"}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await _start_reconfigure(hass, entry, WATER)
    assert _model_choices(result) == ["MA10300", "MA10350", "MA10700"]
    model_key = next(k for k in result["data_schema"].schema if k == CONF_MODEL_ID)
    assert not isinstance(model_key, vol.Required)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Basement"}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    subentry = subentry_for(entry, WATER)
    assert subentry.title == "Basement"
    assert dict(subentry.data) == {CONF_DEVICE_ID: WATER, "type": "t1"}

    result = await _start_reconfigure(hass, entry, WATER)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_NAME: "Basement", CONF_MODEL_ID: "MA10350"}
    )
    await hass.async_block_till_done()
    assert subentry_for(entry, WATER).data[CONF_MODEL_ID] == "MA10350"


async def test_model_choices_when_reading_fails_unexpectedly(
    hass: HomeAssistant, mock_api
):
    """An unexpected error reading the device: the form still opens, with
    the device's own model."""
    entry = hub_entry((ROOM_CLIMATE, "MA10230"))
    entry.add_to_hass(hass)  # not loaded: the device is read for the choices

    with patch.object(MobileAlertsApi, "async_fetch", side_effect=KeyError("x")):
        result = await _start_reconfigure(hass, entry, ROOM_CLIMATE)

    assert result["type"] is FlowResultType.FORM
    assert _model_choices(result) == ["MA10230"]
