"""Tests for finding and configuring gateways (local/gateway.py).

Packets come from tests/mock_gateway.py, which builds them from
MMMMobileAlerts' description independently of the module under test. The
network tests talk UDP to the mock on 127.0.0.1.
"""

import asyncio
import importlib.util
import sys
from collections.abc import AsyncIterator
from ipaddress import IPv4Address
from pathlib import Path
from types import ModuleType

import pytest

from custom_components.mobile_alerts.local import gateway
from custom_components.mobile_alerts.local.gateway import (
    GatewayConfig,
    GatewayError,
    ProxySetting,
    async_discover,
    async_get_config,
    async_set_proxy,
)
from tests.mock_gateway import MockGateways, build_config, saved_proxy

GW1 = "0A1B2C3D4E01"
GW2 = "0A1B2C3D4E02"
LOCAL = "127.0.0.1"
ORIGINAL = ProxySetting(enabled=False, host="192.168.1.1", port=8080)
HOME_ASSISTANT = ProxySetting(enabled=True, host="192.168.1.20", port=8099)

SCRIPT = Path(__file__).parent.parent / "scripts" / "discover_gateways.py"


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resend after 50 ms instead of 1 s, reboot after 10 ms."""
    monkeypatch.setattr(gateway, "_RESEND_SECONDS", 0.05)
    monkeypatch.setattr(gateway, "_SETTLE_SECONDS", 0.01)


async def _start(mock: MockGateways) -> int:
    return await mock.start(LOCAL)


@pytest.fixture
async def lan(socket_enabled: None) -> AsyncIterator[MockGateways]:
    """Two gateways: GW1 plain, GW2 already using a proxy (with a saved one)."""
    mock = MockGateways.with_gateways(
        build_config(GW1),
        build_config(
            GW2,
            ip="192.168.1.51",
            name="Garage",
            use_proxy=True,
            proxy_host="192.168.1.10",
            saved=saved_proxy(False, "192.168.1.1", 8080),
        ),
        # The proxies set here don't exist (test_gateway_proxy.py has uploads)
        boot_message=False,
    )
    await _start(mock)
    yield mock
    mock.stop()


def _port(mock: MockGateways) -> int:
    assert mock.transport is not None
    return mock.transport.get_extra_info("sockname")[1]


def _where(mock: MockGateways) -> dict:
    return {"port": _port(mock), "bind_host": LOCAL}


# --- Parsing ------------------------------------------------------------


def test_parse_config() -> None:
    """Every field of a "Get config" answer."""
    config = GatewayConfig.from_bytes(
        build_config(
            GW1,
            ip="192.168.1.50",
            fixed_ip="192.168.1.222",
            netmask="255.255.255.0",
            router="192.168.1.254",
            dns="192.168.1.253",
            name="MOBILEALERTS-Gateway",
            server="www.data199.com",
            use_proxy=True,
            proxy_host="192.168.1.10",
            proxy_port=8080,
        )
    )

    assert config.gateway_id == GW1
    assert config.serial == "803D4E01"
    assert config.use_dhcp is True
    assert config.dhcp_ip == IPv4Address("192.168.1.50")
    assert config.ip_address == IPv4Address("192.168.1.50")
    assert config.fixed_ip == IPv4Address("192.168.1.222")
    assert config.netmask == IPv4Address("255.255.255.0")
    assert config.router == IPv4Address("192.168.1.254")
    assert config.dns == IPv4Address("192.168.1.253")
    assert config.name == "MOBILEALERTS-Gateway"
    assert config.server == "www.data199.com"
    assert config.proxy == ProxySetting(True, "192.168.1.10", 8080)
    assert config.saved_proxy is None


def test_fixed_address() -> None:
    """Without DHCP the gateway uses its fixed address."""
    config = GatewayConfig.from_bytes(
        build_config(GW1, use_dhcp=False, ip="0.0.0.0", fixed_ip="10.0.0.5")
    )

    assert config.ip_address == IPv4Address("10.0.0.5")


@pytest.mark.parametrize(
    "packet",
    [
        build_config(GW1)[:185],  # too short
        b"\x00\x04" + build_config(GW1)[2:],  # not command 3
        build_config(GW1)[:8] + b"\x00\xbb" + build_config(GW1)[10:],  # length
        b"",
    ],
)
def test_not_a_config(packet: bytes) -> None:
    """Other datagrams are refused."""
    with pytest.raises(GatewayError):
        GatewayConfig.from_bytes(packet)


def test_saved_proxy() -> None:
    """python-mobilealerts' saved original setting after the server name."""
    config = GatewayConfig.from_bytes(
        build_config(GW1, saved=saved_proxy(True, "10.0.0.2", 3128))
    )

    assert config.saved_proxy == ProxySetting(True, "10.0.0.2", 3128)


