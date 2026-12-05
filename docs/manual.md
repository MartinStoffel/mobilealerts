# Mobile Alerts for Home Assistant — User manual

This manual describes version 3.0.0. [Back to the README](../README.md)

- [What the integration does](#what-the-integration-does)
- [Installation](#installation)
- [Adding devices](#adding-devices)
  - [Enter a device ID](#enter-a-device-id)
  - [Choose from your phone ID](#choose-from-your-phone-id)
- [Changing and deleting devices](#changing-and-deleting-devices)
- [Entities](#entities)
- [Rain per hour, day, month or year](#rain-per-hour-day-month-or-year)
- [YAML configuration (deprecated)](#yaml-configuration-deprecated)
- [Updating](#updating)
  - [Upgrading to 3.0](#upgrading-to-30)
- [Troubleshooting](#troubleshooting)
- [Removing the integration](#removing-the-integration)

## What the integration does

The integration reads your Mobile Alerts sensors from the Mobile Alerts cloud, the same data the Mobile Alerts app shows. Sensors sold as TFA Dostmann WEATHERHUB and KLIMA@HOME work too. See the [list of supported devices](supported_devices.md).

- All sensors are in one entry, **Mobile Alerts**. Each sensor is a device under it, with its own entities.
- You add a sensor by its **device ID**, or choose your sensors from a list with your **phone ID**. No account is needed.
- Home Assistant needs internet access. Your gateway keeps sending to the cloud as before; nothing changes on the gateway or in the app.
- All devices are read together in one request every **10 minutes**. A value in Home Assistant can therefore be up to 10 minutes older than in the app.

## Installation

You need the [Home Assistant Community Store (HACS)](https://www.hacs.xyz/docs/use/) and Home Assistant 2025.3 or newer.

1. Open the repository in HACS with this button, or in HACS add `https://github.com/cestlagalere/mobilealerts` as a custom repository of type **Integration**:

   [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=CestLaGalere&repository=mobilealerts&category=integration)

2. Download **Mobile Alerts**.
3. Restart Home Assistant.

## Adding devices

- **The first devices:** **Settings → Devices & services → Add integration**, search for **Mobile Alerts**. This creates the **Mobile Alerts** entry with them.
- **More devices later:** on the Mobile Alerts integration page, **Add device**.

Both ask how you want to add devices: **Enter a device ID** or **Choose from my phone ID**.

Adding a device doesn't interrupt the others: their values stay, and the new device shows values right away.

### Enter a device ID

The device ID has 12 characters, for example `090005AC99E2`; the Mobile Alerts app shows it for every sensor.

1. Choose **Enter a device ID**.
2. Enter the **device ID** and, optionally, a **name**. Without a name the device is named after its model.
3. **Submit**. The integration reads the sensor once and recognizes its model from the values it reports.
4. Some models report the same values, for example the MA10300 (cable temperature) and the MA10350 (water detector). Then you are asked which model you have. Choose carefully: the model decides what the values mean. You can correct it later ([Changing and deleting devices](#changing-and-deleting-devices)).

![Adding a device](mobile_alerts%20add%20device.png)

If adding fails:

| Message | What to do |
| --- | --- |
| Device ID must be 12 characters long | Check the ID in the app. |
| This device is already configured | It's already a device of the Mobile Alerts entry. |
| This device is configured in configuration.yaml … | See [Moving a sensor from YAML to the UI](#moving-a-sensor-from-yaml-to-the-ui). |
| Device not found / Device is offline or has not sent any data yet | The cloud has no recent data for this sensor. Check in the app that it is updating, then try again. |
| Device not yet supported | Your model isn't known yet. See [A device is not supported](#a-device-is-not-supported-or-shows-wrong-values). |
| API error during validation | The Mobile Alerts cloud didn't answer. Try again later. |

### Choose from your phone ID

The app's dashboard lists your sensors under the app's **phone ID**: 12 digits, shown in the Mobile Alerts app under **Settings**. With it, Home Assistant can show you all your sensors at once, with the names you gave them in the app.

1. Choose **Choose from my phone ID** and enter the phone ID.
2. A list of your sensors appears: name from the app · device ID · model · last report.
   - **Preselected:** sensors that reported in the last 24 hours.
   - **Not listed:** sensors that are already set up.
   - **Named above the list, can't be chosen:** sensors the cloud has no data for, and sensors whose model isn't supported yet.
3. Check the sensors you want and **Submit**.
4. For each chosen sensor with several matching models, you are asked for its model, one after the other.

The devices get their names from the app.

**What you should know about the phone ID:**

- The list comes from the Mobile Alerts website (`measurements.mobile-alerts.eu`), not from the documented Mobile Alerts API, which has no such list. The website answers only web browsers, so for this request Home Assistant identifies itself as a browser.
- The phone ID is used for this one request. It is not stored and not written to the log.
- Anyone who knows your phone ID can read your sensors on that website. Don't post it.
- The app's action log shows each request as a dashboard query ("Abfragen des Dashboards").
- The website can change or stop answering at any time. Then the dialog shows an error; **Enter a device ID** always works. Reading the values every 10 minutes never uses the website.

If it fails:

| Message | What to do |
| --- | --- |
| The phone ID consists of 12 digits | Check the phone ID in the app under Settings. |
| No devices found for this phone ID | The website doesn't know this phone ID, or no sensors are on its dashboard. Check the phone ID. |
| All devices of this phone ID are already set up | Nothing to add. |
| The devices of this phone ID that aren't set up yet can't be added | They have no data in the cloud, or their model isn't supported. The log has the details. |
| Couldn't read the device list from the Mobile Alerts website | The website didn't answer, refused the request or has changed. Use **Enter a device ID**. |

## Changing and deleting devices

On the Mobile Alerts integration page, each device has a ⋮ menu:

- **Change device** changes its **name** and its **model**. Only models that match the values the device reports are offered.
  - A new name applies to the device and its entities at once. Their entity IDs stay as they are.
  - Another model gives the device the entities of that model. Entities of the old model that the new one doesn't have are deleted. The entry restarts for this, so all its devices are unavailable for a moment.
- **Delete** removes the device and its entities. Their recorded history stays until Home Assistant purges it.

Changing the name and deleting a device don't interrupt the other devices.

## Entities

Each device gets one entity per value it reports, plus:

- **Battery**: `OK` or `Low`.
- **Last Seen**: when the cloud last received data from the sensor.

![A device with its entities](mobile_alerts%20device%20detail.png)

| Entity | Unit | Notes |
| --- | --- | --- |
| Temperature T1 … T4 | °C | T2 is the external or cable sensor on many models. |
| Humidity, Humidity 1 … 4 | % | |
| Rain Quantity Total | mm | Total since the sensor started; never resets. See [Rain per period](#rain-per-hour-day-month-or-year). |
| Rain Counter Total | — | Number of rain flips (0.258 mm each); never resets. |
| Wind Speed, Wind Gust | your unit | Shown in the wind speed unit of your unit system; you can change it per entity. |
| Wind Direction | — | N, NNE, … NNW. |
| Wind Direction (Degrees) | ° | 0 … 337.5. |
| Air Pressure | hPa | |
| Air Quality | ppm | CO2 concentration. |
| Window Contact | — | Open or closed (MA10800). |
| Water Detected | — | Water detector (MA10350). |
| AC Power | — | Mains power present (MA10870). |
| Key Press 1 … 4 Type / Counter | — | Wireless switch (MA10880). |

### When entities are unavailable

| What you see | Meaning |
| --- | --- |
| All Mobile Alerts entities unavailable | The last request to the Mobile Alerts cloud failed. They come back with the next successful request, at most 10 minutes later. The log shows `Error communicating with API`. |
| All entities of one device unavailable | The cloud has no current data for this sensor: battery, range or gateway. Check the sensor in the app. |
| All entities of a device you just added unavailable | The cloud didn't answer when the device was added (log: `Could not read the new devices`). They get values with the next update. |
| One entity unavailable | The sensor doesn't report this value, for example a YAML `type: t2` on a sensor without an external probe. |
| The **Mobile Alerts** entry shows **Retrying setup** | The cloud didn't answer while the entry was being set up, for example at a start of Home Assistant. Home Assistant retries by itself. |

## Rain per hour, day, month or year

The rain entities count up forever. For rainfall per period, create a **Utility Meter** helper per period:

1. **Settings → Devices & services → Helpers → Create helper → Utility Meter**.
2. Input sensor: your **Rain Quantity Total** entity.
3. Meter reset cycle: hourly, daily, monthly or yearly.

The helper starts at 0 at the start of each period. In YAML:

```yaml
utility_meter:
  rain_daily:
    source: sensor.garden_rain_quantity_total # your Rain Quantity Total entity
    cycle: daily
  rain_monthly:
    source: sensor.garden_rain_quantity_total
    cycle: monthly
```

See the [Utility Meter documentation](https://www.home-assistant.io/integrations/utility_meter/).

## YAML configuration (deprecated)

Sensors configured in `configuration.yaml` still work, but they get no device in Home Assistant and no new features. Use the UI for new sensors.

```yaml
sensor:
  - platform: mobile_alerts
    devices:
      - device_id: 012345678901
        name: Outside Temp
        type: t1
      - device_id: 012345678901
        name: Outside Humidity
        type: h
```

`type` is the key of the value in the [Mobile Alerts API](https://mobile-alerts.eu/info/public_server_api_documentation.pdf): `t1`–`t4` (temperature), `h`, `h1`–`h4` (humidity), `r` (rain total), `rf` (rain flips), `ws` (wind speed), `wg` (gust), `wd` (wind direction, also creates the degrees entity), `w` (window contact), `ap` (air pressure), `ppm` (CO2), `kp1t`–`kp4c` (key presses), `water` (water detector of the MA10350), `ac_power` (AC power of the MA10870). Every device also gets Battery and Last Seen.

A sensor that is in `configuration.yaml` and in the Mobile Alerts entry is read only for the entry; the log warns that it is configured in both.

### Moving a sensor from YAML to the UI

The entity IDs stay the same, so automations and history keep working.

1. Remove the sensor from `configuration.yaml` and restart Home Assistant. Its entities stay, shown as unavailable.
2. Add the sensor with its device ID ([Adding devices](#adding-devices)). Its entities get values again, with their entity IDs.

While the sensor is still in `configuration.yaml`, adding it says *This device is configured in configuration.yaml*.

## Updating

Update in HACS and restart Home Assistant. Your devices, entities, entity IDs, names, areas and history stay as they are.

Make a backup before updating (**Settings → System → Backups**). Restoring it is the only way back after an update that converts your entries, such as 3.0; if that happens, the release notes say so.

### Upgrading to 3.0

Version 3.0 keeps all sensors in one entry, **Mobile Alerts**. Before, each sensor had an entry of its own. At the first start of 3.0, Home Assistant converts the entries, before any of them loads.

**Before updating:** make a backup (**Settings → System → Backups**). Going back to 2.x is only possible by restoring it. 3.0 needs Home Assistant 2025.3 or newer.

**What changes:**

- The integration page shows one entry, **Mobile Alerts**, with your sensors as devices under it. The other entries are gone. The log has `Converting … Mobile Alerts device entries into devices of the hub`.
- Each device is listed under the entry with the name it was added with. Its device page keeps the name it shows now.
- More sensors: **Add device** on the entry (before: **Add entry**). New: [Choose from your phone ID](#choose-from-your-phone-id), and [Change device](#changing-and-deleting-devices).
- A sensor in `configuration.yaml` can no longer be added in the UI at the same time; see [Moving a sensor from YAML to the UI](#moving-a-sensor-from-yaml-to-the-ui).

**What's kept:** each sensor's device page, its entities, entity IDs, names, icons, areas, labels, hidden and disabled settings, history and long-term statistics. Automations, scripts and dashboards keep working.

**Disabled entries:** the device of a disabled entry stays disabled, now as a disabled device under **Mobile Alerts**. Enable it in its device settings (✏️ → **Enabled**). If all entries were disabled, the Mobile Alerts entry is disabled.

**If converting fails:** the entry that couldn't be converted stays as it was, and its device is unavailable. **Settings → Repairs** shows *Mobile Alerts couldn't convert a device* ([Repair notices](#repair-notices)). Home Assistant tries again at every start.

**Going back to 2.x:** restore the backup made before the update. 2.x can't read the converted entry, so its devices stay unavailable; 2.3.3 also shows the notice *Mobile Alerts was downgraded*. Don't delete the entry instead.

## Troubleshooting

### Repair notices

The integration reports problems it can't solve itself under **Settings → Repairs**.

**Mobile Alerts couldn't convert a device.** The update to 3.0 couldn't move a sensor's entry into the **Mobile Alerts** entry; the notice names the entry and the error. The entry stays as it was and its device is unavailable. Home Assistant tries again at every start; if the notice is still there after a restart, [open an issue](https://github.com/cestlagalere/mobilealerts/issues) with the Mobile Alerts lines of the log. Don't delete the entry: that also deletes the settings of its device and entities. The notice disappears once the entry is converted.

**Mobile Alerts entry from another integration.** An entry of the Mobile Alerts integration has no device ID. It was created by a different integration with the same name, usually [ha_mobilealerts](https://github.com/PlusPlus-ua/ha_mobilealerts), which reads the gateway on your network. This integration can't use the entry; it shows **Migration error**, the log has an error `has no device id: not created by this integration` at every start, and the entry stays untouched. If you don't need it any more, delete it (**Settings → Devices & services → Mobile Alerts**, entry ⋮ → **Delete**). The notice disappears with it.

**Mobile Alerts was downgraded.** A newer version of Mobile Alerts converted your entries, and the installed older version can't read them: they show **Migration error** and their devices are unavailable. Either update Mobile Alerts again in HACS and restart, or restore the backup made before the update. Don't delete the entries: that also deletes the settings of their devices and entities.

### Debug logging

**Settings → Devices & services → Mobile Alerts → ⋮ → Enable debug logging**, wait for a few updates, then **Disable debug logging** to download the log. Or permanently in `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.mobile_alerts: debug
```

### Raw data from the cloud

The action `mobile_alerts.dump_raw_response` reads the devices of the Mobile Alerts entry and returns what the cloud sent: **Developer tools → Actions**, choose **Mobile Alerts: Dump Raw API Response**, **Perform action**. If they were read in the last 20 seconds, it returns those readings without asking the cloud again (the cloud allows 3 requests per sensor and minute). Sensors configured in YAML are not included.

```json
{
  "success": true,
  "timestamp": "2026-12-05T14:05:30.123456+00:00",
  "entries_count": 1,
  "data": {
    "01KCCRFDK1PK4KVVGB2TC404B5": {
      "devices": [
        {
          "deviceid": "XXXXXXXXXXXX",
          "lastseen": 1765662669,
          "lowbattery": false,
          "measurement": { "idx": 870953, "ts": 1765662668, "c": 1765662669, "lb": false, "t1": 23.3, "h": 43.0, "ap": 1026.7 }
        }
      ]
    }
  }
}
```

### A device is not supported or shows wrong values

[Open an issue](https://github.com/cestlagalere/mobilealerts/issues) with:

- the model number (e.g. MA10238) and name,
- the output of `mobile_alerts.dump_raw_response`, or the log line `Could not detect device model for device …` written when adding the device,
- what you expected and what you got.

Replace your device IDs with `X` before posting. Never post your phone ID.

## Removing the integration

1. Delete the **Mobile Alerts** entry: **Settings → Devices & services → Mobile Alerts**, ⋮ next to the entry → **Delete**. All its devices and entities are removed; their recorded history stays until Home Assistant purges it.
2. Remove `mobile_alerts` sensors from `configuration.yaml`, if any.
3. Remove **Mobile Alerts** in HACS and restart Home Assistant.
