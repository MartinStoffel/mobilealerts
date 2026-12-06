"""Give removed gateways their original proxy setting back, whatever happens.

Home Assistant keeps a list of the gateways it pointed at itself
(``.storage/mobile_alerts.gateways``), with the address their uploads last
came from, until each has its setting back (3.1). So a gateway is restored
also when:

- it was removed while the hub wasn't loaded (disabled, or it failed): when
  the hub starts again, or when the hub is deleted
- Home Assistant stopped before the restore was done: at the next start
- it couldn't be reached: tried again every RETRY_INTERVAL, and at once when
  an upload comes from a new address (DHCP). A repair notice says what to
  check.
- it didn't restart with its setting (the restart command is one UDP
  packet, which can be lost): its uploads still reach Home Assistant. They
  are watched for CHECK_TIME after a restore; one arriving then means it
  is restarted again, at most MAX_RESTARTS times in a row before the
  repair notice.

Until then its uploads are passed on to its data server, without readings
for the hub: the cloud keeps getting its data while Home Assistant runs.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store

from .const import DOMAIN, MANUAL_URL
from .gateways import GatewaySettings, async_restore_gateway, forwarding_route
from .local.gateway import GatewayError
from .local.proxy import async_get_proxy_server

_LOGGER: Final = logging.getLogger(__name__)

STORAGE_KEY: Final = f"{DOMAIN}.gateways"
STORAGE_VERSION: Final = 1
SAVE_DELAY: Final = 1.0
RETRY_INTERVAL: Final = timedelta(minutes=10)
# After a restore: how long its uploads are watched, and from when one means
# it didn't restart (before, it may still be restarting: seconds)
CHECK_TIME: Final = timedelta(minutes=10)
CHECK_GRACE: Final = 30.0
MAX_RESTARTS: Final = 3
# Repair issue (texts: "issues" in strings.json), one per gateway
ISSUE_NOT_RESTORED: Final = "gateway_not_restored"
RESTORER: Final = "gateway_restorer"


@dataclass(slots=True)
class _Gateway:
    """A gateway on the list: its settings, where its last upload came from."""

    settings: GatewaySettings
    address: str | None = None


class GatewayRestorer:
    """The gateways pointed at Home Assistant, until they're restored.

    One for all hubs (async_get_restorer); see the module docstring.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._gateways: dict[str, _Gateway] = {}
        # Removed gateways being restored: the function that stops passing
        # their uploads on (None: not passed on, e.g. the port is taken)
        self._removed: dict[str, CALLBACK_TYPE | None] = {}
        self._tries: dict[str, asyncio.Task[None]] = {}
        # Removed gateways whose restore failed (a repair notice each)
        self._failed: set[str] = set()
        # Restored gateways whose uploads are watched: since when (loop
        # time), and the function that ends the watch early
        self._checks: dict[str, tuple[float, CALLBACK_TYPE]] = {}
        # Gateways that didn't restart after a restore: restarts tried
        self._restarts: dict[str, int] = {}
        self._unsub_retry: CALLBACK_TYPE | None = None

    def summary(self) -> dict[str, int]:
        """How many gateways are listed, being restored, not reached yet."""
        return {
            "listed": len(self._gateways),
            "being_restored": len(self._removed),
            "not_reached": len(self._failed),
        }

    async def async_load(self) -> None:
        """Read the list."""
        data = await self._store.async_load() or {}
        for gateway_id, item in data.get("gateways", {}).items():
            try:
                settings = GatewaySettings.from_data(item["settings"])
            except (KeyError, TypeError, ValueError):
                _LOGGER.warning("Ignoring stored gateway %s: unreadable", gateway_id)
                continue
            self._gateways[gateway_id] = _Gateway(settings, item.get("address"))

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data, SAVE_DELAY)

    def _data(self) -> dict[str, Any]:
        return {
            "gateways": {
                gateway_id: {
                    "settings": gateway.settings.as_data(),
                    "address": gateway.address,
                }
                for gateway_id, gateway in self._gateways.items()
            }
        }

    @callback
    def _remember(self, settings: GatewaySettings) -> None:
        known = self._gateways.get(settings.gateway_id)
        if known is None:
            self._gateways[settings.gateway_id] = _Gateway(settings)
        elif known.settings != settings:
            known.settings = settings
        else:
            return
        self._save()

    @callback
    def async_track(self, settings: GatewaySettings) -> None:
        """A gateway of a hub: on the list; added again, it isn't restored."""
        self._remember(settings)
        self.async_cancel(settings.gateway_id)

    @callback
    def async_cancel(self, gateway_id: str) -> None:
        """Stop restoring this gateway now (it's being added again).

        It stays on the list: if no hub has it at the next start, it's
        restored then.
        """
        if gateway_id not in self._removed:
            return
        if (stop := self._removed.pop(gateway_id)) is not None:
            stop()
        if (task := self._tries.pop(gateway_id, None)) is not None:
            task.cancel()
        self._end_check(gateway_id)
        self._restarts.pop(gateway_id, None)
        self._resolved(gateway_id)

    @callback
    def async_seen(self, gateway_id: str, address: str) -> None:
        """An upload of this gateway came from this address."""
        gateway = self._gateways.get(gateway_id)
        if gateway is None or gateway.address == address:
            return
        tried = {gateway.address, gateway.settings.host}
        gateway.address = address
        self._save()
        if gateway_id in self._removed and address not in tried:
            self._try(gateway_id)  # moved (DHCP): try it there now

    async def async_restore(self, settings: GatewaySettings) -> None:
        """The gateway was removed: give it its setting back (in the background).

        Until then its uploads go on to its data server.
        """
        gateway_id = settings.gateway_id
        self._remember(settings)
        if gateway_id in self._removed:
            return
        self._removed[gateway_id] = None
        try:
            server = await async_get_proxy_server(self.hass, settings.proxy_port)
        except OSError as err:
            _LOGGER.debug(
                "Can't pass the data of gateway %s on until it's restored: %s",
                gateway_id,
                err,
            )
        else:
            if gateway_id not in self._removed:
                return  # added again meanwhile
            self._removed[gateway_id] = server.async_add_gateway(
                forwarding_route(
                    settings,
                    on_contact=lambda address: self.async_seen(gateway_id, address),
                    on_upload=lambda code, body: self._uploaded(gateway_id),
                )
            )
        if gateway_id in self._removed:
            self._try(gateway_id)

    async def async_restore_removed(self, configured: Iterable[str]) -> None:
        """Restore the gateways on the list that no hub has any more."""
        configured = set(configured)
        for gateway_id, gateway in list(self._gateways.items()):
            if gateway_id not in configured and gateway_id not in self._removed:
                await self.async_restore(gateway.settings)

    @callback
    def _try(self, gateway_id: str) -> None:
        """Try to restore the gateway now, unless a try is running.

        A watch of its uploads ends (a successful try starts a new one).
        """
        if gateway_id not in self._tries:
            self._end_check(gateway_id)
            self._tries[gateway_id] = self.hass.async_create_background_task(
                self._async_try(gateway_id),
                f"Restore MOBILE-ALERTS gateway {gateway_id}",
            )

    async def _async_try(self, gateway_id: str) -> None:
        gateway = self._gateways[gateway_id]
        try:
            await async_restore_gateway(
                self.hass,
                gateway.settings,
                [gateway.address] if gateway.address else [],
                restart=gateway_id in self._restarts,
            )
        except GatewayError as err:
            self._restore_failed(gateway, err)
        else:
            if self._removed[gateway_id] is None:
                self._done(gateway_id)  # uploads not passed on: none to watch
            else:
                self._start_check(gateway_id)
        finally:
            if self._tries.get(gateway_id) is asyncio.current_task():
                del self._tries[gateway_id]

    @callback
    def _start_check(self, gateway_id: str) -> None:
        """Restored: watch its uploads for a while (see _uploaded)."""

        @callback
        def _passed(_now: datetime) -> None:
            self._checks.pop(gateway_id, None)
            self._done(gateway_id)

        self._end_check(gateway_id)
        self._checks[gateway_id] = (
            self.hass.loop.time(),
            # Home Assistant stopping: it's still listed, checked after start
            async_call_later(
                self.hass,
                CHECK_TIME,
                HassJob(
                    _passed, "MOBILE-ALERTS restore check", cancel_on_shutdown=True
                ),
            ),
        )

    @callback
    def _end_check(self, gateway_id: str) -> None:
        if (check := self._checks.pop(gateway_id, None)) is not None:
            check[1]()

    @callback
    def _uploaded(self, gateway_id: str) -> None:
        """An upload of a removed gateway: after its restore, it didn't restart."""
        check = self._checks.get(gateway_id)
        if check is None or self.hass.loop.time() - check[0] < CHECK_GRACE:
            return
        self._end_check(gateway_id)
        restarts = self._restarts.get(gateway_id, 0) + 1
        self._restarts[gateway_id] = restarts
        if restarts > MAX_RESTARTS:
            self._restore_failed(
                self._gateways[gateway_id],
                GatewayError(
                    f"it still sends its data to Home Assistant after "
                    f"{MAX_RESTARTS} restarts"
                ),
            )
            return
        _LOGGER.warning(
            "Gateway %s still sends its data to Home Assistant: it didn't restart "
            "with its setting. Restarting it again",
            gateway_id,
        )
        self._try(gateway_id)

    @callback
    def _done(self, gateway_id: str) -> None:
        """Restored, and it uses its setting: off the list."""
        if (stop := self._removed.pop(gateway_id, None)) is not None:
            stop()
        self._restarts.pop(gateway_id, None)
        del self._gateways[gateway_id]
        self._save()
        if gateway_id in self._failed:
            _LOGGER.info("Gateway %s is restored after all", gateway_id)
        self._resolved(gateway_id)

    @callback
    def _restore_failed(self, gateway: _Gateway, err: GatewayError) -> None:
        settings = gateway.settings
        if settings.gateway_id in self._failed:
            _LOGGER.debug("Gateway %s still not restored: %s", settings.gateway_id, err)
            return
        self._failed.add(settings.gateway_id)
        _LOGGER.error(
            "Couldn't give gateway %s its original proxy setting (%s) back: %s. "
            "Until then Home Assistant passes its data on to the cloud, and tries "
            "again every %d minutes (see Settings > Repairs)",
            settings.gateway_id,
            settings.original,
            err,
            RETRY_INTERVAL.total_seconds() // 60,
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{ISSUE_NOT_RESTORED}_{settings.gateway_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_NOT_RESTORED,
            translation_placeholders={
                "gateway": settings.serial,
                "host": gateway.address or settings.host,
                "original": str(settings.original),
                "proxy": f"{settings.proxy_host}:{settings.proxy_port}",
            },
            learn_more_url=f"{MANUAL_URL}#repair-notices",
        )
        self._update_retry()

    @callback
    def _resolved(self, gateway_id: str) -> None:
        """Restored, or added again: no notice, no more tries."""
        if gateway_id in self._failed:
            self._failed.discard(gateway_id)
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{ISSUE_NOT_RESTORED}_{gateway_id}"
            )
            self._update_retry()

    @callback
    def _update_retry(self) -> None:
        if self._failed and self._unsub_retry is None:
            self._unsub_retry = async_track_time_interval(
                self.hass, self._retry, RETRY_INTERVAL, cancel_on_shutdown=True
            )
        elif not self._failed and self._unsub_retry is not None:
            self._unsub_retry()
            self._unsub_retry = None

    @callback
    def _retry(self, _now: datetime) -> None:
        for gateway_id in list(self._failed):
            if gateway_id not in self._checks:
                self._try(gateway_id)


async def async_get_restorer(hass: HomeAssistant) -> GatewayRestorer:
    """The restorer, with its list read.

    Not made in async_setup: Home Assistant doesn't set Mobile Alerts up
    while its hub is disabled, but still calls async_remove_entry.
    """
    domain_data = hass.data.setdefault(DOMAIN, {})
    existing: GatewayRestorer | asyncio.Future[GatewayRestorer] | None = (
        domain_data.get(RESTORER)
    )
    if isinstance(existing, GatewayRestorer):
        return existing
    if existing is not None:
        return await asyncio.shield(existing)
    loading: asyncio.Future[GatewayRestorer] = hass.loop.create_future()
    domain_data[RESTORER] = loading
    restorer = GatewayRestorer(hass)
    try:
        await restorer.async_load()
    except BaseException as err:
        del domain_data[RESTORER]
        loading.set_exception(err)
        loading.exception()  # nobody else may be waiting
        raise
    domain_data[RESTORER] = restorer
    loading.set_result(restorer)
    return restorer