def test_saved_proxy_continues_in_proxy_field() -> None:
    """A saved setting too long for the server field continues after the proxy."""
    raw = bytearray(build_config(GW1, server="s" * 58, proxy_host="192.168.1.10"))
    # Server field 49-113: name ends at 107, mark at 108-109, data 110-113
    raw[108:114] = b"\x19\x74" + b"\x01\x1f\x90" + b"a"
    # Proxy field 115-179: host ends at 127, mark at 128-129, data from 130
    raw[128:130] = b"\x19\x74"
    raw[130:141] = b"bc.example\0"

    config = GatewayConfig.from_bytes(bytes(raw))

    assert config.saved_proxy == ProxySetting(True, "abc.example", 8080)


def test_saved_proxy_too_short() -> None:
    """A mark with fewer than 4 bytes behind it is no saved setting."""
    raw = bytearray(build_config(GW1, server="s" * 61))
    # Server name ends at 110, mark at 111-112, one data byte at 113
    raw[111:114] = b"\x19\x74\x01"

    config = GatewayConfig.from_bytes(bytes(raw))

    assert config.saved_proxy is None


def test_no_saved_proxy_without_mark() -> None:
    """Bytes after the server name without the mark are not a saved setting."""
    config = GatewayConfig.from_bytes(
        build_config(GW1, saved=b"\x00\x00\x01\x1f\x90host")
    )

    assert config.saved_proxy is None


def test_set_proxy_packet() -> None:
    """Only the proxy fields change; everything else is copied unchanged."""
    original = build_config(GW1, saved=saved_proxy(False, "192.168.1.1", 8080))
    config = GatewayConfig.from_bytes(original)

    packet = config.set_proxy_packet(HOME_ASSISTANT)

    assert len(packet) == 181
    assert packet[0:10] == b"\x00\x04" + bytes.fromhex(GW1) + b"\x00\xb5"
    # "Get config" 15-113 (DHCP flag ... server name with the saved setting)
    assert packet[10:109] == original[15:114]
    # Offsets as in MMMMobileAlerts' gateway sketch: 0x6d, 0x6e, 0xaf-0xb0
    assert packet[0x6D] == 1
    assert packet[0x6E : 0x6E + 13] == b"192.168.1.20\0"
    assert packet[0x6E:0xAF] == b"192.168.1.20".ljust(65, b"\0")
    assert packet[0xAF:0xB1] == (8099).to_bytes(2, "big")
    assert packet[177:181] == original[182:186]  # DNS


@pytest.mark.parametrize(
    "proxy",
    [
        ProxySetting(True, "", 8080),
        ProxySetting(True, "h" * 65, 8080),
        ProxySetting(True, "hôst", 8080),
        ProxySetting(True, "192.168.1.20", 0),
        ProxySetting(True, "192.168.1.20", 65536),
    ],
)
def test_invalid_proxy(proxy: ProxySetting) -> None:
    """Host 1-64 ASCII characters, port 1-65535."""
    config = GatewayConfig.from_bytes(build_config(GW1))

    with pytest.raises(ValueError):
        config.set_proxy_packet(proxy)


def test_longest_proxy_host() -> None:
    """64 characters fit: the field keeps one byte for the terminating zero."""
    config = GatewayConfig.from_bytes(build_config(GW1))

    packet = config.set_proxy_packet(ProxySetting(True, "h" * 64, 8080))

    assert packet[110:175] == b"h" * 64 + b"\0"


# --- Network ------------------------------------------------------------


