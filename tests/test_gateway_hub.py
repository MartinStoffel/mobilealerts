"""Tests for gateways in the hub (3.1): "Add gateway", uploads, removal.

The gateways are tests/mock_gateway.py on 127.0.0.1 (UDP config, uploads
through their proxy, data kept until confirmed); the cloud is
tests/mock_api_server.py (polling and forwarded uploads).
"""

import asyncio
import contextlib
import dataclasses
import itertools
import json
import logging
import socket
import struct
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigSubentry,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType, InvalidData
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components import mobile_alerts
from custom_components.mobile_alerts import (
    config_flow,
    coordinator,
    gateway_flow,
    gateways,
    restore,
)
from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.const import (
    DOMAIN,
    HUB_TITLE,
    HUB_UNIQUE_ID,
    SUBENTRY_DEVICE,
    SUBENTRY_GATEWAY,
)
from custom_components.mobile_alerts.coordinator import HeardSensors
from custom_components.mobile_alerts.device import (
    DEVICE_MODELS,
    find_models_for_sensor_type,
)
from custom_components.mobile_alerts.gateways import (
    FORWARD_URL_ENV,
    GATEWAY_UDP_PORT_ENV,
    GatewaySettings,
)
from custom_components.mobile_alerts.local import gateway
from custom_components.mobile_alerts.local.decoder import (
    NOT_CONNECTED,
    OUT_OF_RANGE,
    decode_block,
    decode_blocks,
)
from custom_components.mobile_alerts.local.gateway import GatewayConfig, ProxySetting
from custom_components.mobile_alerts.local.proxy import PROXY_SERVERS
from custom_components.mobile_alerts.restore import (
    CHECK_TIME,
    MAX_RESTARTS,
    RETRY_INTERVAL,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from tests import mock_gateway
from tests.mock_gateway import (
    OLD_BLOCK,
    MockGateways,
    build_config,
    damaged_block,
    neighbour_blocks,
    saved_proxy,
    sensor_block,
    temperature_word,
    type09_block,
)
from tests.registry_helpers import device_subentries, get_device
from tests.setup_helpers import entity_id_for, hub_entry, poll, setup_hub, ui_entry

GW1 = "0A1B2C3D4E01"
GW2 = "0A1B2C3D4E02"
LOCAL = "127.0.0.1"
SENSOR = "090005AC99E2"  # MA10300 (t1, t2, h): type 09
OFF = ProxySetting(enabled=False, host="192.168.1.1", port=8080)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def _unload(unload_all):
    """Stop the hub and the proxy servers after each test."""


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """UDP retries every 50 ms; short waits."""
    monkeypatch.setattr(gateway, "_RESEND_SECONDS", 0.05)
    monkeypatch.setattr(gateway, "_SETTLE_SECONDS", 0.01)
    monkeypatch.setattr(gateway_flow, "DISCOVERY_SECONDS", 0.3)
    monkeypatch.setattr(gateway_flow, "SET_SECONDS", 3.0)
    monkeypatch.setattr(gateway_flow, "UPLOAD_SECONDS", 1.0)
    monkeypatch.setattr(gateways, "ANSWER_SECONDS", 0.5)
    # A delayed save waits for the loop's clock, which tests don't move on
    monkeypatch.setattr(restore, "SAVE_DELAY", 0)
    # Uploads after a restore count at once (the loop's clock again)
    monkeypatch.setattr(restore, "CHECK_GRACE", 0)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind((LOCAL, 0))
        return sock.getsockname()[1]


@pytest.fixture
async def lan(
    socket_enabled: None, mock_api, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[MockGateways]:
    """Two gateways; the integration talks to them and forwards to the mock."""
    mock = MockGateways.with_gateways(
        # In Home Assistant's network: no warning in "Add gateway"
        build_config(GW1, ip=LOCAL, netmask="255.0.0.0"),
        build_config(
            GW2,
            ip="127.0.0.2",
            netmask="255.0.0.0",
            name="Garage",
            use_proxy=True,
            proxy_host="192.168.1.10",
            saved=saved_proxy(False, "192.168.1.1", 8080),
        ),
        reboot_seconds=0.1,
    )
    port = await mock.start(LOCAL)
    monkeypatch.setenv(GATEWAY_UDP_PORT_ENV, str(port))
    monkeypatch.setenv(
        FORWARD_URL_ENV,
        MobileAlertsApi.API_URL.replace(
            "/api/pv1/device/lastmeasurement", "/gateway/put"
        ),
    )
    monkeypatch.setattr(
        gateways, "async_discovery_targets", AsyncMock(return_value=[LOCAL])
    )
    yield mock
    mock.stop()


def gateway_config(lan: MockGateways, gateway_id: str) -> GatewayConfig:
    return GatewayConfig.from_bytes(bytes(lan.gateway(gateway_id).config))


async def start_add_gateway(hass: HomeAssistant, entry) -> FlowResult:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_GATEWAY), context={"source": SOURCE_USER}
    )


async def configure(hass: HomeAssistant, result: FlowResult, data=None) -> FlowResult:
    return await hass.config_entries.subentries.async_configure(result["flow_id"], data)


async def submit_settings(
    hass: HomeAssistant, result: FlowResult, port: int, *, forward: bool = True
) -> FlowResult:
    """Submit the settings step; wait for the gateway; the step after."""
    assert result["step_id"] == "settings", result
    result = await configure(
        hass, result, {"proxy_host": LOCAL, "proxy_port": port, "forward": forward}
    )
    if not forward:
        assert result["step_id"] == "confirm_no_forward"
        result = await configure(hass, result, {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS, result
    await hass.async_block_till_done()
    result = await configure(hass, result)
    await hass.async_block_till_done()  # the hub takes the new gateway
    return result


async def add_gateway(
    hass: HomeAssistant, entry, gateway_id: str = GW1, *, forward: bool = True
) -> tuple[FlowResult, int]:
    """Add a gateway found by the search; returns the result and the port."""
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    assert result["step_id"] == "discover", result
    result = await configure(hass, result, {"gateway": gateway_id})
    port = free_port()
    return await submit_settings(hass, result, port, forward=forward), port


@pytest.mark.timeout(60)  # it used to loop without end
async def test_hub_stopped_while_adding_gateway(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """The hub stops while the dialog is open: an error, the gateway untouched."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})
    assert result["step_id"] == "settings"
    await hass.config_entries.async_unload(entry.entry_id)

    result = await configure(
        hass, result, {"proxy_host": LOCAL, "proxy_port": free_port(), "forward": True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    assert result["errors"] == {"base": "hub_not_loaded"}
    assert not lan.gateway(GW1).config[114]  # its proxy setting untouched


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "fails",
    [
        "async_get_proxy_server",  # at once: before it waited for anything
        "async_set_proxy",  # later: while the dialog shows its progress
    ],
)
async def test_unexpected_error_adding_gateway(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fails: str,
) -> None:
    """An unexpected error setting the gateway up: the form again, no gateway."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})
    monkeypatch.setattr(gateway_flow, fails, AsyncMock(side_effect=RuntimeError))

    result = await configure(
        hass, result, {"proxy_host": LOCAL, "proxy_port": free_port(), "forward": True}
    )
    if fails == "async_set_proxy":
        assert result["type"] is FlowResultType.SHOW_PROGRESS, result
        await hass.async_block_till_done()
        result = await configure(hass, result)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    assert result["errors"] == {"base": "unknown_error"}
    assert "Unexpected error setting up the gateway" in caplog.text
    assert not [
        s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_GATEWAY
    ]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert not hass.data[DOMAIN].get(PROXY_SERVERS)  # none left running


async def test_first_setup_with_gateway(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Mobile Alerts set up with a gateway: the hub with it, no devices yet.

    The same steps as "Add gateway"; then what it hears can be added.
    """
    port = free_port()

    async def step(result: FlowResult, data=None) -> FlowResult:
        return await hass.config_entries.flow.async_configure(result["flow_id"], data)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await step(result, {"next_step_id": "add_gateway"})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "add_gateway"  # its own texts
    assert result["menu_options"] == ["discover", "manual"]
    result = await step(result, {"next_step_id": "discover"})
    result = await step(result, {"gateway": GW1})
    assert result["step_id"] == "settings", result
    result = await step(
        result, {"proxy_host": LOCAL, "proxy_port": port, "forward": True}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS, result
    await hass.async_block_till_done()
    result = await step(result)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    entry = result["result"]
    assert entry.unique_id == HUB_UNIQUE_ID
    assert entry.title == HUB_TITLE
    (subentry,) = entry.subentries.values()
    assert subentry.subentry_type == SUBENTRY_GATEWAY
    assert subentry.unique_id == GW1
    assert subentry.title == "Gateway 803D4E01"
    assert GatewaySettings.from_data(subentry.data).proxy_port == port
    assert entry.state is ConfigEntryState.LOADED
    assert gateway_device(hass, entry) is not None
    # The hub takes the gateway's data; nothing is asked from the cloud
    await hear(lan, type09_block(NEIGHBOUR, int(time.time()), 1, 21.4, 19.0, 40))
    await hass.async_block_till_done()
    assert entry.runtime_data.heard.count(GW1, dt_util.utcnow() - timedelta(1)) == 1
    assert not mock_api.state.requests
    result = await start_add_device(hass, entry)
    assert result["menu_options"] == ["device", "phone", "gateway"]


def gateway_subentry(entry):
    (subentry,) = [
        s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_GATEWAY
    ]
    return subentry


# --- Add gateway -----------------------------------------------------------


async def test_add_gateway(hass: HomeAssistant, lan: MockGateways, mock_api) -> None:
    """The gateway sends to Home Assistant; the original is kept twice."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))

    result, port = await add_gateway(hass, entry)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    subentry = gateway_subentry(entry)
    assert subentry.unique_id == GW1
    assert subentry.title == "Gateway 803D4E01"
    assert GatewaySettings.from_data(subentry.data) == GatewaySettings(
        gateway_id=GW1,
        host=LOCAL,
        server="www.data199.com",
        proxy_host=LOCAL,
        proxy_port=port,
        forward=True,
        original=OFF,
    )
    config = gateway_config(lan, GW1)
    assert config.proxy == ProxySetting(enabled=True, host=LOCAL, port=port)
    assert config.saved_proxy == OFF  # for python-mobilealerts and its forks
    # The boot-up message went through Home Assistant on to the cloud
    await lan.async_wait_uploads()
    assert (GW1, "00", 15, 200) in lan.uploads
    assert [u["identify"][-2:] for u in mock_api.state.gateway_uploads] == ["00"]


async def test_settings_defaults(hass: HomeAssistant, lan: MockGateways) -> None:
    """Home Assistant's address toward the gateway, port 8099, forwarding on."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW2})

    assert result["step_id"] == "settings"
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
    }
    # The test network's address (pytest-homeassistant mocks the source IP)
    assert suggested == {
        "proxy_host": "10.10.10.10",
        "proxy_port": 8099,
        "forward": True,
    }
    assert result["description_placeholders"] == {
        "gateway": f"Garage · 803D4E02 · {LOCAL}",
        "proxy": "on, 192.168.1.10:8080",
        "original": "off, 192.168.1.1:8080",
        "network": "127.0.0.0/8",
    }


async def test_saved_original_used(hass: HomeAssistant, lan: MockGateways) -> None:
    """A gateway left pointing at another proxy: its saved original is kept."""
    entry = await setup_hub(hass)
    before = gateway_config(lan, GW2).raw

    result, _ = await add_gateway(hass, entry, GW2)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["title"] == "Garage (803D4E02)"
    assert GatewaySettings.from_data(gateway_subentry(entry).data).original == OFF
    after = gateway_config(lan, GW2)
    assert after.saved_proxy == OFF
    assert after.raw[49:114] == before[49:114]  # kept byte for byte


async def test_readings_reach_entities(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """An upload updates the device's entities at once, entity IDs unchanged."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    temperature = entity_id_for(hass, f"{SENSOR}t1")
    await add_gateway(hass, entry)
    requests = len(mock_api.state.requests)

    confirmed = await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()) + 5, 7, 23.4, 18.5, 61)
    )
    await hass.async_block_till_done()

    assert confirmed
    assert hass.states.get(temperature).state == "23.4"
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}h")).state == "61.0"
    assert entity_id_for(hass, f"{SENSOR}t1") == temperature
    assert len(mock_api.state.requests) == requests  # no poll needed
    assert mock_api.state.gateway_uploads[-1]["bytes"] == 64


