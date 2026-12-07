# MOBILE-ALERTS for Home Assistant

Reads your MOBILE-ALERTS sensors (also TFA Dostmann WEATHERHUB and KLIMA@HOME) from the MOBILE-ALERTS cloud into Home Assistant: temperature, humidity, rain, wind, air pressure, CO2, contacts, water detectors and more, each sensor as a device with battery status and last-seen time.

Optionally, your MOBILE-ALERTS gateway sends its data to Home Assistant directly ([local gateway mode](docs/manual.md#local-gateway-mode)): new values within seconds, and the app keeps working. With a gateway it also works [without internet](docs/manual.md#without-internet).

Everything is described in the **[user manual](docs/manual.md)**.

## Documentation

- **[User manual](docs/manual.md)**: installation, adding devices, entities, [local gateway mode](docs/manual.md#local-gateway-mode), rain per period, YAML, updating (also [upgrading to 3.0](docs/manual.md#upgrading-to-30)), troubleshooting, removal
- **[Supported devices](docs/supported_devices.md)**: all supported models and their values
- **[Statistics from the MOBILE-ALERTS cloud](docs/backfill.md)**: a separate script that compares Home Assistant's hourly statistics with the cloud's history and fills in the missing hours
- **[Version history](CHANGELOG.md)**

## Installation

You need the [Home Assistant Community Store (HACS)](https://www.hacs.xyz/docs/use/).

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=CestLaGalere&repository=mobilealerts&category=integration)

Or in HACS add `https://github.com/cestlagalere/mobilealerts` as a custom repository of type **Integration**. Download **MOBILE-ALERTS** and restart Home Assistant. Needs Home Assistant 2025.3 or newer.

**Updating from 2.x:** make a backup first. Version 3.0 converts your device entries into one entry, **MOBILE-ALERTS**, and keeps your entities, entity IDs and history; going back to 2.x means restoring the backup. See [Upgrading to 3.0](docs/manual.md#upgrading-to-30).

## Quick start

1. **Settings → Devices & services → Add integration → MOBILE-ALERTS**.
2. Choose **Enter a device ID** (12 characters, shown in the MOBILE-ALERTS app, e.g. `090005AC99E2`), or **Choose from my phone ID** to pick your sensors from a list with their names from the app. With a gateway you can also start with **Add a gateway** and then add the sensors it hears; **Nothing yet** creates the entry empty.
3. More sensors later: **Add device** on the MOBILE-ALERTS integration page.
4. Optional: **Add gateway** on the same page for [local gateway mode](docs/manual.md#local-gateway-mode).

Values are updated every 10 minutes, within seconds in local gateway mode. Sensors configured in YAML still work; see [YAML configuration](docs/manual.md#yaml-configuration-deprecated) for moving them to the UI.

## Problems and new devices

See [Troubleshooting](docs/manual.md#troubleshooting). If your device isn't supported or shows wrong values, [open an issue](https://github.com/cestlagalere/mobilealerts/issues) with the model number and the output of the `mobile_alerts.dump_raw_response` action (device IDs replaced by `X`).

## Development

One config entry, the hub, holds the devices and gateways as config subentries. Its [DataUpdateCoordinator](https://developers.home-assistant.io/docs/integration_fetching_data/) polls all devices in one request; devices added or removed are applied without a reload. Gateways upload through an HTTP proxy in Home Assistant (`local/proxy.py`); their sensor messages are decoded by `local/decoder.py`.

- Dev container: see [.devcontainer](.devcontainer/readme.md).
- Tests: `python -m pytest tests`; CI also runs `ruff check`.
- Manual tests with the mock cloud and mock gateways, the upgrade test and tests with real hardware: [Manual testing guide](scripts/Manual%20Testing%20Scripts.md).

## License

MIT, see [LICENSE](LICENSE).