async def test_discover(lan: MockGateways) -> None:
    """Every gateway answers "find all" once, even when asked again."""
    configs = await async_discover(targets=[LOCAL], timeout=0.3, **_where(lan))

    assert sorted(config.gateway_id for config in configs) == [GW1, GW2]
    garage = next(config for config in configs if config.gateway_id == GW2)
    assert garage.name == "Garage"
    assert garage.proxy == ProxySetting(True, "192.168.1.10", 8080)
    assert garage.saved_proxy == ORIGINAL
    assert {command for command, _ in lan.commands} == {1}
    assert lan.commands[0] == (1, "000000000000")


async def test_discover_ignores_other_datagrams(socket_enabled: None) -> None:
    """Datagrams that aren't a gateway config are skipped."""
    mock = MockGateways.with_gateways(build_config(GW1), noise=b"hello")
    await _start(mock)
    try:
        configs = await async_discover(targets=[LOCAL], timeout=0.3, **_where(mock))
    finally:
        mock.stop()

    assert [config.gateway_id for config in configs] == [GW1]


async def test_discover_nothing(socket_enabled: None) -> None:
    """No gateway on the network: an empty list after the timeout."""
    mock = MockGateways()
    await _start(mock)
    try:
        configs = await async_discover(targets=[LOCAL], timeout=0.2, **_where(mock))
    finally:
        mock.stop()

    assert configs == []
    assert len(mock.commands) >= 2  # asked again after _RESEND_SECONDS


async def test_get_config(lan: MockGateways) -> None:
    """Asking one gateway gets that gateway's answer only."""
    config = await async_get_config(GW2.lower(), target=LOCAL, **_where(lan))

    assert config.gateway_id == GW2
    assert lan.commands == [(2, GW2)]


async def test_get_config_ignores_other_gateways(socket_enabled: None) -> None:
    """Another gateway's config arriving first doesn't end the wait."""
    mock = MockGateways.with_gateways(build_config(GW1), noise=build_config(GW2))
    await _start(mock)
    try:
        config = await async_get_config(GW1, target=LOCAL, **_where(mock))
    finally:
        mock.stop()

    assert config.gateway_id == GW1


async def test_get_config_asks_again(lan: MockGateways) -> None:
    """A lost request is sent again."""
    lan.lose = 2

    config = await async_get_config(GW1, target=LOCAL, **_where(lan))

    assert config.gateway_id == GW1
    assert lan.commands == [(2, GW1)] * 3


async def test_get_config_no_answer(lan: MockGateways) -> None:
    """A gateway that doesn't answer: GatewayError after the timeout."""
    with pytest.raises(GatewayError, match="0A1B2C3D4E09 didn't answer"):
        await async_get_config("0A1B2C3D4E09", target=LOCAL, timeout=0.2, **_where(lan))


async def test_mock_deaf_while_file_exists(lan: MockGateways, tmp_path: Path) -> None:
    """The mock's --deaf-file: no answers while the file exists."""
    lan.deaf_file = tmp_path / "deaf"
    lan.deaf_file.touch()
    with pytest.raises(GatewayError):
        await async_get_config(GW1, target=LOCAL, timeout=0.2, **_where(lan))

    lan.deaf_file.unlink()

    assert (await async_get_config(GW1, target=LOCAL, **_where(lan))).gateway_id == GW1


async def test_mock_no_restart_while_file_exists(
    lan: MockGateways, tmp_path: Path
) -> None:
    """The mock's --no-restart-file: the setting is stored, but not used."""
    lan.no_restart_file = tmp_path / "no-restart"
    lan.no_restart_file.touch()
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))
    proxy = lan.gateway(GW1).proxy

    await async_set_proxy(before, HOME_ASSISTANT, target=LOCAL, **_where(lan))

    assert lan.gateway(GW1).proxy == proxy  # runs with the old setting
    lan.no_restart_file.unlink()
    await async_set_proxy(before, HOME_ASSISTANT, target=LOCAL, **_where(lan))
    await asyncio.sleep(lan.reboot_seconds + 0.05)
    assert lan.gateway(GW1).proxy == ("192.168.1.20", 8099)


async def test_set_proxy(lan: MockGateways) -> None:
    """Set, reboot, read back: the new proxy, all other settings unchanged."""
    lan.reboot_seconds = 0.15
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))

    after = await async_set_proxy(before, HOME_ASSISTANT, target=LOCAL, **_where(lan))

    assert after.proxy == HOME_ASSISTANT
    assert after.raw[:114] == before.raw[:114]
    assert after.raw[182:] == before.raw[182:]
    commands = [command for command, _ in lan.commands]
    assert commands[:3] == [2, 4, 5]
    assert set(commands[3:]) == {2}
    # Asked until the rebooted gateway answered
    assert len(commands) > 4


