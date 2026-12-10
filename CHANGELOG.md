# Release History

[Back](./README.md)

## v3.1.0 (Dec 06 2026)

New, optional: **local gateway mode**. Your MOBILE-ALERTS gateway (MA10000) sends its data to Home Assistant first, which updates the entities within seconds and passes the data on to the MOBILE-ALERTS cloud, so the app keeps working. With forwarding and cloud polling off, it works without internet. Nothing changes until you add a gateway. Updating from 3.0 keeps everything as it is. See [Local gateway mode](docs/manual.md#local-gateway-mode).

- **feat**: **Add gateway** on the MOBILE-ALERTS entry: finds the gateway on your network (or takes its IP address), makes Home Assistant its proxy, and adds it only once its first message arrives; otherwise the original setting is written back. Values from the gateway and the cloud go to the same entities; the newer one wins.
- **feat**: **Pass the data on to the MOBILE-ALERTS cloud** (on by default). If the cloud doesn't confirm an upload, the gateway isn't told it was received, so it sends the data again, as it does without Home Assistant.
- **feat**: Option **Poll the MOBILE-ALERTS cloud** (Configure on the entry): turn it off to get the values from your gateways only. A device no gateway hears becomes unavailable after 6 of its transmit periods. If no gateway passes its data on, the cloud isn't read at the start either.
- **feat**: **Removing a gateway gives it its original proxy setting back**, also when it was removed while MOBILE-ALERTS was disabled, when Home Assistant stopped first, or when the gateway couldn't be reached: then Home Assistant passes its data on to the cloud, shows a repair notice and tries again every 10 minutes. If the gateway's data still arrives afterwards, it didn't restart, and Home Assistant restarts it again. Deleting the MOBILE-ALERTS entry does the same for all its gateways.
- **feat**: **Add device → Choose from what my gateways hear**: the sensors your gateways hear that aren't set up yet, with their values, none preselected (they hear your neighbours' sensors too).
- **feat**: Adding the integration also offers **Add a gateway** (the entry is created with it; then add the sensors it hears) and **Nothing yet** (an empty entry), so you no longer need a device ID or phone ID to start.
- **feat**: The model comes from the sensor type (the first two characters of the device ID) as well as from the values, whichever way you add a device, so fewer devices need the model question: an 09… sensor with temperature, cable temperature and humidity is an MA10300, no longer also offered as MA10350 or MA10700.
- **feat**: Each gateway is a device with diagnostic entities: *Last upload* (when it last sent new data, not the same data again), *Data server*, *Sensors heard (last hour)*, *Sensors not set up (last hour)*.
- **feat**: **Download diagnostics** on the entry, without gateway IDs, IP addresses or device IDs.
- **feat**: Repair notices when a gateway's proxy port can't be used, when a removed gateway couldn't get its setting back, and when a gateway sends damaged data (seen once after a long outage). Damaged messages are ignored, also those whose checksum fits by chance: their time is in the future, or more than a day back (such old messages don't count as damaged: after a long outage they can be real).
- **feat**: "Add gateway" warns once when Home Assistant's address isn't in the gateway's network ([Gateways in another network](docs/manual.md#gateways-in-another-network)).
- **change**: In Home Assistant the integration is called **MOBILE-ALERTS**: the integration, the entry, the manufacturer of the devices, the entities' attribution, all texts, the log messages and the documentation. An entry still called "MOBILE-ALERTS" is renamed at the start; a name you gave it stays.
- **change**: The entry's page no longer shows **Add entry**: there is only one MOBILE-ALERTS entry, and the button only said that it was already set up. A leftover entry of another integration with the same name (ha_mobilealerts) now has to be deleted before MOBILE-ALERTS can be added; its repair notice says so.

Also new, separate from the integration: **`scripts/backfill_statistics.py`** fills in Home Assistant's hourly statistics from the history the MOBILE-ALERTS cloud keeps (back to where each sensor's data there ends: 90 days for most sensors, years for some). See [Statistics from the MOBILE-ALERTS cloud](docs/backfill.md).

