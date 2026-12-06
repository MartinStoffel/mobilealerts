"""Every message the integration can show has a text in every language file.

Home Assistant reads translations/*.json for custom integrations; a missing
key shows up as a bare key (or nothing) in the UI.
"""

import inspect
import json
import re
from pathlib import Path

import pytest

from custom_components.mobile_alerts import (
    ISSUE_DAMAGED_DATA,
    ISSUE_FOREIGN_ENTRY,
    ISSUE_NEWER_ENTRIES,
    ISSUE_NOT_RESTORED,
    ISSUE_PORT_IN_USE,
)
from custom_components.mobile_alerts.config_flow import HubOptionsFlow
from custom_components.mobile_alerts.coordinator import DATA_SERVER_STATES

PACKAGE = Path(__file__).parent.parent / "custom_components" / "mobile_alerts"
LANGUAGE_FILES = [
    PACKAGE / "strings.json",
    *sorted(PACKAGE.glob("translations/*.json")),
]
CONFIG_FLOW = (PACKAGE / "config_flow.py").read_text(encoding="utf-8")
# The hub's options dialog (3.1): its messages are under "options"
OPTIONS_FLOW = inspect.getsource(HubOptionsFlow)
OPTIONS_ERRORS = set(re.findall(r'errors\["base"\] = "(\w+)"', OPTIONS_FLOW))
CONFIG_FLOW = CONFIG_FLOW.replace(OPTIONS_FLOW, "")

ERRORS = set(re.findall(r'errors\["base"\] = "(\w+)"', CONFIG_FLOW)) | set(
    re.findall(r'_Detection\(error="(\w+)"\)', CONFIG_FLOW)
)
ABORTS = set(re.findall(r'async_abort\(reason="(\w+)"\)', CONFIG_FLOW))
# "Choose from phone ID" (3.0): only English and German so far; the other
# languages fall back to English (per text).
PHONE_ERRORS = {
    "invalid_phone_id",
    "phone_unknown",
    "web_viewer_error",
    "no_new_devices",
    "no_addable_devices",
    "select_at_least_one",
}
FULLY_TRANSLATED = {"strings.json", "en.json", "de.json"}
if "_abort_if_unique_id_configured()" in CONFIG_FLOW:
    ABORTS.add("already_configured")
# async_set_unique_id: another hub flow is open
if "async_set_unique_id(HUB_UNIQUE_ID)" in CONFIG_FLOW:
    ABORTS.add("already_in_progress")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_reasons_found():
    """The regexes still find the reasons in config_flow.py."""
    assert {"api_error", "device_not_supported", "yaml_configured"} <= ERRORS
    assert PHONE_ERRORS <= ERRORS
    assert {"already_configured", "already_in_progress", "device_not_supported"} <= (
        ABORTS
    )


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda path: path.name)
def test_config_flow_messages(path: Path):
    """Config flow errors and aborts."""
    config = _load(path)["config"]
    expected = ERRORS if path.name in FULLY_TRANSLATED else ERRORS - PHONE_ERRORS
    assert expected - set(config.get("error", {})) == set()
    assert ABORTS - set(config.get("abort", {})) == set()


@pytest.mark.parametrize(
    "path",
    [
        PACKAGE / "strings.json",
        PACKAGE / "translations" / "en.json",
        PACKAGE / "translations" / "de.json",
    ],
    ids=lambda path: path.name,
)
def test_add_device_messages(path: Path):
    """Add device (other languages fall back to English)."""
    device = _load(path)["config_subentries"]["device"]
    assert device["initiate_flow"]["user"]
    assert device["entry_type"]
    assert {"user", "device", "phone", "select", "select_model", "reconfigure"} <= set(
        device["step"]
    )
    assert set(device["step"]["user"]["menu_options"]) == {"device", "phone", "gateway"}
    assert ERRORS - set(device["error"]) == set()
    assert {
        "already_configured",
        "device_not_supported",
        "devices_added",
        "nothing_heard",
    } <= set(device["abort"])
    # Choose from what the gateways hear (3.1)
    gateway = device["step"]["gateway"]
    assert gateway["title"]
    assert set(gateway["data"]) == {"devices"}
    assert re.findall(r"{(\w+)}", gateway["description"]) == ["unsupported"]
    assert re.findall(r"{(\w+)}", device["abort"]["nothing_heard"]) == ["unsupported"]


@pytest.mark.parametrize(
    "path",
    [
        PACKAGE / "strings.json",
        PACKAGE / "translations" / "en.json",
        PACKAGE / "translations" / "de.json",
    ],
    ids=lambda path: path.name,
)
def test_options_messages(path: Path):
    """The hub's options (other languages fall back to English)."""
    assert OPTIONS_ERRORS == {"no_gateway"}
    options = _load(path)["options"]
    init = options["step"]["init"]
    assert init["title"]
    assert set(init["data"]) == set(init["data_description"]) == {"poll_cloud"}
    assert set(options["error"]) == OPTIONS_ERRORS


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda path: path.name)
def test_hub_steps(path: Path):
    """The hub flow: a menu first (English fallback), then the device ID form."""
    steps = _load(path)["config"]["step"]
    assert set(steps["device"]["data"]) == {"device_id", "name"}
    if path.name in FULLY_TRANSLATED:
        assert set(steps["user"]["menu_options"]) == {
            "device",
            "phone",
            "add_gateway",
            "later",
        }
        assert {"phone", "select"} <= set(steps)
        assert set(steps["add_gateway"]["menu_options"]) == {"discover", "manual"}
    else:
        assert "user" not in steps  # not the old device form under the menu


