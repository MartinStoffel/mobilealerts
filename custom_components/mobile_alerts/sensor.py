"""Support for the Mobile Alerts service."""

import logging
from datetime import timedelta
from typing import Final

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_DEVICE_ID, CONF_NAME, CONF_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import (
    CONF_DEVICES,
    CONF_PHONE_ID,
    DOMAIN,
    MANUFACTURER,
    SCAN_INTERVAL_MINUTES,
    UI_DEVICES_PHONE_ID,
)
from .coordinator import (
    MobileAlertsConfigEntry,
    MobileAlertsCoordinator,
    async_get_coordinator,
)
from .device import DEVICE_MODELS, get_sensor_type_override
from .entries import (
    device_subentries,
    gateway_subentries,
    ui_device_ids,
    yaml_device_ids,
)
from .gateway_sensor import gateway_entities
from .gateways import GatewaySettings
from .models import DeviceConfig
from .sensor_classes import (
    MobileAlertsACPowerSensor,
    MobileAlertsBatterySensor,
    MobileAlertsCO2Sensor,
    MobileAlertsContactSensor,
    MobileAlertsHumiditySensor,
    MobileAlertsLastSeenSensor,
    MobileAlertsPressureSensor,
    MobileAlertsRainFlowSensor,
    MobileAlertsRainSensor,
    MobileAlertsSensor,
    MobileAlertsTemperatureSensor,
    MobileAlertsWaterSensor,
    MobileAlertsWindDirectionDegreesSensor,
    MobileAlertsWindDirectionSensor,
    MobileAlertsWindGustSensor,
    MobileAlertsWindSpeedSensor,
)

_LOGGER: Final = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=SCAN_INTERVAL_MINUTES)

SENSOR_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_DEVICE_ID): cv.string,
        vol.Required(CONF_NAME): cv.string,
        vol.Required(CONF_TYPE): cv.string,
    }
)

PLATFORM_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_PHONE_ID): cv.string,
        vol.Required(CONF_DEVICES): vol.All(cv.ensure_list, [SENSOR_SCHEMA]),
    },
    extra=vol.ALLOW_EXTRA,
)

# Entity class per entity type: a measurement key, or an override like "water"
MEASUREMENT_TYPE_MAP = {
    "t1": MobileAlertsTemperatureSensor,
    "t2": MobileAlertsTemperatureSensor,
    "t3": MobileAlertsTemperatureSensor,
    "t4": MobileAlertsTemperatureSensor,
    "h": MobileAlertsHumiditySensor,
    "h1": MobileAlertsHumiditySensor,
    "h2": MobileAlertsHumiditySensor,
    "h3": MobileAlertsHumiditySensor,
    "h4": MobileAlertsHumiditySensor,
    "r": MobileAlertsRainSensor,
    "rf": MobileAlertsRainFlowSensor,
    "ws": MobileAlertsWindSpeedSensor,
    "wg": MobileAlertsWindGustSensor,
    "wd": MobileAlertsWindDirectionSensor,
    "wd_degrees": MobileAlertsWindDirectionDegreesSensor,
    "w": MobileAlertsContactSensor,  # Window/door contact sensor (Boolean True/False)
    "water": MobileAlertsWaterSensor,  # Water sensor (MA10350)
    "ac_power": MobileAlertsACPowerSensor,  # AC mains power sensor (MA10870)
    "ap": MobileAlertsPressureSensor,  # Air Pressure in hPa (MA10238)
    "ppm": MobileAlertsCO2Sensor,  # CO2 / Air Quality in ppm (MA10402)
    # Generic sensor class for unmapped types (will use default parent class behavior)
    # This includes key press sensors from MA 10880 Wireless Switch
    "kp1t": MobileAlertsSensor,  # Key Press 1 Type
    "kp1c": MobileAlertsSensor,  # Key Press 1 Counter
    "kp2t": MobileAlertsSensor,  # Key Press 2 Type
    "kp2c": MobileAlertsSensor,  # Key Press 2 Counter
    "kp3t": MobileAlertsSensor,  # Key Press 3 Type
    "kp3c": MobileAlertsSensor,  # Key Press 3 Counter
    "kp4t": MobileAlertsSensor,  # Key Press 4 Type
    "kp4c": MobileAlertsSensor,  # Key Press 4 Counter
}