async def test_unconfirmed_data_used_once(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Cloud down: no confirmation, the values are used; sent again, not again."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    temperature = entity_id_for(hass, f"{SENSOR}t1")
    await add_gateway(hass, entry)
    changes = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: (
            changes.append(event.data["new_state"].state)
            if event.data["entity_id"] == temperature
            else None
        ),
    )
    now = int(time.time()) + 5

    mock_api.state.gateway = "http500"
    assert not await lan.upload(GW1, type09_block(SENSOR, now, 7, 23.4, 18.5, 61))
    await hass.async_block_till_done()
    assert hass.states.get(temperature).state == "23.4"

    mock_api.state.gateway = "ok"
    assert await lan.upload(GW1, type09_block(SENSOR, now + 60, 8, 24.0, 18.5, 61))
    await hass.async_block_till_done()

    assert mock_api.state.gateway_uploads[-1]["bytes"] == 128  # sent again
    assert changes == ["23.4", "24.0"]


async def test_forward_off(hass: HomeAssistant, lan: MockGateways, mock_api) -> None:
    """Forwarding off: asked again, then confirmed by Home Assistant itself."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))

    result, _ = await add_gateway(hass, entry, forward=False)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert gateway_subentry(entry).data["forward"] is False
    assert await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()), 7, 20.0, 15.0, 50)
    )
    assert list(mock_api.state.gateway_uploads) == []


async def test_no_message_puts_original_back(
    hass: HomeAssistant, lan: MockGateways
) -> None:
    """No boot-up message through Home Assistant: the original goes back."""
    lan.boot_message = False
    entry = await setup_hub(hass)
    before = gateway_config(lan, GW1)

    result, _ = await add_gateway(hass, entry)

    assert result["step_id"] == "settings"
    assert result["errors"] == {"base": "no_upload"}
    after = gateway_config(lan, GW1)
    assert after.proxy == OFF
    assert after.raw == before.raw  # the kept copy is gone again too
    assert not [
        s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_GATEWAY
    ]


async def test_retry_after_failure(hass: HomeAssistant, lan: MockGateways) -> None:
    """The settings form comes back filled in; a second try can work."""
    lan.boot_message = False
    entry = await setup_hub(hass)
    result, port = await add_gateway(hass, entry)
    assert result["errors"] == {"base": "no_upload"}
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
    }
    assert suggested == {"proxy_host": LOCAL, "proxy_port": port, "forward": True}

    lan.boot_message = True
    result = await submit_settings(hass, result, port)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result


async def test_setting_not_taken(hass: HomeAssistant, lan: MockGateways) -> None:
    """A gateway that ignores the setting: error, gateway unchanged."""
    lan.take_settings = False
    entry = await setup_hub(hass)
    before = gateway_config(lan, GW1)

    result, _ = await add_gateway(hass, entry)

    assert result["errors"] == {"base": "not_taken"}
    assert gateway_config(lan, GW1).raw == before.raw


async def test_gateway_gone_before_writing(
    hass: HomeAssistant, lan: MockGateways
) -> None:
    """Found, then no answer: error, nothing written."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})
    lan.lose = 1000

    result = await submit_settings(hass, result, free_port())

    assert result["errors"] == {"base": "no_answer"}
    assert 4 not in [command for command, _ in lan.commands]


async def test_put_back_fails(
    hass: HomeAssistant, lan: MockGateways, caplog: pytest.LogCaptureFixture
) -> None:
    """The gateway stops answering after taking the setting: told so."""
    lan.boot_message = False
    lan.reboot_seconds = 60
    entry = await setup_hub(hass)

    result, _ = await add_gateway(hass, entry)

    assert result["errors"] == {"base": "put_back_failed"}
    assert "Couldn't write the original proxy setting" in caplog.text


async def test_port_in_use(hass: HomeAssistant, lan: MockGateways) -> None:
    """The port can't be used: error, the gateway isn't touched."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        result = await submit_settings(hass, result, sock.getsockname()[1])

    assert result["errors"] == {"base": "port_in_use"}
    assert [command for command, _ in lan.commands if command != 1] == []


@pytest.mark.parametrize("proxy_host", ["", "a b", "h" * 65, "hä"])
async def test_invalid_address(
    hass: HomeAssistant, lan: MockGateways, proxy_host: str
) -> None:
    """Addresses the gateway can't store are refused in the form."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})

    result = await configure(
        hass, result, {"proxy_host": proxy_host, "proxy_port": 8099, "forward": True}
    )

    assert result["errors"] == {"proxy_host": "invalid_proxy_host"}
    assert 4 not in [command for command, _ in lan.commands]


@pytest.mark.parametrize("port", [0, 65536])
async def test_invalid_port(hass: HomeAssistant, lan: MockGateways, port: int) -> None:
    """The port field takes only ports the gateway can store."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})

    with pytest.raises(InvalidData):
        await configure(
            hass, result, {"proxy_host": LOCAL, "proxy_port": port, "forward": True}
        )


async def test_manual_address(hass: HomeAssistant, lan: MockGateways) -> None:
    """Enter the IP address: the gateway there is used."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "manual"})
    assert result["step_id"] == "manual"
    assert result["errors"] == {}

    result = await configure(hass, result, {"host": " 127.0.0.1 "})

    assert result["step_id"] == "settings"
    assert result["description_placeholders"]["gateway"].endswith(LOCAL)


async def test_manual_nobody_there(hass: HomeAssistant, lan: MockGateways) -> None:
    """No gateway at the address: error."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "manual"})

    result = await configure(hass, result, {"host": "127.0.0.2"})

    assert result["errors"] == {"base": "no_answer"}
    # The texts name the address and the port asked
    assert result["description_placeholders"] == {
        "host": "127.0.0.2",
        "port": str(lan.transport.get_extra_info("sockname")[1]),
    }


async def test_manual_not_an_address(hass: HomeAssistant, lan: MockGateways) -> None:
    """A host name (looked up while Home Assistant waits) or IPv6: refused."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "manual"})

    for host in ("gateway.local", "no such host", "::1", "127.0.0"):
        result = await configure(hass, result, {"host": host})
        assert result["errors"] == {"base": "invalid_host"}, host

    assert lan.commands == []


async def test_search_finds_nothing(
    hass: HomeAssistant, lan: MockGateways, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody answers the search: the address form, saying so once."""
    monkeypatch.setattr(
        gateways, "async_discovery_targets", AsyncMock(return_value=["127.0.0.2"])
    )
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)

    result = await configure(hass, result, {"next_step_id": "discover"})

    assert result["step_id"] == "manual"
    assert result["errors"] == {"base": "none_found"}
    result = await configure(hass, result, {"host": LOCAL})
    assert result["step_id"] == "settings"


async def test_added_gateway_not_offered(
    hass: HomeAssistant, lan: MockGateways
) -> None:
    """A gateway already added isn't listed, and can't be added again."""
    entry = await setup_hub(hass)
    await add_gateway(hass, entry)

    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    options = result["data_schema"].schema["gateway"].config["options"]
    assert [option["value"] for option in options] == [GW2]

    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "manual"})
    result = await configure(hass, result, {"host": LOCAL})  # GW1 answers first
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_hub_not_loaded(hass: HomeAssistant, lan: MockGateways) -> None:
    """Gateways are added while the hub runs (its proxy takes their data)."""
    entry = await setup_hub(hass)
    await hass.config_entries.async_unload(entry.entry_id)

    result = await start_add_gateway(hass, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "hub_not_loaded"


async def test_other_network_warned_once(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Home Assistant's address outside the gateway's network: warned once.

    The gateway reaches it only through a router; another address is warned
    about again.
    """
    lan.gateway(GW1).config[:] = build_config(GW1)  # 192.168.1.50/24
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})
    assert result["description_placeholders"]["network"] == "192.168.1.0/24"
    port = free_port()

    for host in (LOCAL, "10.0.0.9", LOCAL):
        result = await configure(
            hass, result, {"proxy_host": host, "proxy_port": port, "forward": True}
        )
        assert result["step_id"] == "settings", result
        assert result["errors"] == {"base": "other_network"}

    result = await submit_settings(hass, result, port)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result


