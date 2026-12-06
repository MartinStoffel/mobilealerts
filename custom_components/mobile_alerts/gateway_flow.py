"""Add gateway (3.1): the gateway sends its data to Home Assistant directly.

On the hub ("Add gateway", GatewaySubentryFlow), or when setting up Mobile
Alerts (config_flow.py: the hub with the gateway, no devices yet). The
steps are shared (GatewaySteps):

1. user / add_gateway: a menu, search the network or enter its IP address
2. discover / manual: find the gateway (UDP, local/gateway.py)
3. settings: Home Assistant's address and port as the gateway should use
   them, and whether the data goes on to the Mobile Alerts cloud
   (confirm_no_forward asks again before turning that off)
4. configure: the gateway gets Home Assistant as its HTTP proxy and
   restarts; after its restart it sends a message through the proxy. Only
   then is it added. Without that message its original setting is written
   back: otherwise its data would reach neither Home Assistant nor the cloud.

Its original proxy setting is stored in the subentry, and in the gateway the
way python-mobilealerts keeps it (if no setting is kept there yet). Removing
the gateway writes it back (__init__.py).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from ipaddress import IPv4Address, IPv4Network, ip_interface
from typing import Any, Final

import voluptuous as vol
from homeassistant.components import network
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import gateways
from .entries import gateway_subentries
from .gateways import (
    CONF_FORWARD,
    CONF_HOST,
    CONF_PROXY_HOST,
    CONF_PROXY_PORT,
    DEFAULT_PROXY_PORT,
    GatewaySettings,
    gateway_route,
    gateway_udp_port,
)
from .local.gateway import (
    UNCHANGED,
    GatewayConfig,
    GatewayError,
    async_discover,
    async_get_config,
    async_set_proxy,
)
from .local.proxy import async_get_proxy_server
from .restore import async_get_restorer

_LOGGER: Final = logging.getLogger(__name__)

CONF_GATEWAY: Final = "gateway"
DEFAULT_GATEWAY_NAME: Final = "MOBILEALERTS-Gateway"

# Seconds to wait for gateways to answer a search
DISCOVERY_SECONDS = 3.0
# Seconds the gateway gets to take the new setting (it restarts: ~10 s)
SET_SECONDS = 45.0
# Seconds to wait for the gateway's first message through Home Assistant
UPLOAD_SECONDS = 60.0


def _gateway_label(config: GatewayConfig) -> str:
    """E.g. "MOBILEALERTS-Gateway · 80123456 · 192.168.1.50"."""
    return f"{config.name} · {config.serial} · {config.address}"


def _gateway_title(config: GatewayConfig) -> str:
    if config.name and config.name != DEFAULT_GATEWAY_NAME:
        return f"{config.name} ({config.serial})"
    return f"Gateway {config.serial}"


def _valid_proxy_host(host: str) -> bool:
    return 0 < len(host) <= 64 and host.isascii() and " " not in host


def _gateway_network(config: GatewayConfig) -> IPv4Network | None:
    """The gateway's network, from its own address and netmask."""
    try:
        return ip_interface(f"{config.ip_address}/{config.netmask}").network
    except ValueError:
        return None


def _outside(config: GatewayConfig, proxy_host: str) -> bool:
    """Whether an address (not a name) is outside the gateway's network."""
    try:
        address = IPv4Address(proxy_host)
    except ValueError:
        return False  # a name, or IPv6 (gateways speak IPv4)
    network = _gateway_network(config)
    return network is not None and address not in network


FlowResult = ConfigFlowResult | SubentryFlowResult
FIND_MENU: Final = ["discover", "manual"]


