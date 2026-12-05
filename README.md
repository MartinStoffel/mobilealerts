# mobilealerts for Home Assistant

Reads your Mobile Alerts sensors (also TFA Dostmann WEATHERHUB and KLIMA@HOME) from the Mobile Alerts cloud into Home Assistant: temperature, humidity, rain, wind, air pressure, CO2, contacts, water detectors and more, each sensor as a device with battery status and last-seen time.

## Documentation

- **[User manual](docs/manual.md)**: installation, adding devices, entities, rain per period, YAML, updating, troubleshooting, removal
- **[Supported devices](docs/supported_devices.md)**: all supported models and their values
- **[Version history](CHANGELOG.md)**

## Installation

You need the [Home Assistant Community Store (HACS)](https://www.hacs.xyz/docs/use/).

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=CestLaGalere&repository=mobilealerts&category=integration)

Or in HACS add `https://github.com/cestlagalere/mobilealerts` as a custom repository of type **Integration**. Download **Mobile Alerts** and restart Home Assistant.

## Quick start

1. **Settings → Devices & services → Add integration → Mobile Alerts**.
2. Enter the sensor's device ID (12 characters, shown in the Mobile Alerts app, e.g. `090005AC99E2`) and optionally a name.
3. Repeat for each sensor (**Add entry** on the Mobile Alerts integration page).

Values are updated every 10 minutes. Sensors configured in YAML still work; see [YAML configuration](docs/manual.md#yaml-configuration-deprecated) for moving them to the UI.

## Problems and new devices

See [Troubleshooting](docs/manual.md#troubleshooting). If your device isn't supported or shows wrong values, [open an issue](https://github.com/cestlagalere/mobilealerts/issues) with the model number and the output of the `mobile_alerts.dump_raw_response` action (device IDs replaced by `X`).

## Development

The integration uses Home Assistant's [DataUpdateCoordinator](https://developers.home-assistant.io/docs/integration_fetching_data/): one coordinator polls all devices in one request.

- Dev container: see [.devcontainer](.devcontainer/readme.md).
- Tests: `python -m pytest tests`; CI also runs `ruff check`.
- Manual tests against a mock API server, and the upgrade test procedure: [Manual Testing Scripts](scripts/Manual%20Testing%20Scripts.md).
