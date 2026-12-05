"""Tests for gateways in the hub (3.1): "Add gateway", uploads, removal.

The gateways are tests/mock_gateway.py on 127.0.0.1 (UDP config, uploads
through their proxy, data kept until confirmed); the cloud is
tests/mock_api_server.py (polling and forwarded uploads).
"""

import asyncio
import logging
import socket
import time
from collections.abc import AsyncIterator
from types import MappingProxyType
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType, InvalidData

from custom_components.mobile_alerts import gateway_flow, gateways
from custom_components.mobile_alerts.api import MobileAlertsApi
from custom_components.mobile_alerts.const import SUBENTRY_GATEWAY
from custom_components.mobile_alerts.gateways import (
    FORWARD_URL_ENV,
    GATEWAY_UDP_PORT_ENV,
    GatewaySettings,
)
from custom_components.mobile_alerts.local import gateway
from custom_components.mobile_alerts.local.gateway import GatewayConfig, ProxySetting
from tests.mock_gateway import (
    MockGateways,
    build_config,
    saved_proxy,
    sensor_block,
    type09_block,
)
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
        build_config(GW1),
        build_config(
            GW2,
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
        gateway_flow, "_async_discovery_targets", AsyncMock(return_value=[LOCAL])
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
    """No gateway at the address (or not an address): error."""
    entry = await setup_hub(hass)
    result = await start_add_gateway(hass, entry)
    result = await configure(hass, result, {"next_step_id": "manual"})

    for host in ("127.0.0.2", "no such host"):
        result = await configure(hass, result, {"host": host})
        assert result["errors"] == {"base": "no_answer"}
        # The texts name the address and the port asked
        assert result["description_placeholders"] == {
            "host": host,
            "port": str(lan.transport.get_extra_info("sockname")[1]),
        }


async def test_search_finds_nothing(
    hass: HomeAssistant, lan: MockGateways, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody answers the search: the address form, saying so once."""
    monkeypatch.setattr(
        gateway_flow, "_async_discovery_targets", AsyncMock(return_value=["127.0.0.2"])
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


# --- The hub with gateways -------------------------------------------------


async def _setup_hub_with_gateway(
    hass: HomeAssistant, lan: MockGateways, port: int, options=None
):
    """A hub stored with a gateway subentry, the gateway pointing at port."""
    entry = hub_entry((SENSOR, "MA10300"))
    settings = GatewaySettings(
        gateway_id=GW1,
        host=LOCAL,
        server="www.data199.com",
        proxy_host=LOCAL,
        proxy_port=port,
        forward=True,
        original=OFF,
    )
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options or {})
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(settings.as_data()),
            subentry_type=SUBENTRY_GATEWAY,
            title="Gateway 803D4E01",
            unique_id=GW1,
        ),
    )
    config = lan.gateway(GW1).config
    config[114] = 1
    config[115:180] = LOCAL.encode().ljust(65, b"\0")
    config[180:182] = port.to_bytes(2, "big")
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
    """The port is in use: logged, the hub still reads the cloud."""
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        entry = await _setup_hub_with_gateway(hass, lan, sock.getsockname()[1])

    assert entry.state is ConfigEntryState.LOADED
    assert "Can't take the data of gateway 0A1B2C3D4E01" in caplog.text
    assert hass.states.get(entity_id_for(hass, f"{SENSOR}t1")).state != "unavailable"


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


async def test_restore_fails(
    hass: HomeAssistant, lan: MockGateways, caplog: pytest.LogCaptureFixture
) -> None:
    """The gateway doesn't answer: an error saying where its data goes."""
    entry = await setup_hub(hass)
    _, port = await add_gateway(hass, entry)
    lan.lose = 1000

    hass.config_entries.async_remove_subentry(
        entry, gateway_subentry(entry).subentry_id
    )
    await hass.async_block_till_done(wait_background_tasks=True)

    assert (
        f"Couldn't give gateway {GW1} at {LOCAL} its original proxy setting "
        f"(off, 192.168.1.1:8080) back" in caplog.text
    )
    assert f"({LOCAL}:{port})" in caplog.text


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