async def test_set_proxy_keeps_saved_setting(lan: MockGateways) -> None:
    """The original setting python-mobilealerts saved stays in the gateway."""
    before = await async_get_config(GW2, target=LOCAL, **_where(lan))

    after = await async_set_proxy(before, HOME_ASSISTANT, target=LOCAL, **_where(lan))

    assert after.saved_proxy == ORIGINAL


async def test_restore_gives_original_bytes(lan: MockGateways) -> None:
    """Setting the proxy and then the original back restores every byte."""
    original = await async_get_config(GW1, target=LOCAL, **_where(lan))
    changed = await async_set_proxy(
        original, HOME_ASSISTANT, target=LOCAL, **_where(lan)
    )

    restored = await async_set_proxy(changed, ORIGINAL, target=LOCAL, **_where(lan))

    assert restored.raw == original.raw


# --- Keeping the original setting in the gateway (python-mobilealerts) --


def _with_set(config: GatewayConfig, packet: bytes) -> GatewayConfig:
    """The config a gateway answers after taking a "Set config"."""
    raw = bytearray(config.raw)
    raw[15:186] = packet[10:181]
    return GatewayConfig.from_bytes(bytes(raw))


def test_save_original() -> None:
    """The original is written the way python-mobilealerts reads it."""
    config = GatewayConfig.from_bytes(build_config(GW1))

    packet = config.set_proxy_packet(HOME_ASSISTANT, saved=ORIGINAL)

    after = _with_set(config, packet)
    assert after.proxy == HOME_ASSISTANT
    assert after.saved_proxy == ORIGINAL
    assert after.server == "www.data199.com"
    # Behind the server name: zero, mark, enabled, port, host, zero
    assert after.raw[49:84] == (
        b"www.data199.com\0\x19\x74\x00\x1f\x90192.168.1.1\0"
    ).ljust(35, b"\0")


def test_save_original_continues_in_proxy_field() -> None:
    """A host too long for the server field continues behind the proxy host."""
    config = GatewayConfig.from_bytes(build_config(GW1, server="s" * 40))
    original = ProxySetting(enabled=True, host="proxy-" + "x" * 30, port=3128)

    after = _with_set(config, config.set_proxy_packet(HOME_ASSISTANT, saved=original))

    assert after.saved_proxy == original
    assert after.server == "s" * 40
    assert after.proxy == HOME_ASSISTANT
    # The proxy host field holds the rest, after its own zero and the mark
    host_end = 115 + len(HOME_ASSISTANT.host)
    assert after.raw[host_end : host_end + 3] == b"\0\x19\x74"


def test_unchanged_original_keeps_its_rest() -> None:
    """Writing another proxy keeps a saved original's rest behind the host.

    The proxy host field is written anew, so the rest is written again.
    """
    config = GatewayConfig.from_bytes(build_config(GW1, server="s" * 40))
    original = ProxySetting(enabled=True, host="proxy-" + "x" * 30, port=3128)
    saved = _with_set(config, config.set_proxy_packet(HOME_ASSISTANT, saved=original))
    other = ProxySetting(enabled=True, host="10.1.2.3", port=8099)

    after = _with_set(saved, saved.set_proxy_packet(other))

    assert after.proxy == other
    assert after.saved_proxy == original
    assert _read_like_python_mobilealerts(after.raw) == original


def test_unchanged_original_that_cant_be_written_again() -> None:
    """A saved original that doesn't pass the checks stays byte for byte."""
    raw = bytearray(build_config(GW1))
    # Behind the server name's zero: mark, enabled, port, a host not ASCII
    raw[65:76] = b"\x19\x74\x01\x1f\x90h\xe4st\0\0"
    config = GatewayConfig.from_bytes(bytes(raw))
    assert config.saved_proxy is not None

    after = _with_set(config, config.set_proxy_packet(HOME_ASSISTANT))

    assert after.proxy == HOME_ASSISTANT
    assert after.raw[49:114] == config.raw[49:114]


