# MOBILE-ALERTS for Home Assistant — User manual

This manual describes version 3.1.0. [Back to the README](../README.md)

- [What the integration does](#what-the-integration-does)
- [Installation](#installation)
- [Adding devices](#adding-devices)
  - [Enter a device ID](#enter-a-device-id)
  - [Choose from your phone ID](#choose-from-your-phone-id)
  - [Choose from what your gateways hear](#choose-from-what-your-gateways-hear)
- [Changing and deleting devices](#changing-and-deleting-devices)
- [Entities](#entities)
- [Local gateway mode](#local-gateway-mode)
  - [Without internet](#without-internet)
- [Rain per hour, day, month or year](#rain-per-hour-day-month-or-year)
- [History from the MOBILE-ALERTS cloud](#history-from-the-mobile-alerts-cloud)
- [YAML configuration (deprecated)](#yaml-configuration-deprecated)
- [Updating](#updating)
  - [Upgrading to 3.0](#upgrading-to-30)
- [Troubleshooting](#troubleshooting)
- [Removing the integration](#removing-the-integration)

## What the integration does

The integration reads your MOBILE-ALERTS sensors from the MOBILE-ALERTS cloud, the same data the MOBILE-ALERTS app shows. Sensors sold as TFA Dostmann WEATHERHUB and KLIMA@HOME work too. See the [list of supported devices](supported_devices.md).

- All sensors are in one entry, **MOBILE-ALERTS**. Each sensor is a device under it, with its own entities.
- You add a sensor by its **device ID**, or choose your sensors from a list with your **phone ID**. No account is needed.
- Without a gateway in local gateway mode, Home Assistant needs internet access, and your gateway keeps sending to the cloud as before: nothing changes on the gateway or in the app.
- All devices are read together in one request every **10 minutes**. A value in Home Assistant can therefore be up to 10 minutes older than in the app.
- Optional, since 3.1: **local gateway mode**. Your MOBILE-ALERTS gateway sends its data to Home Assistant first, which gets new values within seconds and passes the data on to the cloud. See [Local gateway mode](#local-gateway-mode). With a gateway, it also works [without internet](#without-internet).

## Installation

You need the [Home Assistant Community Store (HACS)](https://www.hacs.xyz/docs/use/) and Home Assistant 2025.3 or newer.

1. Open the repository in HACS with this button, or in HACS add `https://github.com/cestlagalere/mobilealerts` as a custom repository of type **Integration**:

   [![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=CestLaGalere&repository=mobilealerts&category=integration)

2. Download **MOBILE-ALERTS**.
3. Restart Home Assistant.

## Adding devices

- **The first devices:** **Settings → Devices & services → Add integration**, search for **MOBILE-ALERTS**. This creates the **MOBILE-ALERTS** entry with them.
- **More devices later:** on the MOBILE-ALERTS integration page, **Add device**.

There is only one MOBILE-ALERTS entry, so its page has no **Add entry**; **Add integration** → MOBILE-ALERTS only says that it's already set up.

Both ask how you want to add devices: **Enter a device ID** or **Choose from my phone ID**. With a gateway in [local gateway mode](#local-gateway-mode), **Add device** also offers **Choose from what my gateways hear**.

When you add the integration, two more choices skip the devices for now:

- **Add a gateway**: the **MOBILE-ALERTS** entry is created with your gateway ([Adding a gateway](#adding-a-gateway)), without devices. Then add your sensors with **Add device** → **Choose from what my gateways hear**, without knowing a device ID or phone ID.
- **Nothing yet**: the entry is created empty. Add devices and gateways later on its page.

Adding a device doesn't interrupt the others: their values stay, and the new device shows values right away.

### Enter a device ID

The device ID has 12 characters, for example `090005AC99E2`; the MOBILE-ALERTS app shows it for every sensor.

1. Choose **Enter a device ID**.
2. Enter the **device ID** and, optionally, a **name**. Without a name the device is named after its model.
3. **Submit**. The integration reads the sensor once and recognizes its model from the values it reports and from its sensor type: the first two characters of the device ID (09 for the MA10300, 04 for the MA10350, …).
4. Some models report the same values and have the same type, or a type that isn't known, for example the MA10200 (type 03) and two models whose type isn't known. Then you are asked which model you have. Choose carefully: the model decides what the values mean. You can correct it later ([Changing and deleting devices](#changing-and-deleting-devices)).

![Adding a device](mobile_alerts%20add%20device.png)

If adding fails:

| Message | What to do |
| --- | --- |
| Device ID must be 12 characters long | Check the ID in the app. |
| This device is already configured | It's already a device of the MOBILE-ALERTS entry. |
| This device is configured in configuration.yaml … | See [Moving a sensor from YAML to the UI](#moving-a-sensor-from-yaml-to-the-ui). |
| Device not found / Device is offline or has not sent any data yet | The cloud has no recent data for this sensor. Check in the app that it is updating, then try again. |
| Device not yet supported | Your model isn't known yet. See [A device is not supported](#a-device-is-not-supported-or-shows-wrong-values). |
| API error during validation | The MOBILE-ALERTS cloud didn't answer. Try again later. |

### Choose from your phone ID

The app's dashboard lists your sensors under the app's **phone ID**: 12 digits, shown in the MOBILE-ALERTS app under **Settings**. With it, Home Assistant can show you all your sensors at once, with the names you gave them in the app.

1. Choose **Choose from my phone ID** and enter the phone ID.
2. A list of your sensors appears: name from the app · device ID · model · last report.
   - **Preselected:** sensors that reported in the last 24 hours.
   - **Not listed:** sensors that are already set up.
   - **Named above the list, can't be chosen:** sensors the cloud has no data for, and sensors whose model isn't supported yet.
3. Check the sensors you want and **Submit**.
4. For each chosen sensor with several matching models, you are asked for its model, one after the other.

The devices get their names from the app.

**What you should know about the phone ID:**

- The list comes from the MOBILE-ALERTS website (`measurements.mobile-alerts.eu`), not from the documented MOBILE-ALERTS API, which has no such list. The website answers only web browsers, so for this request Home Assistant identifies itself as a browser.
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
| Couldn't read the device list from the MOBILE-ALERTS website | The website didn't answer, refused the request or has changed. Use **Enter a device ID**. |

### Choose from what your gateways hear

Offered by **Add device** while MOBILE-ALERTS runs with a gateway in [local gateway mode](#local-gateway-mode). The list shows every sensor your gateways heard since MOBILE-ALERTS was last started that isn't set up yet: device ID · model · up to 4 values · when it sent them, newest first.

- **Nothing is preselected.** A gateway hears every MOBILE-ALERTS sensor in range, also your neighbours'. Compare the values with the displays of your sensors before you check one.
- **The model** comes from the values and the sensor type: the first two characters of the device ID. For some types several models fit (type 03: MA10200 and two models whose type isn't known); then you are asked.
- **Named below the list, can't be chosen:** sensors whose values the gateway's messages don't contain in a known form (for example type 17, the MA10870), and sensors whose model isn't supported. Add them with **Enter a device ID**.
- The device gets its first values from the gateway's message, without asking the cloud, and is named after its model.

If nothing new was heard, the dialog says *Your gateways haven't heard a sensor that isn't set up yet*. Most sensors send every few minutes; try again later.

## Changing and deleting devices

On the MOBILE-ALERTS integration page, each device has a ⋮ menu:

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

Each gateway in [local gateway mode](#local-gateway-mode) is a device too, with diagnostic entities:

| Entity | Notes |
| --- | --- |
| Last upload | When the gateway last sent new data. While the cloud doesn't confirm, the gateway sends the same data again every second or two; that doesn't count. |
| Data server | *Takes the data*: the cloud confirmed the last upload. *Not reached or error*: it didn't; the gateway keeps the data and sends it again. *Not passed on*: forwarding is off. Unknown until the first upload. |
| Sensors heard (last hour) | All sensors the gateway heard in the last hour, also your neighbours'. |
| Sensors not set up (last hour) | Those of them that are neither devices of the MOBILE-ALERTS entry nor in YAML: your sensors you haven't added, and your neighbours'. **Add device** → *Choose from what my gateways hear* lists them. |

### When entities are unavailable

| What you see | Meaning |
| --- | --- |
| All MOBILE-ALERTS entities unavailable | The last request to the MOBILE-ALERTS cloud failed. They come back with the next successful request, at most 10 minutes later. The log shows `Error communicating with API`. |
| All entities of one device unavailable | The cloud has no current data for this sensor: battery, range or gateway. Check the sensor in the app. |
| All entities of a device you just added unavailable | The cloud didn't answer when the device was added (log: `Could not read the new devices`). They get values with the next update. |
| One entity unavailable | The sensor doesn't report this value, for example a YAML `type: t2` on a sensor without an external probe. |
| The **MOBILE-ALERTS** entry shows **Retrying setup** | The cloud didn't answer while the entry was being set up, for example at a start of Home Assistant. Home Assistant retries by itself. (With a gateway, the entry starts anyway.) |
| A device unavailable with **Poll the MOBILE-ALERTS cloud** off | No gateway heard it for 6 of its transmit periods (42 minutes for most sensors, 21 for the MA10300). See [Polling the cloud](#polling-the-cloud). |

## Local gateway mode

Normally your MOBILE-ALERTS gateway (MA10000) sends its sensors' data to the MOBILE-ALERTS cloud, and Home Assistant reads it from there every 10 minutes. In local gateway mode, the gateway sends its data to Home Assistant first: Home Assistant becomes the gateway's HTTP proxy, updates the entities within seconds and passes the data on to the cloud, so the app keeps working.

- The gateway passes each sensor message on as it comes, usually within seconds.
- Values from the gateway and from the cloud go to the same entities. The newer one wins.
- Only devices you added are updated. The gateway also hears your neighbours' sensors; those are ignored, but you can add sensors from what it hears ([Choose from what your gateways hear](#choose-from-what-your-gateways-hear)).
- Removing the gateway in Home Assistant gives it its original setting back.

### Requirements

- Home Assistant must reach the gateway on **UDP port 8003** (to read and change its settings), and the gateway must reach Home Assistant on the **proxy port**, TCP 8099 unless you choose another one.
- **Home Assistant in Docker:** host networking (`network_mode: host`) works as is. With bridge networking, forward the proxy port to the container with the same number (`8099:8099`) and enter the Docker host's address in the dialog. The search doesn't work from a bridge network: enter the gateway's IP address.
- Home Assistant must run: while it is stopped or restarting, the gateway can't send its data anywhere, also not to the cloud (see [When Home Assistant isn't running](#when-home-assistant-isnt-running)).

### Adding a gateway

1. On the MOBILE-ALERTS integration page, **Add gateway**. Or, when you add the integration, **Add a gateway**: the MOBILE-ALERTS entry is then created with it.
2. **Search the network** lists the gateways in Home Assistant's own networks. For a gateway in another network, choose **Enter its IP address**; the gateway's IP address is on its web page or in your router.
3. **Gateway settings:**
   - It shows the gateway's current proxy setting and the one it gets back when you remove it.
   - **Home Assistant's address**: suggested from the network the gateway is in. **Port**: 8099.
   - **Pass the data on to the MOBILE-ALERTS cloud**: on keeps the app and its alarms working. Off asks for confirmation: then the cloud gets no more data from this gateway, the app shows no new values, and reading the cloud gets none either.
   - If the address isn't in the gateway's network, the step warns once: see [Gateways in another network](#gateways-in-another-network). Submit again to use it anyway.
4. **Submit.** Home Assistant writes the setting into the gateway, which restarts (about 10 seconds). It is added only when its first message reaches Home Assistant. Otherwise the dialog writes the original setting back and says why.

The gateway is then a device of the MOBILE-ALERTS entry, with [diagnostic entities](#entities).

If adding fails:

| Message | What to do |
| --- | --- |
| No gateway answered the search | Choose **Enter its IP address**. The search reaches only Home Assistant's own networks. |
| No gateway answered at … | Check the address, and that the network lets UDP port 8003 through. |
| This port is in use on Home Assistant's host | Choose another port. |
| The gateway took the setting but sent nothing to Home Assistant | The gateway can't reach Home Assistant at that address and port: firewall, the router between two networks, Docker. Its original setting was written back. |
| The gateway didn't take the setting | Try again. |

### What changes on the gateway

- Its **proxy** setting points at Home Assistant: the gateway's web page shows *Use Proxy: Yes* with Home Assistant's address and port. Nothing else changes.
- Its original proxy setting is kept in Home Assistant and in the gateway, the way the python-mobilealerts library keeps it, so other tools can put it back too.
- The data goes to the data server in the gateway's settings (`www.data199.com`), through the gateway's original HTTP proxy if it had one. Home Assistant passes on only the uploads of gateways you added.
- If the cloud doesn't confirm an upload, Home Assistant doesn't confirm it to the gateway either: the gateway keeps the data and sends it again every second or two, with each new message added, as it does without Home Assistant. Home Assistant uses each message once, as soon as it comes, so its values stay current. Once the cloud answers again, it gets everything the gateway kept, and the app shows the gap filled (tested with a 15-minute outage).

### Polling the cloud

With a gateway you can stop reading the cloud every 10 minutes: MOBILE-ALERTS entry → **Configure** → **Poll the MOBILE-ALERTS cloud** off.

- Home Assistant then reads the cloud only when it starts and when you add a device by its device ID or phone ID. After that only the gateways update the values.
- If none of your gateways passes its data on, the cloud isn't read at the start either: it has nothing new from them. After a restart, a device is then unavailable until its next message: within minutes for most sensors, but rain gauges and contacts only when they send.
- A device stays available while its last value is at most 6 of its transmit periods old: 42 minutes for most sensors, 21 minutes for the MA10300, 36 for the MA10238, 60 for the MA10230. Rain gauges, contacts, switches and unknown types never expire: they send only when something happens, or days apart.
- While no gateway is running (removed, or its port is in use), the cloud is read anyway; the log says so.

### Without internet

With a gateway, MOBILE-ALERTS also works without the cloud:

1. Add the integration with **Add a gateway** (or **Add gateway** on its page), and turn **Pass the data on to the MOBILE-ALERTS cloud** off. With it on and no internet, nobody confirms the gateway's uploads, so it sends its data again every second or two. Forwarding is chosen when you add the gateway: to change it, delete the gateway and add it again.
2. Add your sensors with **Add device** → **Choose from what my gateways hear**. **Enter a device ID** and **Choose from my phone ID** need the internet.
3. **Configure** → **Poll the MOBILE-ALERTS cloud** off.

Then Home Assistant confirms the gateway's uploads itself, with the current time, so the gateway doesn't send them again, and Home Assistant sends nothing to the internet, also not at the start. After a restart, each device is unavailable until its next message. The app and its alarms get no new data from this gateway. This setup hasn't been tested on a network without internet yet.

### Gateways in another network

The search and the gateway's own messages don't cross routers. If the gateway is in another network than Home Assistant (for example a second router, or a mesh system in router mode):

- Add it with **Enter its IP address**.
- The router between the networks must let UDP port 8003 through from Home Assistant to the gateway (usually it does, from the inner network out), and TCP to the proxy port from the gateway to Home Assistant. Behind a second router doing NAT, forward the proxy port on that router to Home Assistant, and enter the router's outer address as Home Assistant's address.
- The dialog warns once that the address isn't in the gateway's network. If the gateway then sends nothing, the dialog writes its original setting back and says so.

### When Home Assistant isn't running

The gateway sends its data only to Home Assistant now. While Home Assistant is stopped, restarting, updating or can't be reached, also the cloud gets nothing new from this gateway, and the app shows no new values for that time.

The gateway keeps the messages that weren't confirmed and sends them all at once when Home Assistant answers again:

- In tests with one gateway and 15 sensors, outages of 6 to 35 minutes came through complete in four of five tests, among them a restart of Home Assistant (apart from the odd message lost over the radio, as always). How long the gateway keeps data isn't known: remove the gateway in Home Assistant before you stop Home Assistant for longer, so it sends to the cloud directly.
- Home Assistant shows only the newest message of each sensor from such a backlog, at the time it arrives: it can't add values to its history afterwards. The cloud gets all messages with their own times, so the app shows them all.
- Once, after a 33-minute outage, the gateway sent damaged data for 15 minutes instead, and those values were lost for Home Assistant and the cloud. Home Assistant then shows the repair notice *Gateway … sends damaged data* ([Repair notices](#repair-notices)).
- Pulling the gateway's network cable is different: the messages from the time without network are lost, for Home Assistant and the cloud (tested twice, 11 and 14 minutes). When the cable is back, the gateway's clock starts again from zero, as after a restart.

A disabled MOBILE-ALERTS entry doesn't take the gateway's data either: enable it again, or remove the gateway first.

### Removing a gateway

On the MOBILE-ALERTS integration page, ⋮ next to the gateway → **Delete**. Home Assistant gives the gateway its original proxy setting back within seconds. If the setting was changed elsewhere meanwhile, it stays as it is.

Home Assistant keeps a list of the gateways it pointed at itself until each has its setting back (`.storage/mobile_alerts.gateways`, with the address each gateway's data last came from). So a gateway also gets its setting back when:

- it was deleted while the MOBILE-ALERTS entry was disabled or not running: when the entry starts again, or when it is deleted;
- Home Assistant stopped before it was done: at the next start;
- it couldn't be reached: Home Assistant tries again every 10 minutes, and right away when the gateway's data comes from a new address. It tries the stored address, then the one the data came from, then a search. Until then it passes the gateway's data on to the cloud while it runs, and **Settings → Repairs** shows *Gateway … still sends its data to Home Assistant* ([Repair notices](#repair-notices));
- it didn't restart with its setting (the restart command can get lost on the network): for 10 minutes after giving the setting back, Home Assistant still passes the gateway's data on, and if data still arrives, it restarts the gateway again. After 3 restarts without success, the same notice appears.

Adding the gateway again stops a pending restore.

Deleting the **MOBILE-ALERTS** entry gives all its gateways their setting back the same way. One limit: if a gateway can't be reached then, and Home Assistant restarts without any MOBILE-ALERTS entry or YAML sensor, nothing tries again. Add MOBILE-ALERTS again: the gateway gets its setting back from the list. `scripts/discover_gateways.py` shows a gateway's current setting without changing it.

### Capturing uploads for a bug report

With debug logging on ([Debug logging](#debug-logging)), each upload of a gateway is written to the log as one line (logger `custom_components.mobile_alerts.capture`). `scripts/anonymise_capture.py <log> -o capture.jsonl` turns them into lines with invented IDs that you can attach to an issue. Never post the log itself: it holds your real IDs.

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

A **Statistics graph** card shows it without a helper, also for the time before: your **Rain Quantity Total** entity, stat type *Change*, chart type *Bar*, period *Day* or *Month*.

## History from the MOBILE-ALERTS cloud

The MOBILE-ALERTS cloud keeps your sensors' history for 90 days, for some sensors longer (the air pressure sensors and rain gauges since 2014). A separate script, `scripts/backfill_statistics.py`, compares it with Home Assistant's hourly statistics (rain too), shows which hours Home Assistant is missing, e.g. from before you set it up or while it wasn't running, and fills them in after asking. Make a backup first. See [Statistics from the MOBILE-ALERTS cloud](backfill.md).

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

`type` is the key of the value in the [MOBILE-ALERTS API](https://mobile-alerts.eu/info/public_server_api_documentation.pdf): `t1`–`t4` (temperature), `h`, `h1`–`h4` (humidity), `r` (rain total), `rf` (rain flips), `ws` (wind speed), `wg` (gust), `wd` (wind direction, also creates the degrees entity), `w` (window contact), `ap` (air pressure), `ppm` (CO2), `kp1t`–`kp4c` (key presses), `water` (water detector of the MA10350), `ac_power` (AC power of the MA10870). Every device also gets Battery and Last Seen.

A sensor that is in `configuration.yaml` and in the MOBILE-ALERTS entry is read only for the entry; the log warns that it is configured in both.

### Moving a sensor from YAML to the UI

The entity IDs stay the same, so automations and history keep working.

1. Remove the sensor from `configuration.yaml` and restart Home Assistant. Its entities stay, shown as unavailable.
2. Add the sensor with its device ID ([Adding devices](#adding-devices)). Its entities get values again, with their entity IDs.

While the sensor is still in `configuration.yaml`, adding it says *This device is configured in configuration.yaml*.

## Updating

Update in HACS and restart Home Assistant. Your devices, entities, entity IDs, names, areas and history stay as they are.

Make a backup before updating (**Settings → System → Backups**). Restoring it is the only way back after an update that converts your entries, such as 3.0; if that happens, the release notes say so.

### Upgrading to 3.0

Version 3.0 keeps all sensors in one entry, **MOBILE-ALERTS**. Before, each sensor had an entry of its own. At the first start of 3.0, Home Assistant converts the entries, before any of them loads.

**Before updating:** make a backup (**Settings → System → Backups**). Going back to 2.x is only possible by restoring it. 3.0 needs Home Assistant 2025.3 or newer.

**What changes:**

- The integration page shows one entry, **MOBILE-ALERTS**, with your sensors as devices under it. The other entries are gone. The log has `Converting … MOBILE-ALERTS device entries into devices of the hub`.
- Each device is listed under the entry with the name it was added with. Its device page keeps the name it shows now.
- More sensors: **Add device** on the entry (before: **Add entry**). New: [Choose from your phone ID](#choose-from-your-phone-id), and [Change device](#changing-and-deleting-devices).
- A sensor in `configuration.yaml` can no longer be added in the UI at the same time; see [Moving a sensor from YAML to the UI](#moving-a-sensor-from-yaml-to-the-ui).

**What's kept:** each sensor's device page, its entities, entity IDs, names, icons, areas, labels, hidden and disabled settings, history and long-term statistics. Automations, scripts and dashboards keep working.

**Disabled entries:** the device of a disabled entry stays disabled, now as a disabled device under **MOBILE-ALERTS**. Enable it in its device settings (✏️ → **Enabled**). If all entries were disabled, the MOBILE-ALERTS entry is disabled.

**If converting fails:** the entry that couldn't be converted stays as it was, and its device is unavailable. **Settings → Repairs** shows *MOBILE-ALERTS couldn't convert a device* ([Repair notices](#repair-notices)). Home Assistant tries again at every start.

**Going back to 2.x:** restore the backup made before the update. 2.x can't read the converted entry, so its devices stay unavailable; 2.3.3 also shows the notice *Mobile Alerts was downgraded*. Don't delete the entry instead.

## Troubleshooting

### Repair notices

The integration reports problems it can't solve itself under **Settings → Repairs**.

**MOBILE-ALERTS couldn't convert a device.** The update to 3.0 couldn't move a sensor's entry into the **MOBILE-ALERTS** entry; the notice names the entry and the error. The entry stays as it was and its device is unavailable. Home Assistant tries again at every start; if the notice is still there after a restart, [open an issue](https://github.com/cestlagalere/mobilealerts/issues) with the MOBILE-ALERTS lines of the log. Don't delete the entry: that also deletes the settings of its device and entities. The notice disappears once the entry is converted.

**MOBILE-ALERTS entry from another integration.** An entry of the MOBILE-ALERTS integration has no device ID. It was created by a different integration with the same name, usually [ha_mobilealerts](https://github.com/PlusPlus-ua/ha_mobilealerts), which reads the gateway on your network. This integration can't use the entry; it shows **Migration error**, the log has an error `has no device id: not created by this integration` at every start, and the entry stays untouched. If you don't need it any more, delete it (**Settings → Devices & services → MOBILE-ALERTS**, entry ⋮ → **Delete**). The notice disappears with it. Until it's deleted, MOBILE-ALERTS can't be added: Home Assistant allows only one MOBILE-ALERTS entry.

**Gateway … still sends its data to Home Assistant.** You deleted a gateway (or the MOBILE-ALERTS entry), and Home Assistant couldn't give it its original proxy setting back: the gateway didn't answer, or it didn't restart with the setting. Until then, Home Assistant passes its data on to the cloud, but only while Home Assistant runs. Check that the gateway is powered and connected, and that Home Assistant reaches it on UDP port 8003. If it doesn't restart, unplug its power for a moment. Home Assistant tries again every 10 minutes and right away when the gateway's data comes from a new address; the notice disappears once the gateway has its setting back. See [Removing a gateway](#removing-a-gateway).

**Gateway … sends damaged data.** Most of the gateway's recent messages fail their checksum or have an impossible time (in the future). Home Assistant ignores them, and the MOBILE-ALERTS cloud can't use them either: their values are lost. This was seen once, after a gateway couldn't reach Home Assistant for half an hour; it ended by itself after about 15 minutes. If it lasts longer, unplugging the gateway's power for 10 seconds may help. The notice disappears once 10 valid messages in a row arrive. See [When Home Assistant isn't running](#when-home-assistant-isnt-running).

**Gateway … can't send its data to Home Assistant.** Home Assistant can't use the gateway's proxy port, usually because another program uses it. Until that's fixed, the gateway's data reaches neither Home Assistant nor the cloud. Stop the other program and reload MOBILE-ALERTS (⋮ → **Reload**), or delete the gateway and add it again with another port.

**MOBILE-ALERTS was downgraded.** A newer version of MOBILE-ALERTS converted your entries, and the installed older version can't read them: they show **Migration error** and their devices are unavailable. Either update MOBILE-ALERTS again in HACS and restart, or restore the backup made before the update. Don't delete the entries: that also deletes the settings of their devices and entities.

### Debug logging

**Settings → Devices & services → MOBILE-ALERTS → ⋮ → Enable debug logging**, wait for a few updates, then **Disable debug logging** to download the log. Or permanently in `configuration.yaml`:

```yaml
logger:
  default: warning
  logs:
    custom_components.mobile_alerts: debug
```

### Diagnostics

**Settings → Devices & services → MOBILE-ALERTS → ⋮ → Download diagnostics** downloads a file with the entry's options, its devices and their models, its gateways with their settings and status, the latest values and the gateway list. Gateway IDs, IP addresses, device IDs (only the type stays, for example `09-1`) and names are left out, so you can attach it to an issue.

### Raw data from the cloud

The action `mobile_alerts.dump_raw_response` reads the devices of the MOBILE-ALERTS entry and returns what the cloud sent: **Developer tools → Actions**, choose **MOBILE-ALERTS: Dump Raw API Response**, **Perform action**. If they were read in the last 20 seconds, it returns those readings without asking the cloud again (the cloud allows 3 requests per sensor and minute). Sensors configured in YAML are not included.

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

1. Delete the **MOBILE-ALERTS** entry: **Settings → Devices & services → MOBILE-ALERTS**, ⋮ next to the entry → **Delete**. All its devices and entities are removed; their recorded history stays until Home Assistant purges it. Its gateways get their original setting back ([Removing a gateway](#removing-a-gateway)); wait for that before removing the integration in HACS.
2. Remove `mobile_alerts` sensors from `configuration.yaml`, if any.
3. Remove **MOBILE-ALERTS** in HACS and restart Home Assistant.