def build_entities(
    coordinator: MobileAlertsCoordinator,
    cfg: DeviceConfig,
    device_info: DeviceInfo,
) -> list[SensorEntity | BinarySensorEntity]:
    """Create the entities of one device, configured in the UI or in YAML.

    The entity types, and with them the unique IDs, come from the device's
    model, or from cfg.legacy_types when the model is unknown (YAML, entries
    from before 2.0). Every device also gets Battery and Last Seen.
    """
    model_keys = DEVICE_MODELS.get(cfg.model_id or "", {}).get("measurement_keys")
    if model_keys:
        # Some models use a key for something else, e.g. MA10350: t2 = water
        types = [
            get_sensor_type_override(cfg.model_id, key) or key
            for key in sorted(model_keys)
        ]
    else:
        types = list(cfg.legacy_types)

    def entity_config(entity_type: str) -> dict[str, str]:
        return {
            CONF_DEVICE_ID: cfg.device_id,
            CONF_NAME: cfg.name,
            CONF_TYPE: entity_type,
        }

    entities: list[SensorEntity | BinarySensorEntity] = []
    for entity_type in types:
        sensor_class = MEASUREMENT_TYPE_MAP.get(entity_type)
        if sensor_class is None:
            _LOGGER.debug(
                "No entity for value %s of device %s", entity_type, cfg.device_id
            )
            continue
        entities.append(
            sensor_class(coordinator, entity_config(entity_type), device_info)
        )
        # Wind direction has a second entity, in degrees
        if entity_type == "wd" and "wd_degrees" not in types:
            entities.append(
                MobileAlertsWindDirectionDegreesSensor(
                    coordinator, entity_config("wd_degrees"), device_info
                )
            )
    entities.append(
        MobileAlertsBatterySensor(coordinator, entity_config("battery"), device_info)
    )
    entities.append(
        MobileAlertsLastSeenSensor(coordinator, entity_config("last_seen"), device_info)
    )
    return entities


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Platform setup from YAML configuration."""
    _LOGGER.debug("async_setup_platform called for Mobile Alerts YAML setup")

    phone_id = config.get(CONF_PHONE_ID, "")

    # YAML devices without phone_id share one coordinator; the hub has its own
    if not phone_id:
        phone_id = UI_DEVICES_PHONE_ID

    # Devices that are also in the hub (UI) are skipped: the UI wins.
    # All entries count, loaded or not: at startup this can run before the
    # entries are set up, and a disabled entry still owns its entities.
    configured_in_ui = ui_device_ids(hass)

    # One device per device ID: the YAML items list its values one by one
    names: dict[str, str] = {}
    types_by_device: dict[str, list[str]] = {}
    warned: set[str] = set()
    for device in config.get(CONF_DEVICES, []):
        device_id = device[CONF_DEVICE_ID]
        if device_id in configured_in_ui:
            if device_id not in warned:
                _LOGGER.warning(
                    "Mobile Alerts device '%s' (%s) is configured in both YAML "
                    "(configuration.yaml) and as a config entry (via the UI). "
                    "To avoid this warning, please remove the device from "
                    "configuration.yaml. The UI configuration will take precedence. "
                    "If you are migrating from YAML to UI configuration, you can "
                    "safely delete the YAML entries.",
                    device[CONF_NAME],
                    device_id,
                )
                warned.add(device_id)
            continue
        names.setdefault(device_id, device[CONF_NAME])
        types_by_device.setdefault(device_id, []).append(device[CONF_TYPE])

    _LOGGER.info(
        "Setting up Mobile Alerts sensors from YAML: phone_id=%s, %d device(s)",
        phone_id,
        len(types_by_device),
    )

    if not types_by_device:
        _LOGGER.warning("No devices configured in YAML")
        return

    # Shared by the YAML devices of the same phone id; created if needed
    coordinator = await async_get_coordinator(hass, phone_id)
    yaml_device_ids = (
        hass.data[DOMAIN].setdefault("yaml_device_ids", {}).setdefault(phone_id, set())
    )
    for device_id in types_by_device:
        coordinator.add_device(device_id)
        yaml_device_ids.add(device_id)

    # One batched request, so the YAML devices have data right away
    await coordinator.async_refresh()

    entities: list[SensorEntity | BinarySensorEntity] = []
    for device_id, types in types_by_device.items():
        cfg = DeviceConfig(
            device_id=device_id,
            name=names[device_id],
            legacy_types=tuple(dict.fromkeys(types)),
        )
        # Entities without a config entry get no device in HA; kept anyway
        device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=cfg.name,
            manufacturer=MANUFACTURER,
            model=f"Manual Config - {types[0]}",
            serial_number=device_id,
        )
        entities.extend(build_entities(coordinator, cfg, device_info))

    add_entities(entities)
    _LOGGER.info(
        "Added %d sensor entities for %d YAML device(s)",
        len(entities),
        len(types_by_device),
    )


def entity_unique_ids(
    coordinator: MobileAlertsCoordinator, cfg: DeviceConfig
) -> set[str]:
    """The unique IDs of a device's entities."""
    return {
        entity.unique_id
        for entity in build_entities(coordinator, cfg, device_info(cfg))
        if entity.unique_id is not None
    }


def device_info(cfg: DeviceConfig) -> DeviceInfo:
    """Return the device of a device of the hub."""
    model_id = cfg.model_id or ""
    model_info = DEVICE_MODELS.get(model_id, {})
    return DeviceInfo(
        identifiers={(DOMAIN, cfg.device_id)},
        name=cfg.name,
        manufacturer=model_info.get("manufacturer", MANUFACTURER),
        model=f"{model_id} - {model_info.get('display_name', model_id)}",
        serial_number=cfg.device_id,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MobileAlertsConfigEntry,
    add_entities: AddEntitiesCallback,
) -> None:
    """Set up the entities of the hub's devices, now and when one is added."""
    coordinator = config_entry.runtime_data.coordinator

    @callback
    def add_device_entities(subentry: ConfigSubentry) -> None:
        cfg = DeviceConfig.from_subentry(subentry.data, subentry.title)
        entities = build_entities(coordinator, cfg, device_info(cfg))
        # Ties the entities and their device to the subentry: removing the
        # subentry removes them
        add_entities(entities, config_subentry_id=subentry.subentry_id)
        _LOGGER.debug(
            "Added %d entities for device %s (model %s)",
            len(entities),
            cfg.device_id,
            cfg.model_id,
        )

    config_entry.runtime_data.add_device_entities = add_device_entities
    for subentry in device_subentries(config_entry):
        add_device_entities(subentry)

    @callback
    def add_gateway_entities(subentry: ConfigSubentry) -> None:
        runtime = config_entry.runtime_data
        settings = GatewaySettings.from_data(subentry.data)
        add_entities(
            gateway_entities(
                settings,
                subentry.title,
                runtime.status_of(settings.gateway_id),
                runtime.heard,
                lambda: ui_device_ids(hass) | yaml_device_ids(hass),
            ),
            config_subentry_id=subentry.subentry_id,
        )

    config_entry.runtime_data.add_gateway_entities = add_gateway_entities
    for subentry in gateway_subentries(config_entry):
        add_gateway_entities(subentry)
