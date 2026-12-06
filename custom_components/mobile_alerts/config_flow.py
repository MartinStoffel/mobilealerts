"""Config flow for Mobile Alerts: the hub and its devices.

Adding the integration creates the hub entry ("Mobile Alerts") with the first
devices as subentries. More devices: "Add device" on the hub (subentry flow).
Both offer the same two ways (menu):

- Enter a device ID: the integration reads the device once and recognizes
  its model.
- Choose from phone ID: the device list of the phone comes from the Mobile
  Alerts web viewer (web_viewer.py), one API request reads them all; the user
  picks devices from the list.

"Add device" on a hub with gateways (3.1) also offers the sensors they hear,
with their values, none preselected: the gateways hear neighbours' sensors
too. Their messages give the model and the first values, without a request.

Ambiguous models are asked for, one device after the other.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.util import dt as dt_util

from .api import ApiError, MobileAlertsApi
from .const import (
    CONF_DEVICES,
    CONF_MODEL_ID,
    CONF_PHONE_ID,
    CONF_POLL_CLOUD,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    HUB_TITLE,
    HUB_UNIQUE_ID,
    SUBENTRY_DEVICE,
    SUBENTRY_GATEWAY,
)
from .coordinator import HeardSensor, async_keep_pending_readings
from .device import (
    DEVICE_MODELS,
    find_models_for_device,
    find_models_for_sensor_type,
    get_sensor_type_override,
)
from .entries import gateway_subentries, is_hub, ui_device_ids, yaml_device_ids
from .gateway_flow import GatewaySteps, GatewaySubentryFlow
from .gateways import GatewaySettings
from .local.decoder import NOT_CONNECTED, OUT_OF_RANGE
from .models import DeviceConfig, Reading
from .web_viewer import (
    PhoneSensor,
    UnknownPhoneIdError,
    WebViewerError,
    async_fetch_phone_sensors,
)

_LOGGER = logging.getLogger(__name__)

DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_DEVICE_ID): cv.string,
        vol.Optional(CONF_NAME): cv.string,
    }
)
PHONE_SCHEMA = vol.Schema({vol.Required(CONF_PHONE_ID): cv.string})
# The phone ID: 12 digits (the web viewer's form, the API documentation)
PHONE_ID_PATTERN = re.compile(r"[0-9]{12}")

# The menu in front of both flows. "Add device" on a hub with gateways also
# offers the sensors they hear (GATEWAY_OPTION).
ADD_MENU = ["device", "phone"]
GATEWAY_OPTION = "gateway"

# Values in the list of heard sensors (key, unit), at most MAX_LABEL_VALUES
HEARD_VALUES = (
    ("t1", "°C"),
    ("t2", "°C"),
    ("t3", "°C"),
    ("t4", "°C"),
    ("h", "%"),
    ("h1", "%"),
    ("h2", "%"),
    ("h3", "%"),
    ("h4", "%"),
    ("ppm", "ppm"),
    ("ap", "hPa"),
    ("r", "mm"),
    ("ws", "m/s"),
    ("wg", "m/s"),
)
MAX_LABEL_VALUES = 4

# Devices from the phone that reported this recently are preselected
RECENTLY_SEEN = timedelta(hours=24)

type ModelCandidates = list[tuple[str, dict[str, Any]]]


@dataclass
class _Detection:
    """Result of reading a device once to recognize its model."""

    error: str | None = None
    candidates: ModelCandidates = field(default_factory=list)
    reading: Reading | None = None
    read_at: datetime | None = None  # when the API returned the reading


@dataclass
class _NewDevice:
    """A device being added."""

    device_id: str
    name: str  # from the user or the app; empty: the model's name
    candidates: ModelCandidates
    # Read to recognize the model; the hub uses it instead of a request
    reading: Reading | None = None
    read_at: datetime | None = None  # when the API returned the reading
    model_id: str | None = None  # once known
    values: str = ""  # for the list of heard sensors: "21.4 °C, 40 %"

    @property
    def last_seen(self) -> datetime | None:
        return self.reading.last_seen if self.reading else None

    @property
    def title(self) -> str:
        assert self.model_id is not None
        return self.name or DEVICE_MODELS[self.model_id]["display_name"]

    @property
    def label(self) -> str:
        """Its entry in the list: name · ID · models · values · last seen."""
        seen = (
            dt_util.as_local(self.last_seen).strftime("%Y-%m-%d %H:%M")
            if self.last_seen
            else "–"
        )
        models = " / ".join(model_id for model_id, _ in self.candidates)
        return " · ".join(
            part
            for part in (self.name, self.device_id, models, self.values, seen)
            if part
        )

    @property
    def subentry_data(self) -> dict[str, str]:
        assert self.model_id is not None
        return {CONF_DEVICE_ID: self.device_id, CONF_MODEL_ID: self.model_id}


async def _async_detect_model(hass: HomeAssistant, device_id: str) -> _Detection:
    """Read a device from the cloud and find the models matching its values."""
    _LOGGER.debug("Validating device %s via API", device_id)
    try:
        api = MobileAlertsApi(async_get_clientsession(hass))
        reading = (await api.async_fetch([device_id])).get(device_id)
        read_at = dt_util.utcnow()
    except ApiError as err:
        _LOGGER.error("API error validating device %s: %s", device_id, err)
        return _Detection(error="api_error")
    except Exception:
        _LOGGER.exception("Unexpected error validating device %s", device_id)
        return _Detection(error="unknown_error")

    if reading is None:
        _LOGGER.warning("Device %s not found in API response", device_id)
        return _Detection(error="device_not_found")
    if not reading.measurement:
        _LOGGER.warning(
            "Device %s has no measurement data (may be offline). Device data: %s",
            device_id,
            dict(reading.attributes),
        )
        return _Detection(error="device_offline_no_data")

    candidates = _matching_models(reading)
    if not candidates:
        return _Detection(error="device_not_supported")
    _LOGGER.debug("Device %s matches models %s", device_id, [m for m, _ in candidates])
    return _Detection(candidates=candidates, reading=reading, read_at=read_at)


def _matching_models(reading: Reading) -> ModelCandidates:
    """The models matching a reading's values and its device's sensor type.

    None logs the values to report.
    """
    candidates = find_models_for_device(reading.device_id, reading.measurement)
    if not candidates:
        _LOGGER.error(
            "Could not detect device model for device %s. Raw measurement data: %s. "
            "Device data: %s. Please report this as an issue with the full log output.",
            reading.device_id,
            dict(reading.measurement),
            dict(reading.attributes),
        )
    return candidates


def _heard_values(measurement: Mapping[str, Any], candidates: ModelCandidates) -> str:
    """A message's values for the list: "21.4 °C, 40 %".

    Left out: sensor errors, and keys a candidate model uses for something
    else (the MA10350's t2 is its water detector).
    """
    values = [
        f"{value:g} {unit}"
        for key, unit in HEARD_VALUES
        if isinstance(value := measurement.get(key), int | float)
        and value not in (NOT_CONNECTED, OUT_OF_RANGE)
        and not any(
            get_sensor_type_override(model_id, key) for model_id, _ in candidates
        )
    ]
    return ", ".join(values[:MAX_LABEL_VALUES])


def _model_label(model_info: dict[str, Any]) -> str:
    return f"{model_info['name']} - {model_info['display_name']}"


def _names(sensors: list[PhoneSensor]) -> str:
    """Sensors for a step description: "Name (ID), …", or a dash."""
    return (
        ", ".join(
            f"{sensor.name} ({sensor.device_id})" if sensor.name else sensor.device_id
            for sensor in sensors
        )
        or "–"
    )


class _DeviceSteps:
    """Steps to add devices, shared by the hub flow and the subentry flow."""

    hass: HomeAssistant

    def __init__(self) -> None:
        super().__init__()
        self._chosen: list[_NewDevice] = []  # to create, in this order
        self._to_ask: list[_NewDevice] = []  # of those, model still to choose
        self._offered: dict[str, _NewDevice] = {}  # phone: the selectable ones
        self._no_data: list[PhoneSensor] = []
        self._unsupported: list[PhoneSensor] = []
        self._unsupported_heard: list[str] = []

    def _async_create_devices(
        self, devices: list[_NewDevice]
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Create the devices (the hub with them, or subentries)."""
        raise NotImplementedError

    def _add_menu(self) -> list[str]:
        """The ways to add devices."""
        return list(ADD_MENU)

    def _async_show_add_menu(self) -> ConfigFlowResult | SubentryFlowResult:
        """Device ID, phone ID, or what the gateways hear."""
        return self.async_show_menu(step_id="user", menu_options=self._add_menu())  # type: ignore[attr-defined]

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Ask for the device ID, read the device, recognize its model."""
        errors: dict[str, str] = {}
        if user_input is not None:
            device_id = user_input.get(CONF_DEVICE_ID, "").strip().upper()
            device_name = user_input.get(CONF_NAME, "").strip()

            if not device_id:
                errors["base"] = "invalid_device_id"
            elif len(device_id) != 12:
                errors["base"] = "invalid_device_id_format"
            elif device_id in ui_device_ids(self.hass):
                errors["base"] = "already_configured"
            elif device_id in yaml_device_ids(self.hass):
                # Both would provide the same entities
                errors["base"] = "yaml_configured"
            else:
                detection = await _async_detect_model(self.hass, device_id)
                if detection.error:
                    errors["base"] = detection.error
                else:
                    device = _NewDevice(
                        device_id,
                        device_name,
                        detection.candidates,
                        detection.reading,
                        detection.read_at,
                    )
                    self._chosen = [device]
                    self._prepare_models()
                    return await self._async_next_device()

        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="device", data_schema=DEVICE_SCHEMA, errors=errors
        )

    async def async_step_phone(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Ask for the phone ID, read the phone's devices.

        The phone ID is used for this request only: not stored, not logged.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            phone_id = "".join(user_input.get(CONF_PHONE_ID, "").split())
            if not PHONE_ID_PATTERN.fullmatch(phone_id):
                errors["base"] = "invalid_phone_id"
            else:
                await self._async_read_phone(phone_id, errors)
                if not errors:
                    return await self.async_step_select()

        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="phone", data_schema=PHONE_SCHEMA, errors=errors
        )

    async def _async_read_phone(self, phone_id: str, errors: dict[str, str]) -> None:
        """Find the phone's devices that can be added; or set an error."""
        try:
            sensors = await async_fetch_phone_sensors(self.hass, phone_id)
        except UnknownPhoneIdError:
            sensors = []
        except WebViewerError as err:
            _LOGGER.warning(
                "Could not read the device list from the Mobile Alerts website: %s",
                err,
            )
            errors["base"] = "web_viewer_error"
            return
        except Exception:
            _LOGGER.exception("Unexpected error reading the device list")
            errors["base"] = "unknown_error"
            return
        if not sensors:
            errors["base"] = "phone_unknown"
            return

        configured = ui_device_ids(self.hass) | yaml_device_ids(self.hass)
        new = [sensor for sensor in sensors if sensor.device_id not in configured]
        if not new:
            errors["base"] = "no_new_devices"
            return

        # One request for all: the models and when each device reported last
        try:
            api = MobileAlertsApi(async_get_clientsession(self.hass))
            readings = await api.async_fetch(sensor.device_id for sensor in new)
            read_at = dt_util.utcnow()
        except ApiError as err:
            _LOGGER.error("API error reading the devices of the phone: %s", err)
            errors["base"] = "api_error"
            return
        except Exception:
            _LOGGER.exception("Unexpected error reading the devices of the phone")
            errors["base"] = "unknown_error"
            return

        self._offered = {}
        self._no_data = []
        self._unsupported = []
        for sensor in new:
            reading = readings.get(sensor.device_id)
            if reading is None or not reading.measurement:
                self._no_data.append(sensor)
            elif candidates := _matching_models(reading):
                self._offered[sensor.device_id] = _NewDevice(
                    sensor.device_id, sensor.name, candidates, reading, read_at
                )
            else:
                self._unsupported.append(sensor)
        _LOGGER.debug(
            "Phone devices: %d offered, %d without data, %d not supported, "
            "%d already set up",
            len(self._offered),
            len(self._no_data),
            len(self._unsupported),
            len(sensors) - len(new),
        )
        if not self._offered:
            errors["base"] = "no_addable_devices"

    async def async_step_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Choose devices from the phone's list."""
        errors: dict[str, str] = {}
        if user_input is not None and self._take_selection(user_input, errors):
            self._prepare_models()
            return await self._async_next_device()

        recent = dt_util.utcnow() - RECENTLY_SEEN
        preselected = [
            device_id
            for device_id, device in self._offered.items()
            if device.last_seen is not None and device.last_seen >= recent
        ]
        return self._async_show_select(
            "select",
            preselected,
            errors,
            {
                "no_data": _names(self._no_data),
                "unsupported": _names(self._unsupported),
            },
        )

    def _take_selection(
        self, user_input: dict[str, Any], errors: dict[str, str]
    ) -> bool:
        """Choose the selected devices of those offered; False: an error is set."""
        selected = set(user_input.get(CONF_DEVICES, []))
        # Added meanwhile, e.g. in another dialog: no longer offered
        configured = ui_device_ids(self.hass) | yaml_device_ids(self.hass)
        for device_id in configured:
            self._offered.pop(device_id, None)
        # In list order
        self._chosen = [
            device
            for device_id, device in self._offered.items()
            if device_id in selected
        ]
        if selected & configured:
            errors["base"] = "already_configured"
        elif not self._chosen:
            errors["base"] = "select_at_least_one"
        else:
            return True
        return False

    def _async_show_select(
        self,
        step_id: str,
        preselected: list[str] | None,
        errors: dict[str, str],
        placeholders: dict[str, str],
    ) -> ConfigFlowResult | SubentryFlowResult:
        """The list of devices offered (preselected None: nothing is)."""
        options = [
            SelectOptionDict(value=device_id, label=device.label)
            for device_id, device in self._offered.items()
        ]
        # Pre-checked, not a default: a list emptied by the user must not turn
        # into the preselection
        key = (
            vol.Optional(CONF_DEVICES, description={"suggested_value": preselected})
            if preselected is not None
            else vol.Optional(CONF_DEVICES)
        )
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    key: SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _prepare_models(self) -> None:
        """Take the model of devices with one candidate; ask for the others."""
        self._to_ask = []
        for device in self._chosen:
            if len(device.candidates) == 1:
                device.model_id = device.candidates[0][0]
                _LOGGER.info(
                    "Device %s identified as %s", device.device_id, device.model_id
                )
            else:
                self._to_ask.append(device)

    async def _async_next_device(self) -> ConfigFlowResult | SubentryFlowResult:
        """Ask for the next ambiguous model, or create the devices."""
        if self._to_ask:
            return await self.async_step_select_model()
        async_keep_pending_readings(
            self.hass,
            (
                (device.reading, device.read_at)
                for device in self._chosen
                if device.reading and device.read_at
            ),
        )
        return self._async_create_devices(self._chosen)

    async def async_step_select_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Ask for the model when several have the same values.

        Example: MA10300 and MA10350 both report t1, t2 and h; t2 is a cable
        temperature on the MA10300 and the water detector on the MA10350.
        """
        if not self._to_ask:
            return self.async_abort(reason="device_not_supported")  # type: ignore[attr-defined]
        device = self._to_ask[0]
        candidates = dict(device.candidates)

        if user_input is not None:
            model_id = user_input.get(CONF_MODEL_ID)
            if model_id not in candidates:
                _LOGGER.error("Selected model %s not found in candidates", model_id)
                return self.async_abort(reason="device_not_supported")  # type: ignore[attr-defined]
            _LOGGER.info(
                "User selected model %s for device %s", model_id, device.device_id
            )
            device.model_id = model_id
            self._to_ask.pop(0)
            return await self._async_next_device()

        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="select_model",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MODEL_ID): vol.In(
                        {
                            model_id: _model_label(info)
                            for model_id, info in device.candidates
                        }
                    ),
                }
            ),
            description_placeholders={
                "device_id": f"{device.name} ({device.device_id})"
                if device.name
                else device.device_id
            },
        )


class MobileAlertsConfigFlow(_DeviceSteps, GatewaySteps, ConfigFlow, domain=DOMAIN):
    """Set up the hub: with its first devices, a gateway, or nothing yet."""

    VERSION = CONFIG_ENTRY_VERSION

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Devices and gateways can be added to the hub (not to 2.x entries)."""
        if not is_hub(config_entry):
            return {}
        return {
            SUBENTRY_DEVICE: DeviceSubentryFlow,
            SUBENTRY_GATEWAY: GatewaySubentryFlow,
        }

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HubOptionsFlow:
        """The hub's options."""
        return HubOptionsFlow()

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Only the hub has options (not 2.x entries left over)."""
        return is_hub(config_entry)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the hub; only one hub."""
        await self.async_set_unique_id(HUB_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        return self._async_show_add_menu()

    def _add_menu(self) -> list[str]:
        """Devices, a gateway (its devices added later), or nothing yet."""
        return [*ADD_MENU, "add_gateway", "later"]

    async def async_step_later(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The hub without devices: they're added with "Add device"."""
        return self.async_create_entry(title=HUB_TITLE, data={})

    async def async_step_add_gateway(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The hub with a gateway: search the network, or enter its address."""
        return self._async_show_find_menu("add_gateway")

    def _configured(self) -> set[str]:
        return set()  # no hub yet

    def _hub_not_loaded(self) -> bool:
        return False  # created with the gateway

    def _async_create_gateway(
        self, title: str, settings: GatewaySettings
    ) -> ConfigFlowResult:
        return self.async_create_entry(
            title=HUB_TITLE,
            data={},
            subentries=[
                {
                    "subentry_type": SUBENTRY_GATEWAY,
                    "title": title,
                    "unique_id": settings.gateway_id,
                    "data": settings.as_data(),
                }
            ],
        )

    def _async_create_devices(self, devices: list[_NewDevice]) -> ConfigFlowResult:
        return self.async_create_entry(
            title=HUB_TITLE,
            data={},
            subentries=[
                {
                    "subentry_type": SUBENTRY_DEVICE,
                    "title": device.title,
                    "unique_id": device.device_id,
                    "data": device.subentry_data,
                }
                for device in devices
            ],
        )


class HubOptionsFlow(OptionsFlow):
    """The hub's options: whether to read the cloud at every update."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Polling the cloud can be turned off once a gateway is set up."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input[CONF_POLL_CLOUD] and not gateway_subentries(
                self.config_entry
            ):
                errors["base"] = "no_gateway"
            else:
                return self.async_create_entry(data=user_input)
        poll_cloud = self.config_entry.options.get(CONF_POLL_CLOUD, True)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Required(CONF_POLL_CLOUD, default=poll_cloud): bool}
            ),
            errors=errors,
        )