@pytest.mark.parametrize(
    ("config", "host", "outside"),
    [
        (build_config(GW1), "192.168.1.20", False),
        (build_config(GW1), "192.168.2.20", True),
        (build_config(GW1), "homeassistant.local", False),
        (build_config(GW1), "fe80::1", False),
        (
            build_config(
                GW1, use_dhcp=False, fixed_ip="10.1.2.3", netmask="255.255.0.0"
            ),
            "10.1.9.9",
            False,
        ),
        (
            build_config(
                GW1, use_dhcp=False, fixed_ip="10.1.2.3", netmask="255.255.0.0"
            ),
            "192.168.1.20",
            True,
        ),
        # A netmask that isn't one: no network, no warning
        (build_config(GW1, netmask="255.0.255.0"), "10.0.0.1", False),
    ],
)
def test_outside_gateway_network(config: bytes, host: str, outside: bool) -> None:
    """Addresses (not names) outside the gateway's own address and netmask."""
    assert gateway_flow._outside(GatewayConfig.from_bytes(config), host) is outside


# --- The hub with gateways -------------------------------------------------


def stored_settings(
    port: int, host: str = LOCAL, *, forward: bool = True
) -> GatewaySettings:
    """GW1 as "Add gateway" stores it, pointing at port."""
    return GatewaySettings(
        gateway_id=GW1,
        host=host,
        server="www.data199.com",
        proxy_host=LOCAL,
        proxy_port=port,
        forward=forward,
        original=OFF,
    )


def _gateway_subentry(settings: GatewaySettings) -> ConfigSubentry:
    """The subentry "Add gateway" creates for these settings."""
    return ConfigSubentry(
        data=MappingProxyType(settings.as_data()),
        subentry_type=SUBENTRY_GATEWAY,
        title="Gateway 803D4E01",
        unique_id=settings.gateway_id,
    )


def point_at(lan: MockGateways, port: int) -> None:
    """GW1 sends its data to Home Assistant on this port."""
    config = lan.gateway(GW1).config
    config[114] = 1
    config[115:180] = LOCAL.encode().ljust(65, b"\0")
    config[180:182] = port.to_bytes(2, "big")


async def _setup_hub_with_gateway(
    hass: HomeAssistant,
    lan: MockGateways,
    port: int,
    options=None,
    host=LOCAL,
    *,
    forward: bool = True,
):
    """A hub stored with a gateway subentry, the gateway pointing at port.

    host: the gateway's address as stored.
    """
    entry = hub_entry((SENSOR, "MA10300"))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options or {})
    hass.config_entries.async_add_subentry(
        entry, _gateway_subentry(stored_settings(port, host, forward=forward))
    )
    point_at(lan, port)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_hub_takes_gateway_data_at_start(
    hass: HomeAssistant, lan: MockGateways, caplog: pytest.LogCaptureFixture
) -> None:
    """A stored gateway's uploads are taken from the hub's start on.

    The test forwards to the mock cloud: a warning says so.
    """
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port)
    assert f"because {FORWARD_URL_ENV} is set (testing aid only)" in caplog.text

    assert await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()) + 5, 3, 25.5, 19.0, 40)
    )
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state == "25.5"


async def test_hub_starts_with_port_in_use(
    hass: HomeAssistant, lan: MockGateways, caplog: pytest.LogCaptureFixture
) -> None:
    """The port is in use: a repair notice, the hub still reads the cloud.

    Once the port is free, a reload takes the gateway's data.
    """
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        port = sock.getsockname()[1]
        entry = await _setup_hub_with_gateway(hass, lan, port)

        assert entry.state is ConfigEntryState.LOADED
        assert "Can't take the data of gateway 0A1B2C3D4E01" in caplog.text
        issue = issue_for(hass, f"proxy_port_in_use_{GW1}")
        assert issue.translation_key == "proxy_port_in_use"
        assert issue.severity is ir.IssueSeverity.ERROR
        assert issue.translation_placeholders["gateway"] == "803D4E01"
        assert issue.translation_placeholders["port"] == str(port)
        assert issue.translation_placeholders["error"]

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert issue_for(hass, f"proxy_port_in_use_{GW1}") is None
    assert await lan.upload(GW1, type09_block(SENSOR, int(time.time()) + 5, 3, 1, 1, 1))


async def test_port_notice_goes_with_the_gateway(
    hass: HomeAssistant, lan: MockGateways, hass_storage: dict[str, Any]
) -> None:
    """The port notice goes when the gateway is removed, or the hub unloads."""
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        entry = await _setup_hub_with_gateway(hass, lan, sock.getsockname()[1])
        assert issue_for(hass, f"proxy_port_in_use_{GW1}") is not None
        await hass.config_entries.async_unload(entry.entry_id)
        assert issue_for(hass, f"proxy_port_in_use_{GW1}") is None
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert issue_for(hass, f"proxy_port_in_use_{GW1}") is not None

        hass.config_entries.async_remove_subentry(
            entry, gateway_subentry(entry).subentry_id
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_for(hass, f"proxy_port_in_use_{GW1}") is None
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state != "unavailable"
    # Restored; its uploads can't reach Home Assistant: nothing to watch
    await wait_saved(hass)
    assert stored_gateways(hass_storage) == {}


async def test_unloaded_hub_stops_taking_data(
    hass: HomeAssistant, lan: MockGateways
) -> None:
    """After the hub unloads, the gateway's uploads are refused."""
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port)

    await hass.config_entries.async_unload(entry.entry_id)

    assert not await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()), 3, 25.5, 19.0, 40)
    )
    assert lan.uploads[-1][3] == 403


async def test_remove_gateway_restores_it(
    hass: HomeAssistant, lan: MockGateways, caplog: pytest.LogCaptureFixture
) -> None:
    """Removing the gateway gives it back its original setting, kept copy cleared."""
    caplog.set_level(logging.INFO)
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    before = gateway_config(lan, GW1)
    await add_gateway(hass, entry)
    assert gateway_config(lan, GW1).proxy.enabled

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_config(lan, GW1).raw == before.raw
    assert "has its original proxy setting back" in caplog.text
    assert entry.state is ConfigEntryState.LOADED
    # Its data goes straight to the cloud again, not through Home Assistant
    uploads = len(lan.uploads)
    await lan.upload(GW1, type09_block(SENSOR, int(time.time()), 3, 1.0, 1.0, 1))
    assert len(lan.uploads) == uploads


async def test_delete_hub_restores_gateways(
    hass: HomeAssistant, lan: MockGateways
) -> None:
    """Deleting Mobile Alerts gives its gateways their original setting back."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    before = gateway_config(lan, GW1)
    await add_gateway(hass, entry)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_config(lan, GW1).raw == before.raw


async def test_restore_leaves_changed_setting(
    hass: HomeAssistant, lan: MockGateways, caplog: pytest.LogCaptureFixture
) -> None:
    """A gateway set to another proxy meanwhile keeps that setting."""
    caplog.set_level(logging.INFO)
    entry = await setup_hub(hass)
    await add_gateway(hass, entry)
    lan.gateway(GW1).config[114] = 0  # proxy turned off, e.g. in the app
    changed = gateway_config(lan, GW1).raw

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_config(lan, GW1).raw == changed
    assert "its setting stays as it is" in caplog.text


# --- Restore whatever happens (Step 15a) -------------------------------------


def issue_for(hass: HomeAssistant, issue_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


async def wait_saved(hass: HomeAssistant) -> None:
    """Let saves of the gateway list happen (no delay in the tests: fast)."""
    await asyncio.sleep(0)
    await hass.async_block_till_done()


def stored_gateways(hass_storage: dict[str, Any]) -> dict[str, Any]:
    return hass_storage[STORAGE_KEY]["data"]["gateways"]


async def retry(hass: HomeAssistant) -> None:
    """The time for the next try has come."""
    async_fire_time_changed(
        hass, dt_util.utcnow() + RETRY_INTERVAL + timedelta(seconds=1)
    )
    await hass.async_block_till_done(wait_background_tasks=True)


async def checked(hass: HomeAssistant) -> None:
    """A restored gateway's uploads have been watched long enough."""
    async_fire_time_changed(hass, dt_util.utcnow() + CHECK_TIME + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)


async def upload(lan: MockGateways, value: float) -> bool:
    return await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()) + 5, 3, value, 19.0, 40)
    )


def reboots(lan: MockGateways) -> int:
    return sum(1 for command, _ in lan.commands if command == 5)