class GatewaySteps:
    """Steps to add a gateway, shared by "Add gateway" and the first setup."""

    hass: HomeAssistant

    def __init__(self) -> None:
        super().__init__()
        self._found: dict[str, GatewayConfig] = {}
        self._config: GatewayConfig | None = None
        self._settings: GatewaySettings | None = None
        self._task: asyncio.Task[None] | None = None
        self._error: str | None = None
        # Accepted after the warning: Home Assistant's address outside the
        # gateway's network
        self._other_network: str | None = None
        self._none_found = False

    def _configured(self) -> set[str]:
        """The IDs of the gateways added already."""
        raise NotImplementedError

    def _hub_not_loaded(self) -> bool:
        """Whether the hub to add the gateway to isn't running."""
        raise NotImplementedError

    def _async_create_gateway(self, title: str, settings: GatewaySettings) -> Any:
        """Add the gateway (a subentry, or the hub with it)."""
        raise NotImplementedError

    def _async_show_find_menu(self, step_id: str) -> Any:
        """Search the network, or enter the gateway's address."""
        return self.async_show_menu(step_id=step_id, menu_options=FIND_MENU)  # type: ignore[attr-defined]

    async def async_step_discover(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Choose one of the gateways that answered a search."""
        if user_input is not None and user_input.get(CONF_GATEWAY) in self._found:
            return await self._async_use(self._found[user_input[CONF_GATEWAY]])
        try:
            found = await async_discover(
                targets=await gateways.async_discovery_targets(self.hass),
                port=gateway_udp_port(),
                timeout=DISCOVERY_SECONDS,
            )
        except OSError as err:
            _LOGGER.warning("Couldn't search for gateways: %s", err)
            found = []
        configured = self._configured()
        self._found = {
            config.gateway_id: config
            for config in found
            if config.gateway_id not in configured
        }
        if not self._found:
            self._none_found = True
            return await self.async_step_manual()
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="discover",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_GATEWAY): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=gateway_id, label=_gateway_label(config)
                                )
                                for gateway_id, config in self._found.items()
                            ],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Find the gateway at an address.

        The texts name the UDP port asked: a test setting left over (e.g.
        the mock gateways' port) shows at once.
        """
        errors: dict[str, str] = {}
        port = gateway_udp_port()
        host = ""
        if self._none_found:
            errors["base"] = "none_found"
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                # Not a host name: sending to one would look it up while
                # Home Assistant waits
                IPv4Address(host)
            except ValueError:
                errors["base"] = "invalid_host"
            else:
                try:
                    found = await async_discover(
                        targets=[host], port=port, timeout=DISCOVERY_SECONDS
                    )
                except OSError as err:  # e.g. no route
                    _LOGGER.warning("Can't ask %s for a gateway: %s", host, err)
                    found = []
                if found:
                    return await self._async_use(found[0])
                _LOGGER.warning("No gateway answered at %s, UDP port %d", host, port)
                errors["base"] = "no_answer"
        self._none_found = False
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(  # type: ignore[attr-defined]
                vol.Schema({vol.Required(CONF_HOST): str}), user_input
            ),
            errors=errors,
            description_placeholders={"host": host, "port": str(port)},
        )

    async def _async_use(self, config: GatewayConfig) -> FlowResult:
        if config.gateway_id in self._configured():
            return self.async_abort(reason="already_configured")  # type: ignore[attr-defined]
        self._config = config
        return await self.async_step_settings()

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Home Assistant's address and port for the gateway; forwarding."""
        config = self._config
        assert config is not None
        errors: dict[str, str] = {}
        if self._error:
            # The last attempt failed (see async_step_configure)
            errors["base"], self._error = self._error, None
        if user_input is not None:
            proxy_host = user_input[CONF_PROXY_HOST].strip()
            proxy_port = int(user_input[CONF_PROXY_PORT])
            # The port field takes only 1-65535
            if not _valid_proxy_host(proxy_host):
                errors[CONF_PROXY_HOST] = "invalid_proxy_host"
            elif proxy_host != self._other_network and _outside(config, proxy_host):
                # Works only through a router: say so once, then accept it
                self._other_network = proxy_host
                errors["base"] = "other_network"
            else:
                self._settings = GatewaySettings(
                    gateway_id=config.gateway_id,
                    host=config.address,
                    server=config.server,
                    proxy_host=proxy_host,
                    proxy_port=proxy_port,
                    forward=user_input[CONF_FORWARD],
                    original=config.saved_proxy or config.proxy,
                )
                if not self._settings.forward:
                    return await self.async_step_confirm_no_forward()
                return await self.async_step_configure()
        if user_input is None and self._settings is not None:
            user_input = {
                CONF_PROXY_HOST: self._settings.proxy_host,
                CONF_PROXY_PORT: self._settings.proxy_port,
                CONF_FORWARD: self._settings.forward,
            }
        if user_input is None:
            user_input = {
                CONF_PROXY_HOST: await network.async_get_source_ip(
                    self.hass, target_ip=config.address
                ),
                CONF_PROXY_PORT: DEFAULT_PROXY_PORT,
                CONF_FORWARD: True,
            }
        schema = vol.Schema(
            {
                vol.Required(CONF_PROXY_HOST): str,
                vol.Required(CONF_PROXY_PORT): NumberSelector(
                    NumberSelectorConfig(
                        min=1, max=65535, step=1, mode=NumberSelectorMode.BOX
                    )
                ),
                vol.Required(CONF_FORWARD): bool,
            }
        )
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),  # type: ignore[attr-defined]
            errors=errors,
            description_placeholders={
                "gateway": _gateway_label(config),
                "proxy": str(config.proxy),
                "original": str(config.saved_proxy or config.proxy),
                "network": str(_gateway_network(config) or "–"),
            },
        )

    async def async_step_confirm_no_forward(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask again: without forwarding the app gets no more data."""
        if user_input is not None:
            return await self.async_step_configure()
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="confirm_no_forward", data_schema=vol.Schema({})
        )

    async def async_step_configure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Point the gateway at Home Assistant and wait for its first message.

        If that ends before it waited for anything (the hub stopped while
        the dialog was open), the next step follows at once: "progress
        done" without progress shown first makes Home Assistant submit the
        settings again, without end and without letting anything else run.
        """
        if self._task is None:
            self._task = self.hass.async_create_task(self._async_configure())
            if self._task.done():
                return await self._async_configured(progress=False)
        if not self._task.done():
            return self.async_show_progress(  # type: ignore[attr-defined]
                step_id="configure",
                progress_action="configure",
                progress_task=self._task,
            )
        return await self._async_configured(progress=True)

    async def _async_configured(self, *, progress: bool) -> FlowResult:
        """The step after setting the gateway up (self._error: it failed)."""
        task, self._task = self._task, None
        assert task is not None
        if (err := task.exception()) is not None:
            _LOGGER.error("Unexpected error setting up the gateway: %r", err)
            self._error = "unknown_error"
        if progress:
            return self.async_show_progress_done(  # type: ignore[attr-defined]
                next_step_id="settings" if self._error else "finish"
            )
        if self._error:
            return await self.async_step_settings()
        return await self.async_step_finish()

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Add the gateway."""
        config, settings = self._config, self._settings
        assert config is not None and settings is not None
        if settings.gateway_id in self._configured():
            return self.async_abort(reason="already_configured")  # type: ignore[attr-defined]
        return self._async_create_gateway(_gateway_title(config), settings)

    async def _async_configure(self) -> None:
        """Set the gateway's proxy; self._error says why it failed."""
        settings = self._settings
        assert settings is not None
        if self._hub_not_loaded():
            self._error = "hub_not_loaded"
            return
        try:
            server = await async_get_proxy_server(self.hass, settings.proxy_port)
        except OSError as err:
            _LOGGER.warning("Port %d can't be used: %s", settings.proxy_port, err)
            self._error = "port_in_use"
            return
        # Removed before and not restored yet: that mustn't undo this
        (await async_get_restorer(self.hass)).async_cancel(settings.gateway_id)
        uploaded = asyncio.Event()
        # Only its first message counts here (after its restart: the boot-up
        # message); the hub takes its readings once it's added
        stop = server.async_add_gateway(
            gateway_route(
                settings, lambda readings: None, on_upload=lambda code: uploaded.set()
            )
        )
        try:
            await self._async_point_at_home_assistant(settings, uploaded)
        finally:
            # The hub takes over once the gateway is added
            stop()

    async def _async_point_at_home_assistant(
        self, settings: GatewaySettings, uploaded: asyncio.Event
    ) -> None:
        port = gateway_udp_port()
        try:
            config = await async_get_config(
                settings.gateway_id,
                target=settings.host,
                port=port,
                timeout=gateways.ANSWER_SECONDS,
            )
        except GatewayError as err:
            _LOGGER.warning("%s", err)
            self._error = "no_answer"
            return
        original = config.saved_proxy or config.proxy
        if original == settings.proxy:
            # Pointing here already (e.g. left over): no original known
            original = dataclasses.replace(original, enabled=False)
        saved = original if config.saved_proxy is None else UNCHANGED
        wrote_saved = saved is not UNCHANGED
        settings = dataclasses.replace(
            settings, server=config.server, original=original
        )
        self._settings = settings
        try:
            await async_set_proxy(
                config,
                settings.proxy,
                target=settings.host,
                port=port,
                timeout=SET_SECONDS,
                saved=saved,
            )
            async with asyncio.timeout(UPLOAD_SECONDS):
                await uploaded.wait()
        except GatewayError as err:
            _LOGGER.warning("%s", err)
            self._error = "not_taken"
        except asyncio.CancelledError:
            # The dialog was closed: don't leave the gateway pointing here
            self.hass.async_create_background_task(
                self._async_put_back(settings, wrote_saved=wrote_saved),
                f"Put back MOBILE-ALERTS gateway {settings.gateway_id}",
            )
            raise
        except TimeoutError:
            _LOGGER.warning(
                "Gateway %s sent nothing to %s:%d within %d seconds",
                settings.gateway_id,
                settings.proxy_host,
                settings.proxy_port,
                UPLOAD_SECONDS,
            )
            self._error = "no_upload"
        else:
            _LOGGER.info(
                "Gateway %s sends its data to Home Assistant (%s:%d)",
                settings.gateway_id,
                settings.proxy_host,
                settings.proxy_port,
            )
            return
        if not await self._async_put_back(settings, wrote_saved=wrote_saved):
            self._error = "put_back_failed"

    async def _async_put_back(
        self, settings: GatewaySettings, *, wrote_saved: bool
    ) -> bool:
        """Write the gateway's original setting back after a failed attempt.

        wrote_saved: the attempt kept the original in the gateway; cleared.
        """
        port = gateway_udp_port()
        try:
            config = await async_get_config(
                settings.gateway_id,
                target=settings.host,
                port=port,
                timeout=gateways.ANSWER_SECONDS,
            )
            if config.proxy != settings.original or (
                wrote_saved and config.saved_proxy is not None
            ):
                await async_set_proxy(
                    config,
                    settings.original,
                    target=settings.host,
                    port=port,
                    timeout=SET_SECONDS,
                    saved=None if wrote_saved else UNCHANGED,
                )
        except (GatewayError, ValueError) as err:
            _LOGGER.error(
                "Couldn't write the original proxy setting (%s) back to gateway %s: %s",
                settings.original,
                settings.gateway_id,
                err,
            )
            return False
        return True


class GatewaySubentryFlow(GatewaySteps, ConfigSubentryFlow):
    """Add a gateway to the hub."""

    def _hub(self) -> ConfigEntry:
        entry = self.hass.config_entries.async_get_entry(self.handler[0])
        assert entry is not None
        return entry

    def _configured(self) -> set[str]:
        return {
            subentry.unique_id
            for subentry in gateway_subentries(self._hub())
            if subentry.unique_id
        }

    def _hub_not_loaded(self) -> bool:
        # The hub's proxy server takes the gateway's data
        return self._hub().state is not ConfigEntryState.LOADED

    def _async_create_gateway(
        self, title: str, settings: GatewaySettings
    ) -> SubentryFlowResult:
        return self.async_create_entry(
            title=title, data=settings.as_data(), unique_id=settings.gateway_id
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Search the network, or enter the gateway's address."""
        if self._hub_not_loaded():
            return self.async_abort(reason="hub_not_loaded")
        return self._async_show_find_menu("user")
