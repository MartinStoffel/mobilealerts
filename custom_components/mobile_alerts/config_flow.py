"""Config flow for Mobile Alerts: the hub and its devices.

Adding the integration creates the hub entry ("Mobile Alerts") with the first
device as a subentry. More devices: "Add device" on the hub (subentry flow).
Both use the same steps for a device: enter its ID, the integration reads it
once and recognizes the model; ambiguous models are asked for.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import ApiError, MobileAlertsApi
from .const import (
    CONF_MODEL_ID,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    HUB_TITLE,
    HUB_UNIQUE_ID,
    SUBENTRY_DEVICE,
)
from .device import DEVICE_MODELS, find_all_matching_models
from .entries import is_hub, ui_device_ids, yaml_device_ids
from .models import DeviceConfig, Reading

_LOGGER = logging.getLogger(__name__)

DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_DEVICE_ID): cv.string,
        vol.Optional(CONF_NAME): cv.string,
    }
)

type ModelCandidates = list[tuple[str, dict[str, Any]]]


@dataclass
class _Detection:
    """Result of reading a device once to recognize its model."""

    error: str | None = None
    candidates: ModelCandidates = field(default_factory=list)


async def _async_detect_model(hass: HomeAssistant, device_id: str) -> _Detection:
    """Read a device from the cloud and find the models matching its values."""
    _LOGGER.debug("Validating device %s via API", device_id)
    try:
        api = MobileAlertsApi(async_get_clientsession(hass))
        reading = (await api.async_fetch([device_id])).get(device_id)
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

    candidates = find_all_matching_models(reading.measurement)
    if not candidates:
        _LOGGER.error(
            "Could not detect device model for device %s. Raw measurement data: %s. "
            "Device data: %s. Please report this as an issue with the full log output.",
            device_id,
            dict(reading.measurement),
            dict(reading.attributes),
        )
        return _Detection(error="device_not_supported")
    _LOGGER.debug("Device %s matches models %s", device_id, [m for m, _ in candidates])
    return _Detection(candidates=candidates)


def _model_label(model_info: dict[str, Any]) -> str:
    return f"{model_info['name']} - {model_info['display_name']}"


class _DeviceSteps:
    """Steps for one device, shared by the hub flow and the subentry flow."""

    hass: HomeAssistant

    def __init__(self) -> None:
        super().__init__()
        self._device_id = ""
        self._device_name = ""
        self._candidates: ModelCandidates = []

    def _async_create_device(
        self, device_id: str, title: str, model_id: str
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Create the device (the hub with it, or a subentry)."""
        raise NotImplementedError

    async def _async_step_device(
        self, user_input: dict[str, Any] | None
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
                elif len(detection.candidates) == 1:
                    model_id, model_info = detection.candidates[0]
                    _LOGGER.info("Device %s identified as %s", device_id, model_id)
                    return self._async_create_device(
                        device_id, device_name or model_info["display_name"], model_id
                    )
                else:
                    self._device_id = device_id
                    self._device_name = device_name
                    self._candidates = detection.candidates
                    return await self.async_step_select_model()

        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="user", data_schema=DEVICE_SCHEMA, errors=errors
        )

    async def async_step_select_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult | SubentryFlowResult:
        """Ask for the model when several have the same values.

        Example: MA10300 and MA10350 both report t1, t2 and h; t2 is a cable
        temperature on the MA10300 and the water detector on the MA10350.
        """
        candidates = dict(self._candidates)
        if not candidates:
            return self.async_abort(reason="device_not_supported")  # type: ignore[attr-defined]

        if user_input is not None:
            model_id = user_input.get(CONF_MODEL_ID)
            if model_id not in candidates:
                _LOGGER.error("Selected model %s not found in candidates", model_id)
                return self.async_abort(reason="device_not_supported")  # type: ignore[attr-defined]
            _LOGGER.info(
                "User selected model %s for device %s", model_id, self._device_id
            )
            return self._async_create_device(
                self._device_id,
                self._device_name or candidates[model_id]["display_name"],
                model_id,
            )

        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="select_model",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MODEL_ID): vol.In(
                        {
                            model_id: _model_label(info)
                            for model_id, info in self._candidates
                        }
                    ),
                }
            ),
            description_placeholders={"device_id": self._device_id},
        )


class MobileAlertsConfigFlow(_DeviceSteps, ConfigFlow, domain=DOMAIN):
    """Set up the hub with its first device."""

    VERSION = CONFIG_ENTRY_VERSION

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Devices can be added to the hub (not to 2.x device entries)."""
        if not is_hub(config_entry):
            return {}
        return {SUBENTRY_DEVICE: DeviceSubentryFlow}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the hub with its first device; only one hub."""
        await self.async_set_unique_id(HUB_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        return await self._async_step_device(user_input)

    def _async_create_device(
        self, device_id: str, title: str, model_id: str
    ) -> ConfigFlowResult:
        return self.async_create_entry(
            title=HUB_TITLE,
            data={},
            subentries=[
                {
                    "subentry_type": SUBENTRY_DEVICE,
                    "title": title,
                    "unique_id": device_id,
                    "data": {CONF_DEVICE_ID: device_id, CONF_MODEL_ID: model_id},
                }
            ],
        )


class DeviceSubentryFlow(_DeviceSteps, ConfigSubentryFlow):
    """Add a device to the hub, or change one."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a device."""
        return await self._async_step_device(user_input)

    def _async_create_device(
        self, device_id: str, title: str, model_id: str
    ) -> SubentryFlowResult:
        return self.async_create_entry(
            title=title,
            data={CONF_DEVICE_ID: device_id, CONF_MODEL_ID: model_id},
            unique_id=device_id,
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
            default = cfg.model_id if cfg.model_id in choices else next(iter(choices))
            schema[vol.Required(CONF_MODEL_ID, default=default)] = vol.In(choices)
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
        candidates = (
            dict(find_all_matching_models(reading.measurement)) if reading else {}
        )
        if cfg.model_id in DEVICE_MODELS:
            candidates.setdefault(cfg.model_id, DEVICE_MODELS[cfg.model_id])
        return {
            model_id: _model_label(info)
            for model_id, info in sorted(candidates.items())
        }