async def test_restart_lost_restarted_again(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The restart command after the restore got lost: an upload shows it.

    The gateway is restarted again, and its uploads are passed on meanwhile.
    """
    caplog.set_level(logging.INFO)
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    lan.ignore_reboots = 1
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert gateway_config(lan, GW1).proxy == OFF  # stored, not running with it
    forwarded = len(mock_api.state.gateway_uploads)
    restarts = reboots(lan)

    assert await upload(lan, 1.5)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(mock_api.state.gateway_uploads) == forwarded + 1
    assert f"Gateway {GW1} still sends its data to Home Assistant" in caplog.text
    assert reboots(lan) == restarts + 1
    uploads = len(lan.uploads)
    await upload(lan, 2.5)
    assert len(lan.uploads) == uploads  # straight to the cloud now
    await wait_saved(hass)
    assert GW1 in stored_gateways(hass_storage)  # until the watch is over
    await checked(hass)
    await wait_saved(hass)
    assert stored_gateways(hass_storage) == {}
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert not hass.data[DOMAIN][PROXY_SERVERS]  # nothing to pass on any more


async def test_gateway_that_doesnt_restart(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Still no restart after MAX_RESTARTS: the notice, retries every 10 minutes."""
    caplog.set_level(logging.INFO)
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    lan.ignore_reboots = 1000
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    for value in range(MAX_RESTARTS):
        assert await upload(lan, value)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None
    assert caplog.text.count("it didn't restart with its setting") == MAX_RESTARTS
    assert await upload(lan, 10.0)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_for(hass, f"gateway_not_restored_{GW1}") is not None
    assert f"after {MAX_RESTARTS} restarts" in caplog.text
    restarts = reboots(lan)
    assert await upload(lan, 11.0)  # passed on, no restart until the retry
    await hass.async_block_till_done(wait_background_tasks=True)
    assert reboots(lan) == restarts

    lan.ignore_reboots = 0
    await retry(hass)
    assert reboots(lan) == restarts + 1
    await checked(hass)

    assert reboots(lan) == restarts + 1  # no retry while it's watched
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None
    assert f"Gateway {GW1} is restored after all" in caplog.text


async def test_new_address_while_watched(
    hass: HomeAssistant, lan: MockGateways, mock_api, hass_storage: dict[str, Any]
) -> None:
    """An upload from a new address while it's watched: tried there at once.

    The watch ends: a failing try leaves it listed, with the notice.
    """
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    restorer = await restore.async_get_restorer(hass)
    lan.lose = 1000

    restorer.async_seen(GW1, "127.0.0.5")
    await checked(hass)
    await wait_saved(hass)

    assert GW1 in stored_gateways(hass_storage)
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is not None
    lan.lose = 0
    await retry(hass)
    await checked(hass)
    await wait_saved(hass)
    assert stored_gateways(hass_storage) == {}
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None


async def test_upload_right_after_restore(
    hass: HomeAssistant, lan: MockGateways, mock_api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upload within CHECK_GRACE may come while it restarts: no restart."""
    monkeypatch.setattr(restore, "CHECK_GRACE", 30.0)
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    lan.ignore_reboots = 1
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    restarts = reboots(lan)

    assert await upload(lan, 1.5)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert reboots(lan) == restarts


async def test_added_again_while_watched(
    hass: HomeAssistant, lan: MockGateways, mock_api, hass_storage: dict[str, Any]
) -> None:
    """Restored, then added again before the watch is over: it stays listed."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert gateway_config(lan, GW1).proxy == OFF

    result, _ = await add_gateway(hass, entry)
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await checked(hass)
    await wait_saved(hass)

    assert GW1 in stored_gateways(hass_storage)
    assert gateway_config(lan, GW1).proxy.enabled


@pytest.mark.parametrize("forward", [True, False], ids=["forwarded", "not forwarded"])
async def test_restore_fails_then_works(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    caplog: pytest.LogCaptureFixture,
    forward: bool,
) -> None:
    """Not restored: its data goes on to the cloud, a repair notice, tried again.

    Also when its data didn't go on to the cloud before: with its original
    setting it does.
    """
    caplog.set_level(logging.INFO)
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    _, port = await add_gateway(hass, entry, forward=forward)
    lan.lose = 1000

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"Couldn't give gateway {GW1} its original proxy setting "
        "(off, 192.168.1.1:8080) back: gateway 0A1B2C3D4E01 didn't answer"
    ) in caplog.text
    issue = issue_for(hass, f"gateway_not_restored_{GW1}")
    assert issue.translation_key == "gateway_not_restored"
    assert issue.translation_placeholders == {
        "gateway": "803D4E01",
        "host": LOCAL,
        "original": "off, 192.168.1.1:8080",
        "proxy": f"{LOCAL}:{port}",
    }
    # Its data goes on to the cloud, confirmed, but not into the hub
    t1 = entity_id_for(hass, f"{SENSOR}t1")
    before = hass.states.get(t1).state
    forwarded = len(mock_api.state.gateway_uploads)
    commands = len(lan.commands)
    assert await upload(lan, 1.5)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(mock_api.state.gateway_uploads) == forwarded + 1
    assert hass.states.get(t1).state == before
    assert len(lan.commands) == commands  # same address: not tried again now
    # Tried again only every 10 minutes, logged once
    caplog.clear()
    await retry(hass)
    assert "Couldn't give gateway" not in caplog.text
    assert gateway_config(lan, GW1).proxy.enabled

    lan.lose = 0
    await retry(hass)
    assert not gateway_config(lan, GW1).proxy.enabled
    await checked(hass)

    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None
    assert f"Gateway {GW1} is restored after all" in caplog.text
    uploads = len(lan.uploads)
    await upload(lan, 2.5)
    assert len(lan.uploads) == uploads  # straight to the cloud
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert not hass.data[DOMAIN][PROXY_SERVERS]  # nothing to pass on any more


async def test_removed_while_disabled(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Removed while the hub was disabled: restored when it's enabled again."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert gateway_config(lan, GW1).proxy.enabled  # nothing ran

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert not gateway_config(lan, GW1).proxy.enabled


async def test_disabled_hub_deleted(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Removed while disabled, then the hub deleted: restored then."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not gateway_config(lan, GW1).proxy.enabled


async def test_restore_at_start(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On the list, in no hub (e.g. Home Assistant stopped first): restored.

    At the address its uploads came from, as listed.
    """
    monkeypatch.setattr(
        gateways, "async_discovery_targets", AsyncMock(return_value=["127.0.0.4"])
    )
    port = free_port()
    point_at(lan, port)
    settings = stored_settings(port, "127.0.0.3")
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "gateways": {
                GW1: {"settings": settings.as_data(), "address": LOCAL},
                "0A1B2C3D4E09": {"settings": {"gateway_id": "x"}},  # unreadable
            }
        },
    }

    await setup_hub(hass, (SENSOR, "MA10300"))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not gateway_config(lan, GW1).proxy.enabled
    await checked(hass)
    await wait_saved(hass)

    assert stored_gateways(hass_storage) == {}


async def test_gateway_listed_with_upload_address(
    hass: HomeAssistant,
    lan: MockGateways,
    hass_storage: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its address changed (DHCP): restored where its uploads come from."""
    monkeypatch.setattr(
        gateways, "async_discovery_targets", AsyncMock(return_value=["127.0.0.4"])
    )
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port, host="127.0.0.3")
    await wait_saved(hass)
    assert stored_gateways(hass_storage) == {
        GW1: {"settings": stored_settings(port, "127.0.0.3").as_data(), "address": None}
    }
    assert await upload(lan, 1.5)
    await wait_saved(hass)
    assert stored_gateways(hass_storage) == {
        GW1: {
            "settings": stored_settings(port, "127.0.0.3").as_data(),
            "address": LOCAL,
        }
    }

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not gateway_config(lan, GW1).proxy.enabled
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None


async def test_moved_gateway_tried_at_once(
    hass: HomeAssistant, lan: MockGateways, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not found; then an upload from a new address: tried there at once."""
    monkeypatch.setattr(
        gateways, "async_discovery_targets", AsyncMock(return_value=["127.0.0.4"])
    )
    entry = await _setup_hub_with_gateway(hass, lan, free_port(), host="127.0.0.3")
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is not None

    assert await upload(lan, 1.5)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not gateway_config(lan, GW1).proxy.enabled
    await checked(hass)

    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None


async def test_restore_searches(hass: HomeAssistant, lan: MockGateways) -> None:
    """Not at its address, no upload: found by a search."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port(), host="127.0.0.3")

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert not gateway_config(lan, GW1).proxy.enabled


async def test_added_again_not_restored(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Not restored yet, then added again: no notice, not restored later."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    lan.lose = 1000
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is not None
    lan.lose = 0

    result, port = await add_gateway(hass, entry)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert GatewaySettings.from_data(gateway_subentry(entry).data).original == OFF
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None
    await retry(hass)
    assert gateway_config(lan, GW1).proxy == ProxySetting(True, LOCAL, port)
    assert await upload(lan, 3.5)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state == "3.5"
    # Removed again: restored from its new port
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert gateway_config(lan, GW1).proxy == OFF


async def test_dialog_takes_over_pending_restore(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Adding it again fails: the dialog has put its setting back, no notice."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    lan.lose = 1000
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    lan.lose = 0
    lan.boot_message = False

    result, _ = await add_gateway(hass, entry)

    assert result["errors"] == {"base": "no_upload"}
    assert gateway_config(lan, GW1).proxy == OFF
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None


async def test_restore_without_hub(
    hass: HomeAssistant, lan: MockGateways, hass_storage: dict[str, Any]
) -> None:
    """Mobile Alerts set up without a hub (e.g. YAML only): restored, too."""
    port = free_port()
    point_at(lan, port)
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "gateways": {
                GW1: {"settings": stored_settings(port).as_data(), "address": None}
            }
        },
    }

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_config(lan, GW1).proxy == OFF


async def test_delete_hub_restore_fails(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """The hub deleted, its gateway not reached: forwarded, tried again."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    await add_gateway(hass, entry)
    lan.lose = 1000

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_for(hass, f"gateway_not_restored_{GW1}") is not None
    assert await upload(lan, 1.5)  # forwarded and confirmed, without a hub
    lan.lose = 0
    await retry(hass)
    assert not gateway_config(lan, GW1).proxy.enabled
    await checked(hass)
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None


async def test_added_back_without_dialog(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Not restored yet, then its subentry is back without the dialog.

    No notice, not restored later, and its uploads are no longer passed on
    at the old port.
    """
    old_port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, old_port)
    lan.lose = 1000
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issue_for(hass, f"gateway_not_restored_{GW1}") is not None

    new_port = free_port()
    hass.config_entries.async_add_subentry(
        entry, _gateway_subentry(stored_settings(new_port))
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_for(hass, f"gateway_not_restored_{GW1}") is None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert set(hass.data[DOMAIN][PROXY_SERVERS]) == {new_port}
    lan.lose = 0
    await retry(hass)
    assert gateway_config(lan, GW1).proxy == ProxySetting(True, LOCAL, old_port)


async def test_added_back_while_trying(
    hass: HomeAssistant, lan: MockGateways, hass_storage: dict[str, Any]
) -> None:
    """Added back while a try waits for the gateway's answer: it stops."""
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port)
    lan.lose = 1000
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await asyncio.sleep(0.2)  # the try waits for an answer (fast: 0.5 s)

    hass.config_entries.async_add_subentry(
        entry, _gateway_subentry(stored_settings(port))
    )
    await hass.async_block_till_done()
    lan.lose = 0  # the try would get its answer now
    await hass.async_block_till_done(wait_background_tasks=True)
    await wait_saved(hass)

    assert gateway_config(lan, GW1).proxy == ProxySetting(True, LOCAL, port)
    assert GW1 in stored_gateways(hass_storage)


async def test_restored_once(hass: HomeAssistant, lan: MockGateways) -> None:
    """Asked twice while it's pending: no second try, one route."""
    restorer = await restore.async_get_restorer(hass)
    settings = stored_settings(free_port())
    lan.lose = 1000
    await restorer.async_restore(settings)
    await hass.async_block_till_done(wait_background_tasks=True)
    commands = len(lan.commands)

    await restorer.async_restore(settings)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(lan.commands) == commands


async def test_notice_names_upload_address(
    hass: HomeAssistant, lan: MockGateways, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not found: the notice names the address its uploads came from."""
    monkeypatch.setattr(
        gateways, "async_discovery_targets", AsyncMock(return_value=["127.0.0.4"])
    )
    entry = await _setup_hub_with_gateway(hass, lan, free_port(), host="127.0.0.3")
    assert await upload(lan, 1.5)
    lan.lose = 1000

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    issue = issue_for(hass, f"gateway_not_restored_{GW1}")
    assert issue.translation_placeholders["host"] == LOCAL


async def test_unlisted_gateway_restored_with_hub(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """The hub deleted without having been loaded since the list exists.

    Its gateways aren't listed (e.g. added before 3.1's list): restored all
    the same.
    """
    port = free_port()
    entry = hub_entry((SENSOR, "MA10300"))
    entry.add_to_hass(hass)
    hass.config_entries.async_add_subentry(
        entry, _gateway_subentry(stored_settings(port))
    )
    point_at(lan, port)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_config(lan, GW1).proxy == OFF


async def test_no_port_notice_after_removal(
    hass: HomeAssistant, lan: MockGateways, mock_api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The port turns out to be taken after the gateway was removed: no notice."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    release = asyncio.Event()

    async def port_taken(*args: Any, **kwargs: Any) -> None:
        await release.wait()
        raise OSError("in use")

    monkeypatch.setattr(mobile_alerts, "async_start_gateway", port_taken)
    hass.config_entries.async_add_subentry(
        entry, _gateway_subentry(stored_settings(free_port()))
    )
    for _ in range(5):
        await asyncio.sleep(0)  # the hub is starting the gateway
    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    for _ in range(5):
        await asyncio.sleep(0)

    release.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert issue_for(hass, f"proxy_port_in_use_{GW1}") is None


# --- Poll the cloud (hub option) ---------------------------------------------


async def set_poll_cloud(hass: HomeAssistant, entry, poll_cloud: bool) -> FlowResult:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_cloud": poll_cloud}
    )
    await hass.async_block_till_done()
    return result


async def test_poll_off_needs_gateway(hass: HomeAssistant, mock_api) -> None:
    """Without a gateway, polling can't be turned off."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    assert entry.supports_options
    leftover = ui_entry("090005AC99E1", "MA10100")  # 2.x, not converted
    leftover.add_to_hass(hass)
    assert not leftover.supports_options

    result = await set_poll_cloud(hass, entry, False)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_gateway"}
    assert entry.runtime_data.coordinator.polling
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_cloud": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"poll_cloud": True}


async def test_poll_off_only_gateways(
    hass: HomeAssistant, lan: MockGateways, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """Polling off: no cloud requests, the gateway updates the entities."""
    caplog.set_level(logging.INFO)
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    temperature = entity_id_for(hass, f"{SENSOR}t1")

    result = await set_poll_cloud(hass, entry, False)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"poll_cloud": False}
    assert entry.state is ConfigEntryState.LOADED  # no reload
    result = await hass.config_entries.options.async_init(entry.entry_id)
    (key,) = result["data_schema"].schema
    assert key.default() is False  # the dialog shows the choice
    hass.config_entries.options.async_abort(result["flow_id"])
    assert await poll(hass, mock_api) is None  # no request
    hass.config_entries.async_update_entry(entry, title="Renamed")  # a hub change
    await hass.async_block_till_done()
    assert caplog.text.count("Not reading the cloud at every update any more") == 1
    assert await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()) + 5, 9, 22.2, 18.5, 61)
    )
    await hass.async_block_till_done()
    assert hass.states.get(temperature).state == "22.2"

    requests = len(mock_api.state.requests)
    await set_poll_cloud(hass, entry, True)

    assert len(mock_api.state.requests) == requests + 1  # read at once
    assert "Reading the cloud at every update again" in caplog.text


async def test_poll_off_from_the_start(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Polling off: the cloud is read once when the hub starts, then no more."""
    entry = await _setup_hub_with_gateway(
        hass, lan, free_port(), options={"poll_cloud": False}
    )

    assert len(mock_api.state.requests) == 1
    assert not entry.runtime_data.coordinator.polling
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state != "unavailable"
    assert await poll(hass, mock_api) is None


async def test_poll_off_nothing_forwarded(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Polling off and the gateway doesn't pass its data on: no cloud read.

    The cloud has nothing new from the gateway (and may not be reachable at
    all): the devices wait for their next message.
    """
    entry = await _setup_hub_with_gateway(
        hass, lan, free_port(), options={"poll_cloud": False}, forward=False
    )

    assert not mock_api.state.requests
    assert not entry.runtime_data.coordinator.polling
    t1 = entity_id_for(hass, f"{SENSOR}t1")
    assert hass.states.get(t1).state == "unavailable"
    assert await upload(lan, 3.5)
    await hass.async_block_till_done()
    assert hass.states.get(t1).state == "3.5"
    assert await poll(hass, mock_api) is None


async def test_poll_on_not_forwarded_reads_at_start(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Not forwarded but polling on (the default): read at the start."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port(), forward=False)

    assert len(mock_api.state.requests) == 1
    assert entry.runtime_data.coordinator.polling


async def test_poll_off_one_of_two_gateways_forwards(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Polling off, but one gateway passes its data on: read at the start."""
    entry = hub_entry((SENSOR, "MA10300"))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"poll_cloud": False})
    port = free_port()
    for settings in (
        stored_settings(port, forward=False),
        dataclasses.replace(stored_settings(port), gateway_id=GW2),
    ):
        hass.config_entries.async_add_subentry(entry, _gateway_subentry(settings))
    point_at(lan, port)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(mock_api.state.requests) == 1
    assert not entry.runtime_data.coordinator.polling


async def test_poll_off_without_gateways_reads_at_start(
    hass: HomeAssistant, mock_api
) -> None:
    """Polling off but no gateway left (removed later): read at the start."""
    entry = hub_entry((SENSOR, "MA10300"))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={"poll_cloud": False})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert len(mock_api.state.requests) == 1
    assert entry.runtime_data.coordinator.polling
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state != "unavailable"


async def test_poll_off_no_gateway_running(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Polling off but the gateway's port is taken: the cloud is polled."""
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        entry = await _setup_hub_with_gateway(
            hass, lan, sock.getsockname()[1], options={"poll_cloud": False}
        )

    assert entry.runtime_data.coordinator.polling
    assert await poll(hass, mock_api) == [SENSOR]


async def test_last_gateway_removed_polls_again(
    hass: HomeAssistant, lan: MockGateways, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """Removing the only gateway with polling off: polled again, warned."""
    entry = await _setup_hub_with_gateway(
        hass, lan, free_port(), options={"poll_cloud": False}
    )
    requests = len(mock_api.state.requests)

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.coordinator.polling
    assert len(mock_api.state.requests) == requests + 1
    assert "although that's turned off: no gateway is running" in caplog.text
    assert entry.options == {"poll_cloud": False}  # the choice stays


async def test_hub_with_gateway_starts_without_cloud(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """The cloud fails at the start: the hub still starts and takes gateway data."""
    mock_api.state.mode = "http500"
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    temperature = entity_id_for(hass, f"{SENSOR}t1")

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(temperature).state == "unavailable"
    assert await lan.upload(
        GW1, type09_block(SENSOR, int(time.time()) + 5, 9, 22.2, 18.5, 61)
    )
    await hass.async_block_till_done()
    assert hass.states.get(temperature).state == "22.2"


async def test_hub_without_gateway_needs_cloud(hass: HomeAssistant, mock_api) -> None:
    """Without gateways, the cloud failing at the start retries the setup."""
    mock_api.state.mode = "http500"
    entry = hub_entry((SENSOR, "MA10300"))
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY


# --- Add device: choose from what the gateways hear (15b) --------------------

NEIGHBOUR = "09CAFE000001"  # type 09: an MA10300 (not MA10350/MA10700)
THERMOMETER = "02CAFE000002"  # type 02: an MA10100
SWITCH = "17CAFE000003"  # type 17: no known layout
HYGROMETER = "03CAFE000004"  # type 03: MA10200, or a model of unknown type


def type02_block(device_id: str, received_at: int, celsius: float) -> bytes:
    word = temperature_word(celsius)
    return sensor_block(device_id, received_at, struct.pack(">HHH", 1, word, word))


async def start_add_device(hass: HomeAssistant, entry) -> FlowResult:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )


async def hear(lan: MockGateways, *blocks: bytes) -> None:
    assert await lan.upload(GW1, *blocks)


async def test_choose_from_gateway(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Heard sensors not in the hub, newest first, none preselected."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    now = int(time.time())
    await hear(
        lan,
        type02_block(THERMOMETER, now - 60, 15.5),
        type09_block(NEIGHBOUR, now - 30, 1, 21.4, 19.0, 40),
        type09_block(SENSOR, now - 20, 1, 22.0, 18.0, 45),  # in the hub
        sensor_block(SWITCH, now - 10, bytes(4)),
    )
    requests = len(mock_api.state.requests)

    result = await start_add_device(hass, entry)
    assert result["menu_options"] == ["device", "phone", "gateway"]
    result = await configure(hass, result, {"next_step_id": "gateway"})

    assert result["step_id"] == "gateway", result
    assert result["description_placeholders"] == {"unsupported": SWITCH}
    selector = result["data_schema"].schema["devices"]
    labels = [option["label"] for option in selector.config["options"]]
    seen = dt_util.as_local(dt_util.utc_from_timestamp(now - 30))
    assert labels[0] == (
        f"{NEIGHBOUR} · MA10300 · 21.4 °C, 19 °C, 40 % · "
        f"{seen.strftime('%Y-%m-%d %H:%M')}"
    )
    assert labels[1].startswith(f"{THERMOMETER} · MA10100 · 15.5 °C · ")
    assert len(labels) == 2
    (key,) = [key for key in result["data_schema"].schema if key == "devices"]
    assert "suggested_value" not in (key.description or {})

    result = await configure(hass, result, {"devices": [NEIGHBOUR]})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["title"] == "Wireless Thermo-Hygrometer with Cable Sensor"
    assert result["data"] == {"device_id": NEIGHBOUR, "model_id": "MA10300"}
    assert len(mock_api.state.requests) == requests  # the gateway's values
    t1 = entity_id_for(hass, f"{NEIGHBOUR}t1")
    assert hass.states.get(t1).state == "21.4"
    # The cloud doesn't know it (forwarding off, say): its message counts
    assert NEIGHBOUR in await poll(hass, mock_api)
    assert hass.states.get(t1).state == "21.4"
    # Its next message updates it
    await hear(lan, type09_block(NEIGHBOUR, int(time.time()), 2, 23.5, 19.0, 40))
    await hass.async_block_till_done()
    assert hass.states.get(t1).state == "23.5"


async def test_choose_several_from_gateway(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Several chosen: all added, in list order."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    now = int(time.time())
    await hear(
        lan,
        type02_block(THERMOMETER, now - 60, 15.5),
        type09_block(NEIGHBOUR, now - 30, 1, 21.4, 19.0, 40),
    )
    result = await start_add_device(hass, entry)
    result = await configure(hass, result, {"next_step_id": "gateway"})

    result = await configure(hass, result, {"devices": [THERMOMETER, NEIGHBOUR]})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT, result
    assert result["reason"] == "devices_added"
    assert hass.states.get(entity_id_for(hass, f"{THERMOMETER}t1")).state == "15.5"
    assert hass.states.get(entity_id_for(hass, f"{NEIGHBOUR}t1")).state == "21.4"


async def test_choose_from_gateway_errors(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """None chosen; chosen but added meanwhile."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    now = int(time.time())
    await hear(lan, type09_block(NEIGHBOUR, now, 1, 21.4, 19.0, 40))
    result = await start_add_device(hass, entry)
    result = await configure(hass, result, {"next_step_id": "gateway"})

    result = await configure(hass, result, {"devices": []})
    assert result["errors"] == {"base": "select_at_least_one"}

    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType({"device_id": NEIGHBOUR, "model_id": "MA10300"}),
            subentry_type=SUBENTRY_DEVICE,
            title="Added elsewhere",
            unique_id=NEIGHBOUR,
        ),
    )
    await hass.async_block_till_done()
    result = await configure(hass, result, {"devices": [NEIGHBOUR]})
    assert result["errors"] == {"base": "already_configured"}


async def test_nothing_heard(hass: HomeAssistant, lan: MockGateways, mock_api) -> None:
    """Nothing new heard: told so, with what can't be added."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    now = int(time.time())
    await hear(
        lan,
        type09_block(SENSOR, now, 1, 22.0, 18.0, 45),
        sensor_block(SWITCH, now, bytes(4)),
    )
    result = await start_add_device(hass, entry)

    result = await configure(hass, result, {"next_step_id": "gateway"})

    assert result["type"] is FlowResultType.ABORT, result
    assert result["reason"] == "nothing_heard"
    assert result["description_placeholders"] == {"unsupported": SWITCH}


async def test_gateway_choice_only_with_gateways(hass: HomeAssistant, mock_api) -> None:
    """No gateway, or the hub not loaded: not offered. The hub flow: never."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    result = await start_add_device(hass, entry)
    assert result["menu_options"] == ["device", "phone"]

    await hass.config_entries.async_unload(entry.entry_id)
    result = await start_add_device(hass, entry)
    assert result["menu_options"] == ["device", "phone"]


async def test_heard_sensor_model_asked(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """The sensor type doesn't settle the model (models of unknown type): asked."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    word = temperature_word(20.5)
    await hear(
        lan,
        sensor_block(HYGROMETER, int(time.time()), struct.pack(">HHH", 1, word, 55)),
    )
    result = await start_add_device(hass, entry)
    result = await configure(hass, result, {"next_step_id": "gateway"})

    result = await configure(hass, result, {"devices": [HYGROMETER]})

    assert result["step_id"] == "select_model", result
    assert set(result["data_schema"].schema["model_id"].container) == {
        "MA10200",
        "MA10241",
        "TFA_30.3303.02",
    }
    result = await configure(hass, result, {"model_id": "MA10200"})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["data"] == {"device_id": HYGROMETER, "model_id": "MA10200"}


# --- Settings and routes ---------------------------------------------------


def _settings(**changes) -> GatewaySettings:
    values = {
        "gateway_id": GW1,
        "host": "192.168.1.50",
        "server": "www.data199.com",
        "proxy_host": "192.168.1.20",
        "proxy_port": 8099,
        "forward": True,
        "original": OFF,
    }
    return GatewaySettings(**{**values, **changes})


def test_forward_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forwarding goes to the gateway's data server; off: nowhere."""
    monkeypatch.delenv(FORWARD_URL_ENV, raising=False)

    assert _settings().forward_url == "http://www.data199.com/gateway/put"
    assert _settings(server="data.example").forward_url == (
        "http://data.example/gateway/put"
    )
    assert _settings(forward=False).forward_url is None


def test_upstream_proxy() -> None:
    """Forwarding goes through the original proxy if it was on (not via HA)."""
    assert _settings().upstream_proxy is None
    on = ProxySetting(enabled=True, host="10.0.0.1", port=3128)
    assert _settings(original=on).upstream_proxy == "http://10.0.0.1:3128"
    here = ProxySetting(enabled=True, host="192.168.1.20", port=8099)
    assert _settings(original=here).upstream_proxy is None


def test_settings_stored_as_data() -> None:
    """What the subentry stores reads back the same."""
    settings = _settings(original=ProxySetting(enabled=True, host="h", port=1))

    assert GatewaySettings.from_data(settings.as_data()) == settings


def test_route_passes_known_sensors() -> None:
    """Sensor messages become readings; types without a known layout don't."""
    readings: list = []
    codes: list = []
    route = gateways.gateway_route(_settings(), readings.extend, codes.append)
    now = int(time.time())
    known = type09_block(SENSOR, now, 1, 20.0, 15.0, 50)
    unknown = sensor_block("170005AC99E9", now, bytes(20))

    route.on_upload("C0", known + unknown)
    route.on_upload("00", bytes(15))

    assert [reading.device_id for reading in readings] == [SENSOR]
    assert readings[0].measurement["t1"] == 20.0
    assert codes == ["C0", "00"]


async def test_gateway_pointing_here_already(
    hass: HomeAssistant, lan: MockGateways
) -> None:
    """A gateway already sending here (left over): its original becomes "off"."""
    entry = await setup_hub(hass)
    port = free_port()
    config = lan.gateway(GW1).config
    config[114] = 1
    config[115:180] = LOCAL.encode().ljust(65, b"\0")
    config[180:182] = port.to_bytes(2, "big")
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})

    result = await submit_settings(hass, result, port)

    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    original = GatewaySettings.from_data(gateway_subentry(entry).data).original
    assert original == ProxySetting(enabled=False, host=LOCAL, port=port)


async def test_dialog_closed_while_waiting(
    hass: HomeAssistant, lan: MockGateways, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the dialog during the wait puts the original setting back."""
    monkeypatch.setattr(gateway_flow, "UPLOAD_SECONDS", 30.0)
    lan.boot_message = False
    entry = await setup_hub(hass)
    before = gateway_config(lan, GW1)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "discover"})
    result = await configure(hass, result, {"gateway": GW1})
    result = await configure(
        hass, result, {"proxy_host": LOCAL, "proxy_port": free_port(), "forward": True}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    for _ in range(100):  # until the gateway took the setting
        await asyncio.sleep(0.02)
        if gateway_config(lan, GW1).proxy.enabled:
            break
    assert gateway_config(lan, GW1).proxy.enabled

    hass.config_entries.subentries.async_abort(result["flow_id"])
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_config(lan, GW1).raw == before.raw


def _packet(device_id: str, received_at: int, gateway_values: float = 20.0):
    return decode_block(type09_block(device_id, received_at, 1, gateway_values, 1, 1))


def test_heard_sensors_newest_first() -> None:
    """Each sensor once, its newest message; a message sent again doesn't win."""
    heard = HeardSensors()
    heard.add(GW1, [_packet(SENSOR, 100, 20.0), _packet(NEIGHBOUR, 200)])
    heard.add(GW2, [_packet(SENSOR, 300, 21.0)])
    heard.add(GW1, [_packet(SENSOR, 100, 20.0)])  # sent again

    assert [(s.gateway_id, s.packet.device_id) for s in heard.newest_first()] == [
        (GW2, SENSOR),
        (GW1, NEIGHBOUR),
    ]
    heard.add(GW2, [_packet(SENSOR, 250, 19.0)])  # older, sent again
    assert heard.newest_first()[0].packet.measurement["t1"] == 21.0


def test_heard_sensors_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """At most MAX_HEARD; the one heard longest ago goes."""
    monkeypatch.setattr(coordinator, "MAX_HEARD", 2)
    heard = HeardSensors()
    heard.add(GW1, [_packet("09CAFE000011", 300)])
    heard.add(GW1, [_packet("09CAFE000012", 100)])
    heard.add(GW1, [_packet("09CAFE000011", 300)])  # heard again
    heard.add(GW1, [_packet("09CAFE000013", 200)])

    assert {s.packet.device_id for s in heard.newest_first()} == {
        "09CAFE000011",
        "09CAFE000013",
    }


def test_route_reports_all_heard() -> None:
    """Every decoded message is heard, also of types without a known layout."""
    heard: list = []
    route = gateways.gateway_route(
        _settings(), lambda readings: None, on_heard=heard.extend
    )
    now = int(time.time())

    route.on_upload(
        "C0",
        type09_block(SENSOR, now, 1, 20.0, 15.0, 50)
        + sensor_block(SWITCH, now, bytes(4)),
    )
    route.on_upload("00", bytes(15))

    assert [packet.device_id for packet in heard] == [SENSOR, SWITCH]


def test_mock_neighbours() -> None:
    """The mock's --neighbours: an MA10300, an MA10100, and unreadable values."""
    packets = [decode_block(block) for block in neighbour_blocks(int(time.time()), 1)]

    assert [
        [m for m, _ in find_models_for_sensor_type(p.sensor_type, dict(p.measurement))]
        for p in packets
        if p.supported
    ] == [["MA10300"], ["MA10100"]]
    assert [p.device_id for p in packets if not p.supported] == ["17CAFE00AA03"]


@pytest.mark.parametrize(
    ("measurement", "models", "text"),
    [
        (
            {"ts": 1, "t1": 21.4, "t2": 19.0, "h": 40.0},
            ["MA10300"],
            "21.4 °C, 19 °C, 40 %",
        ),
        # Sensor errors left out
        ({"t1": 21.4, "t2": NOT_CONNECTED, "h": 40.0}, ["MA10300"], "21.4 °C, 40 %"),
        ({"t1": OUT_OF_RANGE, "h": 40.0}, ["MA10200"], "40 %"),
        # The MA10350's t2 is its water detector
        ({"t1": 21.4, "t2": 1, "h": 40.0}, ["MA10350"], "21.4 °C, 40 %"),
        # At most 4
        (
            {f"t{n}": float(n) for n in range(1, 5)} | {"h1": 50.0},
            ["TFA_30.3060.01:IT"],
            "1 °C, 2 °C, 3 °C, 4 °C",
        ),
        ({"ap": 1013.2, "ws": 3.6, "r": 12.4}, [], "1013.2 hPa, 12.4 mm, 3.6 m/s"),
    ],
)
def test_heard_values(measurement: dict, models: list[str], text: str) -> None:
    """The values in the list of heard sensors."""
    candidates = [(model_id, DEVICE_MODELS[model_id]) for model_id in models]

    assert config_flow._heard_values(measurement, candidates) == text


# --- The gateway's device, diagnostics (15c) ---------------------------------


def gateway_entity(hass: HomeAssistant, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"gateway_{GW1}_{key}"
    )
    assert entity_id is not None, key
    return entity_id


def gateway_device(hass: HomeAssistant, entry: ConfigEntry) -> dr.DeviceEntry | None:
    return get_device(hass, f"gateway_{GW1}", entry.entry_id)


async def test_gateway_device(hass: HomeAssistant, lan: MockGateways, mock_api) -> None:
    """A gateway is a device with diagnostic sensors, updated with each upload."""
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port)
    device = gateway_device(hass, entry)
    assert device.model == "MA10000"
    assert device.manufacturer == "MOBILE-ALERTS"
    assert device.name == "Gateway 803D4E01"
    assert device.serial_number == "803D4E01"
    assert device.configuration_url == f"http://{LOCAL}/"
    subentry_id = gateway_subentry(entry).subentry_id
    assert device_subentries(device, entry.entry_id) == {subentry_id}
    registry = er.async_get(hass)
    for key in ("last_upload", "data_server", "sensors_heard", "sensors_not_set_up"):
        entity = registry.async_get(gateway_entity(hass, key))
        assert entity.entity_category is EntityCategory.DIAGNOSTIC
        assert entity.device_id == device.id
        assert entity.config_subentry_id == subentry_id
        assert hass.states.get(entity.entity_id).state == (
            "0" if key.startswith("sensors") else "unknown"
        )

    before = dt_util.utcnow().replace(microsecond=0)
    now = int(time.time())
    await hear(
        lan,
        type09_block(SENSOR, now, 1, 22.0, 18.0, 45),
        type09_block(NEIGHBOUR, now, 1, 21.4, 19.0, 40),
    )
    await hass.async_block_till_done()

    last_upload = dt_util.parse_datetime(
        hass.states.get(gateway_entity(hass, "last_upload")).state
    )
    assert last_upload >= before
    assert hass.states.get(gateway_entity(hass, "data_server")).state == "ok"
    assert hass.states.get(gateway_entity(hass, "sensors_heard")).state == "2"
    # The cloud fails: the gateway keeps its data
    mock_api.state.gateway = "http500"
    assert not await lan.upload(GW1, type09_block(SENSOR, now + 1, 2, 22.5, 18.0, 45))
    await hass.async_block_till_done()
    assert hass.states.get(gateway_entity(hass, "data_server")).state == "failing"
    # ... and sends it again: nothing new, not an upload for "Last upload"
    status = entry.runtime_data.gateway_status[GW1]
    sent_first = status.last_upload
    mock_api.state.gateway = "ok"
    assert await lan.upload(GW1)
    await hass.async_block_till_done()
    assert hass.states.get(gateway_entity(hass, "data_server")).state == "ok"
    assert status.last_upload == sent_first
    assert await lan.upload(GW1, type09_block(SENSOR, now + 2, 3, 23.0, 18.0, 45))
    await hass.async_block_till_done()
    assert status.last_upload > sent_first
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state == "23.0"

    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert gateway_device(hass, entry) is None
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, f"gateway_{GW1}_last_upload")
        is None
    )


async def test_gateway_device_forward_off(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Forwarding off: Home Assistant confirms, the data server isn't asked."""
    await _setup_hub_with_gateway(hass, lan, free_port(), forward=False)

    assert await upload(lan, 1.5)
    await hass.async_block_till_done()

    assert hass.states.get(gateway_entity(hass, "data_server")).state == "off"


async def test_gateway_changed_keeps_entities(
    hass: HomeAssistant, lan: MockGateways, mock_api, caplog: pytest.LogCaptureFixture
) -> None:
    """Its settings changed: the same entities go on, none is added twice."""
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port)
    assert await upload(lan, 1.5)
    await hass.async_block_till_done()
    assert hass.states.get(gateway_entity(hass, "data_server")).state == "ok"

    hass.config_entries.async_update_subentry(
        entry,
        gateway_subentry(entry),
        data=stored_settings(port, forward=False).as_data(),
    )
    await hass.async_block_till_done()
    assert await upload(lan, 1.6)
    await hass.async_block_till_done()

    assert hass.states.get(gateway_entity(hass, "data_server")).state == "off"
    assert "does not generate unique IDs" not in caplog.text


async def test_gateway_added_gets_device(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """A gateway added to a running hub gets its device and sensors at once."""
    entry = await setup_hub(hass, (SENSOR, "MA10300"))
    port = free_port()
    point_at(lan, port)

    hass.config_entries.async_add_subentry(
        entry, _gateway_subentry(stored_settings(port))
    )
    await hass.async_block_till_done()

    assert gateway_device(hass, entry) is not None
    assert await upload(lan, 1.5)
    await hass.async_block_till_done()
    assert hass.states.get(gateway_entity(hass, "data_server")).state == "ok"


async def test_gateway_device_after_reload(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Reloaded: the same device and entities, the status starts again."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    device_id = gateway_device(hass, entry).id
    entity_id = gateway_entity(hass, "data_server")

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert gateway_device(hass, entry).id == device_id
    assert gateway_entity(hass, "data_server") == entity_id
    assert hass.states.get(entity_id).state == "unknown"


def test_heard_count() -> None:
    """Sensors one gateway heard since a time."""
    heard = HeardSensors()
    heard.add(GW1, [_packet(SENSOR, 100), _packet(NEIGHBOUR, 200)])
    heard.add(GW2, [_packet(SENSOR, 300)])
    now = dt_util.utcnow()

    assert heard.count(GW1, now - timedelta(hours=1)) == 2
    assert heard.count(GW2, now - timedelta(hours=1)) == 1
    assert heard.count(GW1, now + timedelta(seconds=1)) == 0


@pytest.mark.parametrize(
    ("answered_by", "status", "state"),
    [
        ("data_server", 200, "ok"),
        ("data_server", 500, "failing"),
        ("nobody", 502, "failing"),
        ("home_assistant", 200, "off"),
    ],
)
def test_gateway_status(answered_by: str, status: int, state: str) -> None:
    """The data server's state from who answered an upload."""
    gateway_status = coordinator.GatewayStatus()
    calls: list[None] = []
    remove = gateway_status.async_add_listener(lambda: calls.append(None))

    gateway_status.uploaded("C0")
    assert calls == []  # written once the answer is known
    gateway_status.answered(answered_by, status)

    assert gateway_status.data_server == state
    assert gateway_status.last_upload is not None
    assert len(calls) == 1
    remove()
    gateway_status.answered(answered_by, status)
    assert len(calls) == 1


def _bad_checksum(block: bytes) -> bytes:
    return block[:63] + bytes([(block[63] + 1) & 0x7F])


def test_route_checks_messages() -> None:
    """Damaged messages are reported in order and go nowhere else.

    Damaged: a wrong checksum, or a time more than 5 minutes ahead. A time
    more than a day back isn't used either (a damaged block may fit its
    checksum by chance), but isn't damaged: after a long outage a gateway
    may send messages that old.
    """
    readings: list = []
    heard: list = []
    checked: list = []
    route = gateways.gateway_route(
        _settings(), readings.extend, on_heard=heard.extend, on_checked=checked.append
    )
    now = int(time.time())

    route.on_upload(
        "C0",
        type09_block(SENSOR, now, 1, 20.0, 15.0, 50)
        + _bad_checksum(type09_block(NEIGHBOUR, now, 2, 20.0, 15.0, 50))
        + type09_block(NEIGHBOUR, now - 86400 - 60, 3, 20.0, 15.0, 50)
        + type09_block(NEIGHBOUR, now + 360, 4, 20.0, 15.0, 50)
        + type09_block(NEIGHBOUR, now - 86400 + 60, 5, 20.0, 15.0, 50)
        + type09_block(NEIGHBOUR, now + 240, 6, 20.0, 15.0, 50),
    )
    route.on_upload("00", bytes(15))

    assert checked == [[True, False, True, False, True, True]]
    assert [packet.tx_counter for packet in heard] == [1, 5, 6]
    assert [reading.device_id for reading in readings] == [SENSOR] + [NEIGHBOUR] * 2


def test_route_counts_new_messages() -> None:
    """Only an upload's new messages count.

    While the data server fails, a gateway sends its upload again every
    second or two, with each new message appended.
    """
    readings: list = []
    codes: list = []
    heard: list = []
    checked: list = []
    route = gateways.gateway_route(
        _settings(),
        readings.extend,
        codes.append,
        on_heard=heard.extend,
        on_checked=checked.append,
    )
    now = int(time.time())
    first = type09_block(SENSOR, now, 1, 20.0, 15.0, 50)
    second = type09_block(NEIGHBOUR, now + 1, 1, 21.0, 15.0, 50)
    third = type09_block(SENSOR, now + 2, 2, 22.0, 15.0, 50)

    route.on_upload("C0", first)
    route.on_upload("C0", first)  # sent again
    route.on_upload("C0", first + second)  # with a new one
    route.on_upload("C0", first + second)
    route.on_upload("C0", third)  # confirmed: only new ones follow
    route.on_upload("00", bytes(15))
    route.on_upload("00", bytes(15))
    route.on_upload("C0", first)  # not in the upload before: new
    route.on_upload("C0", b"")

    assert codes == ["C0", "C0", "C0", "00", "C0"]
    assert [reading.measurement["t1"] for reading in readings] == [
        20.0,
        21.0,
        22.0,
        20.0,
    ]
    assert [packet.tx_counter for packet in heard] == [1, 1, 2, 1]
    assert checked == [[True], [True], [True], [True]]


def test_gateway_status_damaged() -> None:
    """Damaged data from 5 of the last 10 messages until 10 valid in a row."""
    status = coordinator.GatewayStatus()

    assert not status.checked([True] * 10)
    assert not status.checked([False] * 4)
    assert not status.sends_damaged
    assert status.checked([False])  # 5 of the last 10
    assert status.sends_damaged
    assert not status.checked([True] * 9)  # still one damaged in the last 10
    assert status.sends_damaged
    assert status.checked([True])
    assert not status.sends_damaged
    assert not status.checked([False] * 5 + [True] * 10)  # on and off again
    assert status.damaged_messages == 10


def test_mock_damaged_block() -> None:
    """The mock's damaged messages: bits only cleared, the checksum wrong.

    Fixed times, written over as OLD_BLOCK is: about 1 in 70 damaged
    messages has a checksum that fits by chance, depending on the second.
    """
    moment = 1_790_000_000
    block = type09_block(SENSOR, moment, 7, 21.0, 16.0, 48)
    old = type09_block("03CAFE00BB01", moment - 15 * 86400, 0x3FFF, 12.0, 0.0, 42)
    damaged = damaged_block(block, old)
    checked: list = []
    route = gateways.gateway_route(
        _settings(), lambda readings: None, on_checked=checked.append
    )

    route.on_upload("C0", damaged)

    assert all(new & ~kept == 0 for new, kept in zip(damaged, block, strict=True))
    assert checked == [[False]]


async def test_mock_sends_unconfirmed_again(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mock's CLI sends data not confirmed again, as a real gateway does.

    Every RETRY_SECONDS, with each new message appended, until confirmed.
    """
    await _setup_hub_with_gateway(hass, lan, free_port())
    lan.gateway(GW1).set_in_run = True
    monkeypatch.setattr("tests.mock_gateway.RETRY_SECONDS", 0.01)
    mock_api.state.gateway = "http500"
    lan.uploads.clear()

    async def until(condition) -> None:
        async with asyncio.timeout(10):
            while not condition():
                await asyncio.sleep(0.01)

    def sizes() -> list[int]:
        return [size for _, code, size, _ in lan.uploads if code == "C0"]

    task = asyncio.ensure_future(mock_gateway._upload_forever(lan, 0.3))
    try:
        await until(lambda: 128 in sizes())
        retried = sizes().count(64)
        mock_api.state.gateway = "ok"
        await until(lambda: any(upload[3] == 200 for upload in lan.uploads))
        confirmed = lan.uploads.index(next(u for u in lan.uploads if u[3] == 200))
        await until(lambda: len(lan.uploads) > confirmed + 1)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await hass.async_block_till_done()

    assert retried >= 2  # the first message, sent again
    assert sizes()[: retried + 1] == [64] * retried + [128]
    assert lan.uploads[confirmed + 1][2] == 64  # only the next new message


# Transmit counters of _send_damaged: each damaged message differs
_DAMAGED_TX = itertools.count(1)


async def _send_damaged(lan: MockGateways, count: int) -> None:
    """Damaged messages that fail their checksum, as nearly all do.

    About 1 in 70 fits by chance; its time, days back, keeps it from being used,
    but it doesn't count as damaged (an old message may be real).
    """
    later = int(time.time()) + 10
    blocks: list[bytes] = []
    while len(blocks) < count:
        block = damaged_block(
            type09_block(SENSOR, later, next(_DAMAGED_TX), 22.0, 18.0, 45),
            OLD_BLOCK,
        )
        if decode_blocks(block) == [None]:
            blocks.append(block)
    await hear(lan, *blocks)


async def test_damaged_data_notice(
    hass: HomeAssistant,
    lan: MockGateways,
    mock_api,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A notice while the gateway sends damaged data; its values are ignored."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    issue_id = f"{mobile_alerts.ISSUE_DAMAGED_DATA}_{GW1}"
    reading = entry.runtime_data.coordinator.data[SENSOR]

    await _send_damaged(lan, 4)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    await _send_damaged(lan, 1)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == mobile_alerts.ISSUE_DAMAGED_DATA
    assert issue.translation_placeholders == {"gateway": "803D4E01"}
    assert issue.severity is ir.IssueSeverity.WARNING
    await _send_damaged(lan, 1)  # still damaged: no second warning
    await hass.async_block_till_done()
    assert caplog.text.count("sends damaged data") == 1
    assert entry.runtime_data.coordinator.data[SENSOR] is reading
    assert entry.runtime_data.heard.count(GW1, dt_util.utcnow() - timedelta(1)) == 0

    later = int(time.time()) + 20
    await hear(
        lan, *(type09_block(SENSOR, later, n, 22.0, 18.0, 45) for n in range(10))
    )
    await hass.async_block_till_done()

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert entry.runtime_data.coordinator.data[SENSOR] is not reading
    assert caplog.text.count("sends damaged data") == 1


@pytest.mark.parametrize("stop", ["remove gateway", "unload hub"])
async def test_damaged_data_notice_gone_with_gateway(
    hass: HomeAssistant, lan: MockGateways, mock_api, stop: str
) -> None:
    """The notice goes when the gateway stops."""
    entry = await _setup_hub_with_gateway(hass, lan, free_port())
    issue_id = f"{mobile_alerts.ISSUE_DAMAGED_DATA}_{GW1}"
    await _send_damaged(lan, 5)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    if stop == "remove gateway":
        hass.config_entries.async_remove_subentry(
            entry, gateway_subentry(entry).subentry_id
        )
    else:
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_sensors_not_set_up(
    hass: HomeAssistant, lan: MockGateways, mock_api
) -> None:
    """Heard in the last hour, neither in the hub nor in YAML."""
    await _setup_hub_with_gateway(hass, lan, free_port())
    hass.data[DOMAIN].setdefault("yaml_device_ids", {})["phone"] = {THERMOMETER}
    now = int(time.time())

    await hear(
        lan,
        type09_block(SENSOR, now, 1, 22.0, 18.0, 45),
        type09_block(NEIGHBOUR, now, 1, 23.0, 18.0, 61),
        type02_block(THERMOMETER, now, 15.5),
    )
    await hass.async_block_till_done()

    assert hass.states.get(gateway_entity(hass, "sensors_heard")).state == "3"
    assert hass.states.get(gateway_entity(hass, "sensors_not_set_up")).state == "1"


async def _download_diagnostics(hass: HomeAssistant, hass_client, entry) -> dict:
    """The entry's diagnostics, as "Download diagnostics" gets them.

    pytest-homeassistant-custom-component's get_diagnostics_for_config_entry
    does the same, but its versions for HA 2025.3 don't have it.
    """
    assert await async_setup_component(hass, "diagnostics", {})
    await hass.async_block_till_done()
    client = await hass_client()
    response = await client.get(f"/api/diagnostics/config_entry/{entry.entry_id}")
    assert response.status == 200
    return (await response.json())["data"]


async def test_diagnostics(
    hass: HomeAssistant, lan: MockGateways, mock_api, hass_client
) -> None:
    """Diagnostics without gateway IDs, addresses or device IDs."""
    port = free_port()
    entry = await _setup_hub_with_gateway(hass, lan, port)
    later = int(time.time()) + 10  # newer than the cloud's reading
    await hear(lan, type09_block(SENSOR, later, 1, 22.0, 18.0, 45))
    await _send_damaged(lan, 5)
    await hass.async_block_till_done()

    result = await _download_diagnostics(hass, hass_client, entry)

    text = json.dumps(result)
    for private in (GW1, "803D4E01", "3D4E01", SENSOR, LOCAL, "192.168.1.1"):
        assert private not in text, private
    assert result["devices"] == [{"device": "09-1", "model_id": "MA10300"}]
    (gateway_info,) = result["gateways"]
    assert gateway_info == {
        "gateway": "gateway-1",
        "host": "**REDACTED**",
        "server": "www.data199.com",
        "proxy_host": "**REDACTED**",
        "proxy_port": port,
        "forward": True,
        "original": {"enabled": False, "host": "**REDACTED**", "port": 8080},
        "running": True,
        "last_upload": gateway_info["last_upload"],
        "data_server": "ok",
        "damaged_messages": 5,
        "sends_damaged_data": True,
        "sensors_heard_last_hour": 1,
    }
    assert gateway_info["last_upload"]
    assert result["gateway_restore"] == {
        "listed": 1,
        "being_restored": 0,
        "not_reached": 0,
    }
    (reading,) = result["readings"]
    assert reading["device"] == "09-1"
    assert reading["source"] == "gateway"
    assert reading["measurement"]["t1"] == 22.0
    assert result["coordinator"]["polling"] is True
    assert result["sensors_heard"] == 1