- **feat**: A report first: per entity the hours Home Assistant is missing, those that are the same and those that differ, with the largest differences. It reads the MOBILE-ALERTS website as a browser would, one request at a time and at most one a second, the sensors' months in turns. After the first refusal it sends no more requests, compares what it read before, and shows the command to read on later.
- **feat**: Imports the missing hours after asking (`--yes` without asking); `--overwrite` also replaces the hours that differ. Make a backup first: an import can't be undone.
- **feat**: Temperature, humidity, air pressure, CO2, wind speed and gusts, wind direction (averaged as angles), and rain (the totals, with sums that continue Home Assistant's), in the unit Home Assistant keeps each entity's statistics in.
- **feat**: The report names the hours that differ where Home Assistant held one value, as it does for hours it wasn't running. `--overwrite` leaves a rain entity's hours that differ as they are while overwriting them would make a later hour's rain negative (right after Home Assistant started again), and says when to run again.
- **feat**: The token and phone ID are never stored or printed.

For developers:

- **feat**: `tests/mock_gateway.py` plays gateways (UDP settings, uploads through their proxy, data sent again every 2 seconds until confirmed, as a real gateway does), with `--upload-every`, `--deaf-file`, `--neighbours` and `--damaged-file`. `scripts/discover_gateways.py` lists the gateways on the network and their settings, read-only.
- **feat**: With debug logging, each upload is logged as one line (`custom_components.mobile_alerts.capture`); `scripts/anonymise_capture.py` turns a log into test data with invented IDs. `tests/fixtures/gateway_capture.jsonl` holds such data from a real gateway, checked against the cloud's readings.
- **feat**: The packet decoder (`local/decoder.py`), the gateway's UDP settings (`local/gateway.py`) and the proxy (`local/proxy.py`) don't need Home Assistant.
- **feat**: The mock API server also plays the MOBILE-ALERTS website's measurement pages, with a history per sensor, for the backfill script's tests.

## v3.0.0 (Dec 05 2026)

All sensors are now in one entry, **MOBILE-ALERTS**, each as a device under it. Updating converts your device entries automatically and keeps your devices, entities, entity IDs, names, areas, disabled settings and history. **Make a backup before updating**: going back to 2.x means restoring it. See [Upgrading to 3.0](docs/manual.md#upgrading-to-30). Needs Home Assistant 2025.3 or newer.

- **feat**: One entry, **MOBILE-ALERTS**, holds all sensors. Add more with **Add device** on it, change a device's name or model with **Change device** (entities the new model doesn't have are deleted), delete a device on its own.
- **feat**: **Choose from my phone ID**: Home Assistant reads the list of your sensors from the MOBILE-ALERTS website, with the names from the app, and you check the ones to add. The phone ID is used once and not stored. The website may stop answering at any time; entering the device ID always works. See [Choose from your phone ID](docs/manual.md#choose-from-your-phone-id).
- **feat**: Adding, renaming or deleting a device doesn't interrupt the other devices, and a new device shows values right away without an extra request to the cloud.
- **feat**: Your 2.x device entries are converted at the first start, before they load. If converting an entry fails, a repair notice says so, the entry stays as it was, and Home Assistant tries again at the next start.
- **change**: A sensor that is in `configuration.yaml` can't be added in the UI until it's removed there; the dialog says so. Its entity IDs are kept ([Moving a sensor from YAML to the UI](docs/manual.md#moving-a-sensor-from-yaml-to-the-ui)).
- **fix**: MA10450 (indoor and outdoor temperature) and MA10700 (pool sensor with thermo-hygro sensor) had a *Humidity 1* entity that never got a value. MA10450 now has its two temperatures, MA10700 its humidity. The old *Humidity 1* entity shows as no longer provided; delete it in its settings. Both models are now offered when the cloud's values fit them.
- **fix**: The model question was missing its label in Spanish, French, Portuguese and Chinese.
- **fix**: A second **Add integration** dialog for MOBILE-ALERTS showed `already_in_progress` instead of a message.
- **fix**: The action `mobile_alerts.dump_raw_response` returned the previous readings when called again within 10 seconds. It now waits for new ones; within 20 seconds of the last request it returns that request's readings (rate limit).

For developers:

- **feat**: `scripts/registry_snapshot.py --compare BEFORE AFTER --to-hub` checks the conversion into the hub. `scripts/fake_config_entry.py` adds unusable entries (another integration's, a newer version's) for manual tests.
- **feat**: The mock API server also plays the MOBILE-ALERTS website for **Choose from my phone ID**, with faults (`{"web": "blocked" | "down" | "changed"}`) and stale devices (`{"stale": id}`).

## v2.3.3 (Dec 05 2026)

Bug fixes. Updating keeps your devices, entities, entity IDs and history. New: a [user manual](docs/manual.md).

- **fix**: Renaming, reloading, disabling or deleting the device that was added first stopped updates for **all** devices, while their entities kept showing the old values as current. All devices share one poll again, independent of each device's entry.
- **fix**: Deleted or disabled devices were still requested on every poll.
- **fix**: Devices set up at the same time could start several polls in parallel.
- **fix**: An API error while a device was being set up left it without entities and without retrying. The entry now shows "Retrying setup" and recovers by itself.
- **fix**: Errors the MOBILE-ALERTS API reports in its answer (`success: false`) were ignored, so the entities kept showing old values. Now they are unavailable until the next successful poll.
- **fix**: A device missing from the API response showed its entities as "unknown" or with old values. Now they are unavailable.
- **fix**: The Battery entity always showed "OK": it read a field the API doesn't send. It now reads the low-battery flag the API reports.
- **fix**: Adding a device could remove the stored readings of all other devices until the next poll.
- **fix**: A value the device doesn't report (e.g. YAML `type: t2` on a sensor without external probe) logged `Invalid value for entity ...: unknown` on every poll. The entity is now unavailable, without warnings.
- **fix**: A device configured in YAML and in the UI could end up with duplicate or missing entities, depending on what Home Assistant set up first. The UI entry now always wins, and YAML never takes over the entities of a disabled UI entry.
- **fix**: The action `mobile_alerts.dump_raw_response` made one API request per device; now one in total.
- **fix**: "Device ... not found in API response" is no longer logged as an error on every poll.
- **fix**: Messages "Device not yet supported" (English) and "already configured" (all languages) were missing in the add-device dialog.
- **feat**: Repair notices for an entry created by another integration with the same name (e.g. ha_mobilealerts), and for entries of a newer version after a downgrade.
- **fix**: Air pressure (`ap`) and CO2 / air quality (`ppm`) sensors now report units (`hPa` and `ppm`), device classes (`ATMOSPHERIC_PRESSURE`, `CO2`) and state class `MEASUREMENT`. Previously they used the generic sensor class without a unit, so Home Assistant showed bare numbers and recorded no long-term statistics.
- **fix**: Use `UnitOfRatio.PARTS_PER_MILLION` instead of the deprecated `CONCENTRATION_PARTS_PER_MILLION` (removed in Home Assistant 2027.8). Older Home Assistant versions without `UnitOfRatio` fall back to the old constant.
- **chore**: Requests use Home Assistant's shared HTTP session, with a 30 s timeout.

For developers:

- **chore**: CI runs ruff and pytest on Home Assistant 2025.3, 2026.7.4 and the latest release.
- **feat**: The mock API server can simulate API errors, timeouts, missing devices and low battery, and logs the requests (see [Manual Testing Scripts](scripts/Manual%20Testing%20Scripts.md)). `MOBILE_ALERTS_SCAN_INTERVAL_SECONDS` polls faster for manual tests.
- **feat**: `scripts/registry_snapshot.py` compares what Home Assistant stores about MOBILE-ALERTS before and after an update; an upgrade-contract test keeps unique IDs and entity IDs stable.

## v2.3.2 (Aug 02 2026)

- **chore**: Update dev container to Python 3.14 and pin dependencies to Home Assistant `2026.7.4` (`hassil==3.8.0`, `home-assistant-intents==2026.6.24`, `home-assistant-frontend==20260624.6`). Fixes `ModuleNotFoundError: No module named 'hassil.fuzzy'` crash after login. Also bumps `pip`, `ruff` and test dependencies.
- **fix**: Correct device class for wind gust sensor from `NONE` to `WIND_SPEED` (issue [#56](https://github.com/CestLaGalere/mobilealerts/issues/56)).

## v2.3.1 (June 30 2026)

- **fix**: `lastmeasurement` requests no longer include `phoneid`. Some accounts received `HTTP 400` from the MOBILE-ALERTS API when both `phoneid` and `deviceids` were sent (issue [#54](https://github.com/CestLaGalere/mobilealerts/issues/54)). Discovery still uses `phoneid`.

## v2.3.0 (Mar 06 2026)

- **feat**: Add support for new device MA10870 AC power status sensor [[#51](https://github.com/CestLaGalere/mobilealerts/issues/51)]
- **fix**: Translation of labels did not work because of wrong key handling in sensor classes.

## v.2.2.0 (Dec 26 2025)

- **feat**: Add device TFA Dostmann KLIMA@HOME 30.3060 (based on MOBILE-ALERTS), issue [44](https://github.com/CestLaGalere/mobilealerts/issues/44)
- **feat**: Add device TFA Dostmann Temperature/Humidity Transmitter for WEATHERHUB 30.3303 (based on MOBILE-ALERTS), issue [47](https://github.com/CestLaGalere/mobilealerts/issues/47)
- **chore**: Add button installation description in readme
- **chore**: Show correct manufacturer on device info page, either "MOBILE-ALERTS" or "TFA Dostmann"
- **fix**: Option Symbol (option flow) removed, threw an error 500 (internal server error), issue [47](https://github.com/CestLaGalere/mobilealerts/issues/47)

## v2.1.0 (Dec 15 2025)

- **fix**: Air pressure device MA10238 had wrong humidity key (error) [#40](https://github.com/CestLaGalere/mobilealerts/issues/40)
- **fix**: Fix unit in rain flip counter from mm to none. Count history. Needed a separate sensor. [#41](https://github.com/CestLaGalere/mobilealerts/issues/41)
- **feat**: Add sensor MA10250PRO in device list with existing sensors types [#40](https://github.com/CestLaGalere/mobilealerts/issues/40)
- **feat**: Add sensor MA10410 weather station [#45](https://github.com/CestLaGalere/mobilealerts/issues/45)
- **feat**: Add service `Dump Raw API Response` which can be called by user. The service dumps the raw json for all configured devices.
- **chore**: Adapt readme.md with better log info and describe how to count the rain sensor (with use of Utility Meters)


## v2.0.0 (Dec 3 2025)

- **feat**: Add a device via UI on page Settings -> Device & services -> Integrations -> MOBILE-ALERTS, Current YAML configuration still works in parallel, information for migration in readme
- **feat**: The entity types and device models are regognized during setup automatically or when similar sensor types user is asked which device he adds (list of potential devices).
- **feat**: Bundle all Entities of a physical device into a device on HA (issue [#35](https://github.com/CestLaGalere/mobilealerts/issues/35))
- **feat**: Added entities battery status and last seen timestamp for each device (issue [#19](https://github.com/CestLaGalere/mobilealerts/issues/19))
- **feat**: Added water sensor for MA 10350 (must be confirmed by issue owner) [#5](https://github.com/CestLaGalere/mobilealerts/issues/5)
- **feat**: Multi language support. All labes are translated in de, es, fr, pt, zh-Hans

For developers:

- **chore**: Large sensor.py file splittet in smaler files (sensor, coordinator, sensor_classes, ap)
- **chore**: Warning Log for unknown new device types with API result for better issue support
- **feat**: .devcontainer folder with short readme. HA developing is based on dev containers (VS Code remote exension WSL or SSH). More info on [HA Documentation](https://developers.home-assistant.io/docs/setup_devcontainer_environment/)
- **feat**: Unit tests (pytest) for sensors, api, config_flow
- **feat**: New Mock-API server with all Device Types MA10xxx as json string. This allows 1:1 testting in browser with HA installed in dev container. (see [Document Manual Testing Scripts.md](scripts/Manual Testing Scripts.md))

## v1.3.0 (Jul 7 2025)

- **feat**: use `async_refresh` instead of `async_config_entry_first_refresh` during setup_platform HA 2025.11 compliance #31
- **fix**: HA Core warnings
- **fix**: replace banned `async_timeout` by `asyncio.timeout`
- **fix**: logging typo, cleanup unused variable
- **fix**: clean up or deprecations, typings, warnings, formating from HA Core
- **chore**: better changelog

## v1.3.0-beta1 (Jun 14 2025)

- **feat**: use `async_refresh` instead of `async_config_entry_first_refresh` during setup_platform HA 2025.11 compliance #31
- **fix**: HA Core warnings
- **fix**: replace banned `async_timeout` by `asyncio.timeout`
- **fix**: logging typo, cleanup unused variable
- **fix**: clean up or deprecations, typings, warnings, formating from HA Core
- **chore**: better changelog

## v1.2.3 (Aug 22 2024)

- **fix**: HA 2025.5 compliance #28 #26

## v1.2.2 (Jan 11 2024)

- **fix**: casting type to float #16

## v1.2.1 (Jan 9 2024)

- **fix**: Sensor `_attr_native_value` type casting #15
- **fix**: upgrade deprecated `LENGTH_MILLIMETERS` to `UnitOfLength.MILLIMETERS` #14

## v1.2.0 (Dec 11 2023)

- **fix**: add allowed ranges for humidity and temperature #8
- **feat**: binary sensor MobileAlertsWaterSensor #5

## v1.2.0-beta1 (Jun 16 2023)

- **feat**: binary sensor MobileAlertsWaterSensor #5

## v1.1.1 (16 Jun 2023)

- MobileAlertsRainSensor SensorDeviceClass changed to PRECIPITATION

## v1.1.0 (9 Jun 2023)

- Domain change - BREAKING CHANGE, change mobilealerts in config yaml to mobile_alerts
- Temperature and Rain Sensor classes created
- can see icon of this integration in UI
- Refactoring - python types, formating, etc..
- GitHub actions - on each push code is validate if contains correct manifest.json and hacs.json
- native HA attributes and properties - no need to override lot - just write to correct properties
- docs improvement

## v1.x (18 Jan 23)

- now calls the MOBILE-ALERTS api rather than scraping the web page
- Breaking The type is now the key defined in the MOBILE-ALERTS api
- phoneid is optional