def _read_like_python_mobilealerts(config: bytes) -> ProxySetting | None:
    """The original setting as python-mobilealerts reads it (its algorithm).

    The data behind each field's zero and mark, joined; the host ends at the
    first zero in it, and without one the reader drops its last character.
    """
    data = bytearray()
    for start, stop in ((49, 114), (115, 180)):
        end = config.find(0, start, stop)
        if config[end + 1 : end + 3] == b"\x19\x74":
            data += config[end + 3 : stop]
    if len(data) <= 3:
        return None
    return ProxySetting(
        enabled=data[0] != 0,
        host=data[3 : data.find(0, 3)].decode(),
        port=int.from_bytes(data[1:3], "big"),
    )


@pytest.mark.parametrize("server_length", range(40, 64))
def test_saved_original_readable_by_python_mobilealerts(server_length: int) -> None:
    """Also when the data just fills the room behind the server name.

    With a server name of 51 characters the 11 bytes of "off, 10.0.0.1:3128"
    fill it exactly; the terminating zero then goes behind the proxy host.
    """
    config = GatewayConfig.from_bytes(build_config(GW1, server="s" * server_length))
    original = ProxySetting(enabled=False, host="10.0.0.1", port=3128)

    after = _with_set(config, config.set_proxy_packet(HOME_ASSISTANT, saved=original))

    assert _read_like_python_mobilealerts(after.raw) == original
    assert after.saved_proxy == original


def test_save_original_too_long() -> None:
    """No room for the original: ValueError, nothing is sent."""
    config = GatewayConfig.from_bytes(build_config(GW1, server="s" * 64))
    original = ProxySetting(enabled=True, host="h" * 64, port=3128)

    with pytest.raises(ValueError, match="too long"):
        config.set_proxy_packet(HOME_ASSISTANT, saved=original)


def test_clear_saved_original() -> None:
    """saved=None removes a kept original; the server name stays."""
    config = GatewayConfig.from_bytes(
        build_config(GW2, saved=saved_proxy(True, "10.0.0.1", 3128))
    )
    assert config.saved_proxy is not None

    after = _with_set(config, config.set_proxy_packet(ORIGINAL, saved=None))

    assert after.saved_proxy is None
    assert after.proxy == ORIGINAL
    assert after.raw[49:114] == b"www.data199.com".ljust(65, b"\0")


def test_unchanged_keeps_saved_bytes() -> None:
    """By default the bytes after the server name are copied as they are."""
    config = GatewayConfig.from_bytes(
        build_config(GW2, saved=saved_proxy(True, "10.0.0.1", 3128))
    )

    after = _with_set(config, config.set_proxy_packet(HOME_ASSISTANT))

    assert after.raw[49:114] == config.raw[49:114]


async def test_set_proxy_saves_original(lan: MockGateways) -> None:
    """async_set_proxy(saved=...) writes it and waits until it shows."""
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))

    after = await async_set_proxy(
        before, HOME_ASSISTANT, target=LOCAL, saved=ORIGINAL, **_where(lan)
    )

    assert after.saved_proxy == ORIGINAL
    # "www.data199.com" ends at 63, its zero is byte 64
    assert lan.gateway(GW1).config[64:67] == b"\0\x19\x74"


async def test_answer_address(lan: MockGateways) -> None:
    """Configs read over the network know where the answer came from."""
    config = await async_get_config(GW1, target=LOCAL, **_where(lan))

    assert config.source_ip == LOCAL
    assert config.address == LOCAL
    assert GatewayConfig.from_bytes(config.raw).address == "192.168.1.50"


async def test_mock_uploads_only_for_gateways_set(lan: MockGateways) -> None:
    """The mock's CLI uploads only for gateways set in this run, not to the
    stand-in proxy a gateway starts with (the Garage's 192.168.1.10)."""
    assert lan.uploading() == []

    before = await async_get_config(GW1, target=LOCAL, **_where(lan))
    await async_set_proxy(before, HOME_ASSISTANT, target=LOCAL, **_where(lan))

    assert [gateway.gateway_id for gateway in lan.uploading()] == [GW1]