@pytest.mark.parametrize(
    "path",
    [PACKAGE / "strings.json", PACKAGE / "translations" / "en.json"],
    ids=lambda path: path.name,
)
def test_repair_notices(path: Path):
    """Repair notices (other languages fall back to English)."""
    issues = _load(path)["issues"]
    for key in (ISSUE_FOREIGN_ENTRY, ISSUE_NEWER_ENTRIES):
        assert issues[key]["title"]
        assert issues[key]["description"]


@pytest.mark.parametrize(
    "path",
    [
        PACKAGE / "strings.json",
        PACKAGE / "translations" / "en.json",
        PACKAGE / "translations" / "de.json",
    ],
    ids=lambda path: path.name,
)
def test_gateway_repair_notices(path: Path):
    """Gateway notices (3.1), with the placeholders the code fills in."""
    issues = _load(path)["issues"]
    placeholders = {
        ISSUE_NOT_RESTORED: {"gateway", "host", "original", "proxy"},
        ISSUE_PORT_IN_USE: {"gateway", "port", "error"},
        ISSUE_DAMAGED_DATA: {"gateway"},
    }
    for key, expected in placeholders.items():
        text = issues[key]["title"] + issues[key]["description"]
        assert set(re.findall(r"{(\w+)}", text)) == expected, key
        assert "{gateway}" in issues[key]["title"]


GATEWAY_FLOW = (PACKAGE / "gateway_flow.py").read_text(encoding="utf-8")
GATEWAY_ERRORS = set(
    re.findall(r'(?:errors\[[^\]]+\]|self\._error) = "(\w+)"', GATEWAY_FLOW)
)
GATEWAY_ABORTS = set(re.findall(r'async_abort\(reason="(\w+)"\)', GATEWAY_FLOW))


def test_gateway_reasons_found():
    """The regexes still find the reasons in gateway_flow.py."""
    assert {
        "no_answer",
        "no_upload",
        "port_in_use",
        "put_back_failed",
        "other_network",
    } <= GATEWAY_ERRORS
    assert {"already_configured", "hub_not_loaded"} <= GATEWAY_ABORTS


@pytest.mark.parametrize(
    "path",
    [
        PACKAGE / "strings.json",
        PACKAGE / "translations" / "en.json",
        PACKAGE / "translations" / "de.json",
    ],
    ids=lambda path: path.name,
)
def test_add_gateway_messages(path: Path):
    """Add gateway (3.1; other languages fall back to English)."""
    texts = _load(path)["config_subentries"]["gateway"]
    assert texts["initiate_flow"]["user"]
    assert texts["entry_type"]
    assert set(texts["step"]) == {
        "user",
        "discover",
        "manual",
        "settings",
        "confirm_no_forward",
    }
    assert set(texts["step"]["user"]["menu_options"]) == {"discover", "manual"}
    assert set(texts["step"]["settings"]["data"]) == {
        "proxy_host",
        "proxy_port",
        "forward",
    }
    assert set(texts["progress"]) == {"configure"}
    assert GATEWAY_ERRORS - set(texts["error"]) == set()
    assert GATEWAY_ABORTS - set(texts["abort"]) == set()
    placeholders = set(re.findall(r"{(\w+)}", texts["step"]["settings"]["description"]))
    assert placeholders == {"gateway", "proxy", "original"}
    # The manual step offers host and port to its texts
    for text in (
        texts["step"]["manual"]["description"],
        texts["error"]["none_found"],
        texts["error"]["no_answer"],
    ):
        assert set(re.findall(r"{(\w+)}", text)) <= {"host", "port"}
    assert "{port}" in texts["error"]["no_answer"]
    # The settings step offers the gateway's network to the warning
    assert re.findall(r"{(\w+)}", texts["error"]["other_network"]) == ["network"]


@pytest.mark.parametrize(
    "path",
    [
        PACKAGE / "strings.json",
        PACKAGE / "translations" / "en.json",
        PACKAGE / "translations" / "de.json",
    ],
    ids=lambda path: path.name,
)
def test_first_setup_gateway_messages(path: Path):
    """Setting up Mobile Alerts with a gateway: the same steps as Add gateway."""
    texts = _load(path)
    config, gateway = texts["config"], texts["config_subentries"]["gateway"]
    assert config["step"]["add_gateway"]["title"]
    assert config["step"]["add_gateway"]["description"]
    for step in ("discover", "manual", "settings", "confirm_no_forward"):
        assert config["step"][step] == gateway["step"][step], step
    assert config["progress"] == gateway["progress"]
    # The hub is created with the gateway: it can't be "not loaded"
    for key in GATEWAY_ERRORS - {"hub_not_loaded"}:
        assert config["error"][key], key
        if key != "unknown_error":
            assert config["error"][key] == gateway["error"][key], key


@pytest.mark.parametrize(
    "path",
    [
        PACKAGE / "strings.json",
        PACKAGE / "translations" / "en.json",
        PACKAGE / "translations" / "de.json",
    ],
    ids=lambda path: path.name,
)
def test_gateway_entity_names(path: Path):
    """The gateway's diagnostic sensors (3.1; other languages fall back to English)."""
    sensors = _load(path)["entity"]["sensor"]
    for key in ("last_upload", "data_server", "sensors_heard", "sensors_not_set_up"):
        assert sensors[f"gateway_{key}"]["name"], key
    assert set(sensors["gateway_data_server"]["state"]) == set(DATA_SERVER_STATES)