class DeviceSubentryFlow(_DeviceSteps, ConfigSubentryFlow):
    """Add a device to the hub, or change one."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add devices."""
        return self._async_show_add_menu()

    def _add_menu(self) -> list[str]:
        """Also what the gateways hear, while the hub runs with gateways."""
        menu = super()._add_menu()
        if self._heard_sensors() is not None:
            menu.append(GATEWAY_OPTION)
        return menu

    def _heard_sensors(self) -> list[HeardSensor] | None:
        """What the hub's gateways heard; None: the hub has no gateway running."""
        entry = self.hass.config_entries.async_get_entry(self.handler[0])
        if (
            entry is None
            or entry.state is not ConfigEntryState.LOADED
            or not entry.runtime_data.gateways
        ):
            return None
        return entry.runtime_data.heard.newest_first()

    async def async_step_gateway(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose from the sensors the hub's gateways heard; none preselected."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if self._take_selection(user_input, errors):
                self._prepare_models()
                return await self._async_next_device()
        else:
            self._offer_heard(self._heard_sensors() or [])
            if not self._offered:
                return self.async_abort(
                    reason="nothing_heard",
                    description_placeholders={
                        "unsupported": ", ".join(self._unsupported_heard) or "–"
                    },
                )
        return self._async_show_select(
            GATEWAY_OPTION,
            None,
            errors,
            {"unsupported": ", ".join(self._unsupported_heard) or "–"},
        )

    def _offer_heard(self, heard: list[HeardSensor]) -> None:
        """Offer the heard sensors that aren't set up, newest first."""
        configured = ui_device_ids(self.hass) | yaml_device_ids(self.hass)
        self._offered = {}
        self._unsupported_heard = []
        for sensor in heard:
            packet = sensor.packet
            if packet.device_id in configured:
                continue
            reading = packet.to_reading()
            candidates = (
                find_models_for_sensor_type(
                    packet.sensor_type, dict(packet.measurement)
                )
                if packet.supported
                else []
            )
            if not candidates:
                self._unsupported_heard.append(packet.device_id)
                continue
            self._offered[packet.device_id] = _NewDevice(
                packet.device_id,
                "",
                candidates,
                reading,
                sensor.heard_at,
                values=_heard_values(packet.measurement, candidates),
            )
        _LOGGER.debug(
            "Heard sensors: %d offered, %d not supported (%s)",
            len(self._offered),
            len(self._unsupported_heard),
            ", ".join(self._unsupported_heard),
        )

    def _async_create_devices(self, devices: list[_NewDevice]) -> SubentryFlowResult:
        # Devices added meanwhile (e.g. in another dialog while the model
        # questions were open) are left out: adding them would fail
        configured = ui_device_ids(self.hass) | yaml_device_ids(self.hass)
        devices = [device for device in devices if device.device_id not in configured]
        if not devices:
            return self.async_abort(reason="already_configured")
        if len(devices) == 1:
            (device,) = devices
            return self.async_create_entry(
                title=device.title,
                data=device.subentry_data,
                unique_id=device.device_id,
            )
        # Several: a flow creates one subentry, so add them here. No await in
        # between: the hub adds them together.
        entry = self.hass.config_entries.async_get_entry(self.handler[0])
        assert entry is not None
        for device in devices:
            self.hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(device.subentry_data),
                    subentry_type=SUBENTRY_DEVICE,
                    title=device.title,
                    unique_id=device.device_id,
                ),
            )
        return self.async_abort(
            reason="devices_added",
            description_placeholders={
                "count": str(len(devices)),
                "devices": ", ".join(device.title for device in devices),
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change a device's name or model."""
        # Helpers that exist since HA 2025.3 (not _get_reconfigure_subentry)
        entry = self.hass.config_entries.async_get_entry(self.handler[0])
        assert entry is not None
        subentry = entry.subentries[self.context["subentry_id"]]
        cfg = DeviceConfig.from_subentry(subentry.data, subentry.title)

        if user_input is not None:
            data = dict(subentry.data)
            if model_id := user_input.get(CONF_MODEL_ID):
                data[CONF_MODEL_ID] = model_id
            return self.async_update_and_abort(
                entry,
                subentry,
                title=user_input[CONF_NAME].strip() or subentry.title,
                data=data,
            )

        schema: dict[Any, Any] = {
            vol.Required(CONF_NAME, default=subentry.title): cv.string
        }
        # No choice without a known model and without current values
        if choices := await self._async_model_choices(entry, cfg):
            if cfg.model_id in choices:
                schema[vol.Required(CONF_MODEL_ID, default=cfg.model_id)] = vol.In(
                    choices
                )
            else:
                # No model yet (devices from before 2.0): only if chosen; a
                # default would set one when only the name is changed
                schema[vol.Optional(CONF_MODEL_ID)] = vol.In(choices)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(schema),
            description_placeholders={"device_id": cfg.device_id},
        )

    async def _async_model_choices(
        self, entry: ConfigEntry, cfg: DeviceConfig
    ) -> dict[str, str]:
        """The models matching the device's current values, and its own model."""
        reading: Reading | None = None
        if entry.state is ConfigEntryState.LOADED:
            reading = entry.runtime_data.coordinator.get_reading(cfg.device_id)
        if reading is None:
            try:
                api = MobileAlertsApi(async_get_clientsession(self.hass))
                reading = (await api.async_fetch([cfg.device_id])).get(cfg.device_id)
            except ApiError as err:
                _LOGGER.warning(
                    "Could not read device %s for its model choices: %s",
                    cfg.device_id,
                    err,
                )
            except Exception:
                _LOGGER.exception(
                    "Unexpected error reading device %s for its model choices",
                    cfg.device_id,
                )
        candidates = (
            dict(find_models_for_device(cfg.device_id, reading.measurement))
            if reading
            else {}
        )
        if cfg.model_id in DEVICE_MODELS:
            candidates.setdefault(cfg.model_id, DEVICE_MODELS[cfg.model_id])
        return {
            model_id: _model_label(info)
            for model_id, info in sorted(candidates.items())
        }