async def test_set_proxy_without_reboot(lan: MockGateways) -> None:
    """reboot=False sends no reboot command."""
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))

    after = await async_set_proxy(
        before, HOME_ASSISTANT, target=LOCAL, reboot=False, **_where(lan)
    )

    assert after.proxy == HOME_ASSISTANT
    assert 5 not in [command for command, _ in lan.commands]


async def test_set_proxy_not_taken(lan: MockGateways) -> None:
    """A gateway that keeps its old setting: GatewayError."""
    lan.take_settings = False
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))

    with pytest.raises(GatewayError, match="didn't take the proxy setting"):
        await async_set_proxy(
            before, HOME_ASSISTANT, target=LOCAL, timeout=0.5, **_where(lan)
        )


async def test_set_proxy_gateway_gone(lan: MockGateways) -> None:
    """A gateway that stops answering after the reboot: GatewayError."""
    lan.reboot_seconds = 60
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))

    with pytest.raises(GatewayError, match="didn't take the proxy setting"):
        await async_set_proxy(
            before, HOME_ASSISTANT, target=LOCAL, timeout=0.3, **_where(lan)
        )


async def test_set_proxy_only_that_gateway(lan: MockGateways) -> None:
    """The other gateway on the network keeps its settings."""
    other_before = bytes(lan.gateway(GW2).config)
    before = await async_get_config(GW1, target=LOCAL, **_where(lan))

    await async_set_proxy(before, HOME_ASSISTANT, target=LOCAL, **_where(lan))

    assert bytes(lan.gateway(GW2).config) == other_before


# --- scripts/discover_gateways.py ------------------------------------------


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("discover_gateways", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.gateway._RESEND_SECONDS = 0.05
    return module


async def test_script_lists_gateways(
    lan: MockGateways, capsys: pytest.CaptureFixture[str]
) -> None:
    """The script prints every gateway's settings, read-only."""
    script = _load_script()
    args = script.parse_args(
        ["--target", LOCAL, "--port", str(_port(lan)), "--bind", LOCAL]
        + ["--timeout", "0.3"]
    )

    assert await script._run(args) == 0

    out = capsys.readouterr().out
    assert f"Gateway {GW1} (serial 803D4E01)" in out
    assert "  IP address:  192.168.1.50 (DHCP)" in out
    assert "  Proxy:       off, 192.168.1.1:8080" in out
    assert f"Gateway {GW2} (serial 803D4E02)" in out
    assert "  Name:        Garage" in out
    assert "  Proxy:       on, 192.168.1.10:8080" in out
    assert (
        "  Saved original proxy (python-mobilealerts / ha_mobilealerts): "
        "off, 192.168.1.1:8080"
    ) in out
    assert {command for command, _ in lan.commands} == {1}


async def test_script_one_gateway(
    lan: MockGateways, capsys: pytest.CaptureFixture[str]
) -> None:
    """--id asks only that gateway."""
    script = _load_script()
    args = script.parse_args(
        ["--target", LOCAL, "--port", str(_port(lan)), "--bind", LOCAL, "--id", GW1]
    )

    assert await script._run(args) == 0

    out = capsys.readouterr().out
    assert f"Gateway {GW1}" in out
    assert GW2 not in out
    assert {command for command, _ in lan.commands} == {2}


async def test_script_nothing_found(
    socket_enabled: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """No answer: a hint, exit code 1."""
    mock = MockGateways()
    port = await _start(mock)
    script = _load_script()
    args = script.parse_args(
        ["--target", LOCAL, "--port", str(port), "--bind", LOCAL, "--timeout", "0.2"]
    )
    try:
        assert await script._run(args) == 1
    finally:
        mock.stop()

    assert "No gateway answered" in capsys.readouterr().out


async def test_script_runs_without_home_assistant(lan: MockGateways) -> None:
    """The script works where Home Assistant can't be imported."""
    code = (
        "import runpy, sys; sys.modules['homeassistant'] = None; "
        f"sys.argv = ['discover_gateways.py', '--target', '{LOCAL}', "
        f"'--port', '{_port(lan)}', '--bind', '{LOCAL}', '--timeout', '1.5']; "
        f"runpy.run_path({str(SCRIPT)!r}, run_name='__main__')"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-c",
        code,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()

    assert process.returncode == 0, stderr.decode()
    assert f"Gateway {GW1}" in stdout.decode()
