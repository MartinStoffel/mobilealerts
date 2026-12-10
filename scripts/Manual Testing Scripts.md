# Manual testing guide — MOBILE-ALERTS integration

How to test MOBILE-ALERTS 3.1 by hand, before a release or after a change. The automated tests come first ([section 2](#2-automated-tests)). This guide covers what they can't: the Home Assistant UI, the real MOBILE-ALERTS cloud, a phone ID and a real gateway.

Each test says what it needs:

- **[mock]**: the mock cloud and the mock gateways of this repository. No hardware, no internet.
- **[cloud]**: the real MOBILE-ALERTS cloud and your own sensors.
- **[gateway]**: a real MOBILE-ALERTS gateway (MA10000).

Contents:

1. [Test environment](#1-test-environment)
2. [Automated tests](#2-automated-tests)
3. [Release check](#3-release-check)
4. [Tests by feature](#4-tests-by-feature) (mock)
5. [With real hardware](#5-with-real-hardware)
6. [Troubleshooting](#6-troubleshooting)

---

## 1. Test environment

### Start, stop, reset

```bash
bash scripts/start-ha.sh       # asks: 1 = mock cloud (default), 2 = real cloud; then the poll interval
bash scripts/stop-services.sh  # waits until Home Assistant has saved everything and exited
bash scripts/reset-ha.sh       # deletes .storage, database and logs; asks which configuration.yaml to use
```

- **UI:** http://localhost:8123. In the devcontainer, VS Code must forward port 8123. For another port: `HA_PORT=8125 bash scripts/start-ha.sh`.
- **`reset-ha.sh` options:**
  1. keep `config/configuration.yaml`;
  2. the mock configuration (`tests/default_configuration mockup.yaml`);
  3. the live configuration (`tests/default_configuration live.yaml`).

  The mock configuration turns on debug logging for the integration and has YAML sensors for `090005AC99E1` and `090005AC99E2` ([4.6](#46-yaml-sensors-deprecated)).
- **Restart after every code change or checkout.** Home Assistant loads the integration only when it starts. Use `stop-services.sh` and `start-ha.sh`, or Settings → System → ⋮ → Restart Home Assistant. Reloading the entry isn't enough. `config/custom_components` is a link to the working tree.
- **Log:** `config/home-assistant.log`, a new one at each start.
- **Browser:** after an update, reload with Ctrl+F5. The browser keeps old names and texts.

### Fast polling

The integration reads the cloud every 10 minutes. `start-ha.sh` asks for a shorter interval for testing (Enter = 600 s). Most tests here use **30**. The minimum is 20 s, and the log then warns `Polling every 30 seconds because MOBILE_ALERTS_SCAN_INTERVAL_SECONDS is set (testing aid only)`. Use it with the mock cloud only.

### The mock cloud

`start-ha.sh` option 1 starts `tests/mock_api_server.py` on port 8888 (`MOCK_API_PORT` to change it) and points the integration at it. Every poll returns fresh timestamps and slightly changed `t1` and `h` values; `t2` never changes, because for some models it is a flag.

**Devices** (invented IDs):

| Device ID | Model | Model question when added | Name in the phone list |
| --- | --- | --- | --- |
| `090005AC99E1` | MA10100 thermometer | MA10100 / MA10120. In YAML in the mock configuration | Gewächshaus |
| `090005AC99E2` | MA10300 thermo-hygro | none. In YAML in the mock configuration; the mock gateway sends it | Küche |
| `090005AC99E3` | MA10230 room climate | none | Wohnzimmer / Sofa |
| `090005AC99E4` | MA10238 air pressure | none | Büro & Werkstatt |
| `030005AC99E8` | MA10200 thermo-hygro | MA10200 / MA10241 / TFA_30.3303.02 | Schlafzimmer |
| `0B0005AC99E6` | MA10660 wind | none | Dach Wind |
| `180005AC99E7` | MA10870 AC power | MA10101 / MA10450 / MA10870 | Kühltruhe Strom |
| `107EEEB46F00` | MA10300 with cable sensor | MA10300 / MA10350 / MA10700 | Teich (Kabel) |
| `107EEEB46F02` | MA10350 water detector | MA10300 / MA10350 / MA10700 | Keller Wasser |
| `150005AC99E5` | MA10650 rain gauge | none | Garten Regen |
| `1200099803A1` | MA10800 window contact | none | Haustür |
| `1200099803A2` | MA10880 switch | none | Schalter Flur |
| `0F0005AC99F1` | none: values no model has | can't be added | Neuer Sensor |
| `0A0005AC99D0` | none: the cloud has no data | only in the phone list | Alte Station |

**Phone ID** `123456789012`: the mock also plays the website that **Choose from my phone ID** reads (`MOBILE_ALERTS_WEB_URL`). Any other phone ID is unknown. Like the real website, it answers HTTP 403 to requests without a browser User-Agent.

It also serves each sensor's page with its history (`/Home/MeasurementDetails`), which `scripts/backfill_statistics.py` reads ([4.11](#411-statistics-from-the-cloud)): invented messages every 7 minutes on a daily wave, from the earliest date each page offers (90 days back, 18 months for the Pro types 01, 08, 09, 0B, 0E). The voltage monitor `180005AC99E7` (type 18) offers dates since 2014, as the real type 18 pages do, with messages from 120 days back. page times in UTC+01:00, wind speeds in km/h (the API sends m/s, as text), wind directions as words (*Ostsüdost*) and rain as a total in mm without the flips, as on the real website. The rain gauge `150005AC99E5` gets one flip (0.258 mm) every 3 hours, on the hour in UTC (0:00, 3:00, …), in the API's readings and the history alike. The newest message is the one the mock's API last answered.

**Faults and states** (`/control`), while Home Assistant runs:

```bash
curl -X POST localhost:8888/control -d '{"mode": "http500"}'   # also http400, http429, success_false, timeout (answers after 35 s)
curl -X POST localhost:8888/control -d '{"mode": "ok"}'
curl -X POST localhost:8888/control -d '{"drop": "090005AC99E3"}'          # missing from the answers; "restore" undoes it
curl -X POST localhost:8888/control -d '{"low_battery": "090005AC99E3"}'   # "battery_ok" undoes it
curl -X POST localhost:8888/control -d '{"stale": "0B0005AC99E6"}'         # last reading 3 days old; "fresh" undoes it
curl -X POST localhost:8888/control -d '{"web": "blocked"}'     # website (403): also busy (429), down (503), changed (no list or table), ok
curl -X POST localhost:8888/control -d '{"web_busy_after": 6}'  # website: 6 more requests answered, then busy (429)
curl -X POST localhost:8888/control -d '{"gateway": "http500"}' # forwarded gateway uploads: also timeout, ok
curl localhost:8888/control                                     # current state
curl -X POST localhost:8888/control -d '{"reset": true}'        # everything back to normal
```

Several keys can go in one call, e.g. `{"mode": "ok", "restore": "090005AC99E3"}`.

**Request log** (`/requests`), the last 50 requests of each kind:

```bash
curl -s -X POST localhost:8888/control -d '{"clear_requests": true}'; echo   # empty it
# one line per request: time (UTC), mode, device IDs; then the website requests
curl -s localhost:8888/requests | python3 -c 'import json, sys; d = json.load(sys.stdin); [print("api", r["time"][11:19], r["mode"], ",".join(r["deviceids"])) for r in d["requests"]]; [print("web", r["time"][11:19], r["method"], r["path"], "browser" if r["browser"] else "NOT A BROWSER", r["web"]) for r in d["web_requests"]]'
# forwarded gateway uploads
curl -s localhost:8888/requests | python3 -m json.tool | grep -A8 gateway_uploads
```

With the mock configuration, every poll also has a line `090005AC99E1,090005AC99E2`: the YAML sensors have their own request. Polling goes on while you look, so compare the times.

### The mock gateways

```bash
python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30
```

Two gateways answer on UDP port 18003. With the mock cloud, `start-ha.sh` points Home Assistant there (`MOBILE_ALERTS_GATEWAY_UDP_PORT=18003`) and forwards their uploads to the mock cloud (`MOBILE_ALERTS_GATEWAY_FORWARD_URL`). `--host 0.0.0.0` lets the dialog's search reach them.

| Gateway ID | Shown in Home Assistant | Name | Proxy at start | Own address |
| --- | --- | --- | --- | --- |
| `0A1B2C3D4E01` | Gateway 803D4E01 | MOBILEALERTS-Gateway | off, 192.168.1.1:8080 | 192.168.1.50/24 |
| `0A1B2C3D4E02` | Garage (803D4E02) | Garage | on, 192.168.1.10:8080 (a stand-in), saved original off, 192.168.1.1:8080 | 192.168.1.51/24 |

- A gateway uploads only after Home Assistant has set its proxy. After its restart it sends the boot-up message (15 bytes), then every 30 s a message of `090005AC99E2`: temperature about 20 °C, cable temperature 5 °C lower, humidity 50 %.
- An upload that isn't confirmed is sent again every 2 seconds, with new messages added, as a real gateway does.
- The terminal shows each request (`Command 1` search, `2` read settings, `4` write settings, `5` restart) and each upload with its answer.
- Options:
  - `--upload-every S`: seconds between messages (default 30).
  - `--neighbours`: also messages of three sensors not in the entry: `09CAFE00AA01` (type 09), `02CAFE00AA02` (type 02) and `17CAFE00AA03` (type 17, values not readable).
  - `--deaf-file PATH`: no answers on UDP while the file exists, as a gateway that can't be reached. Uploads go on.
  - `--damaged-file PATH`: damaged messages while the file exists.
  - `--no-restart-file PATH`: restart commands are ignored while the file exists, as if the packet got lost. The gateway keeps the new setting but runs with the old one until it restarts.

### Test variables

| Variable | Set by `start-ha.sh` with the mock | Effect |
| --- | --- | --- |
| `MOBILE_ALERTS_API_URL` | the mock cloud | the cloud API |
| `MOBILE_ALERTS_WEB_URL` | the mock | the website of the phone list |
| `MOBILE_ALERTS_GATEWAY_UDP_PORT` | 18003 | the gateways' UDP port (real: 8003) |
| `MOBILE_ALERTS_GATEWAY_FORWARD_URL` | the mock cloud | where gateway uploads are passed on; Home Assistant warns while it's set |
| `MOBILE_ALERTS_SCAN_INTERVAL_SECONDS` | the interval you entered | the poll interval |
| `MOCK_API_PORT`, `HA_PORT` | 8888, 8123 | ports |

With the real cloud (option 2), `start-ha.sh` unsets the first three. It keeps `MOBILE_ALERTS_GATEWAY_FORWARD_URL` only if you set it yourself for that run, and then warns. A restart from the UI keeps the variables of the last start. To see what a running Home Assistant uses:

```bash
tr '\0' '\n' < /proc/$(cat /tmp/ha_server.pid)/environ | grep MOBILE_ALERTS
```

### Helper scripts

- `scripts/registry_snapshot.py`: writes what Home Assistant stores about MOBILE-ALERTS (entries, devices, entities) and compares two such files ([4.8](#48-updating-from-earlier-versions)).
- `scripts/fake_config_entry.py foreign|newer`: adds an entry this version can't use: one from another integration, or one from a newer version. Run it while Home Assistant is stopped.
- `scripts/discover_gateways.py [--target IP] [--port PORT]`: lists the gateways and their settings. It only reads, never writes; plain `python3`, no Home Assistant needed.
- `scripts/anonymise_capture.py LOG -o FILE`: turns the captured uploads in a log into test data with invented IDs ([4.7.9](#479-capture-for-a-bug-report)).
- `scripts/backfill_statistics.py`: compares Home Assistant's hourly statistics with the cloud's history and imports the missing hours after asking ([4.11](#411-statistics-from-the-cloud), [5.3](#53-statistics-from-the-real-cloud), `docs/backfill.md`).

---

## 2. Automated tests

```bash
.venv/bin/python -m pytest tests   # or the VS Code task "Pytest"
.venv/bin/ruff check .
```

On every push, GitHub Actions (`.github/workflows/validate.yaml`) runs:
- hassfest and the HACS check;
- Ruff;
- pytest on HA 2025.3 (the minimum), 2026.7.4 and the latest HA.

All jobs must be green before a release.

---

## 3. Release check

About two hours with the mock, in this order, each from a reset (option 2) with poll interval 30 unless the test says otherwise:

1. [4.1](#41-setting-up-the-integration) to [4.5](#45-values-and-availability): setup, adding, changing, values.
2. [4.7](#47-local-gateway-mode): local gateway mode, at least 4.7.1 to 4.7.6 and 4.7.8 items 1 and 2.
3. [4.8](#48-updating-from-earlier-versions): the upgrade from 2.3.3.
4. [4.9](#49-names-and-languages) and [4.10](#410-documentation).

Then the parts of [section 5](#5-with-real-hardware) that the release changed.

---

## 4. Tests by feature

Unless a test says otherwise: `bash scripts/reset-ha.sh` (option 2), `bash scripts/start-ha.sh` (1, poll interval 30). *The entry* is the MOBILE-ALERTS entry under Settings → Devices & services → MOBILE-ALERTS.

The request log always also has the YAML sensors' own requests (`090005AC99E1,090005AC99E2`, after [4.7.1](#471-setup-for-the-gateway-tests) only `090005AC99E1`; see [4.6](#46-yaml-sensors-deprecated)). Where a test counts requests, it means the other lines.

### 4.1 Setting up the integration

[mock]

1. **Add integration** → search "mobile" → **MOBILE-ALERTS**. → Four choices: *Enter a device ID*, *Choose from my phone ID*, *Add a gateway (it sends its data to Home Assistant directly)*, *Nothing yet: add devices and gateways later*.
2. Clear the request log. **Enter a device ID** → `090005AC99E3`, name `Living Room`. → The entry **MOBILE-ALERTS** with the device *Living Room*, showing values at once. The request log has one line, `090005AC99E3` (the dialog's): setting up the entry makes no request of its own.
3. **Only one entry.** The entry's page has no **Add entry**. **Add integration** → MOBILE-ALERTS → *Already configured. Only a single configuration is possible.*, and no dialog opens.
4. **Two dialogs.** Reset. Open **Add integration** → MOBILE-ALERTS in two browser tabs. → The second says *MOBILE-ALERTS is already being set up in another window. Finish or close that one first.*
5. **Nothing yet.** Reset, clear the request log → **Nothing yet**. → An empty entry; no request.
6. **Add a gateway** from the first dialog: [4.7.2](#472-adding-a-gateway), item 9.
7. **Cloud fails at setup.** With Living Room: `{"mode": "http500"}`, entry ⋮ → **Reload**. → *Retrying setup*. `{"mode": "ok"}` → it recovers by itself within a few minutes. (With a gateway the entry starts anyway: [4.7.5](#475-poll-the-cloud), item 7.)

### 4.2 Adding devices by device ID

[mock] Setup: the entry with Living Room (4.1).

1. **Add device** on the entry. → *Enter a device ID* and *Choose from my phone ID*. A third choice only with a gateway ([4.7.4](#474-choose-from-what-my-gateways-hear)).
2. Clear the request log. **Enter a device ID** → `090005AC99E4`, name `Office`. → Office shows values at once. The request log has one line, `090005AC99E4`. Living Room isn't interrupted: in the **Logbook** of *Living Room Battery* no *became unavailable*.
3. **Model question.** Add `107EEEB46F02` → *MA10300 / MA10350 / MA10700* → **MA10350**. → It has **Moisture**, no Temperature T2. Add `180005AC99E7` → **MA10870** → it has **Power**.
4. **Refused:**
   - `090005AC99E3` again → *This device is already configured*.
   - `090005AC99E1` → *This device is configured in configuration.yaml. Remove it there and restart Home Assistant, then add it here.*
   - `090005AC99` → *Device ID must be 12 characters long*.
   - `0900DEADBEEF` → *Device not found*.
   - `0F0005AC99F1` → *Device not yet supported …*; the log has `Could not detect MOBILE-ALERTS device model`.
5. **Cloud error.** `{"mode": "success_false"}`, add `0B0005AC99E6` → *API error during validation*. `{"mode": "ok"}`.

The sensor type in the device ID also narrows the models (an `09…` sensor with t1, t2 and h is an MA10300 only). The mock's invented IDs mostly don't follow the real types, so check that with real sensors ([5.1](#51-real-cloud-and-phone-id)).

### 4.3 Adding devices from the phone ID

[mock] Setup: the entry with Living Room. Then `{"stale": "0B0005AC99E6"}` and clear the request log.

1. **Add device** → **Choose from my phone ID**. The form says that the list comes from the MOBILE-ALERTS website, that the app's action log shows the request, and that the phone ID isn't stored. Enter `123456789012`.
2. **The list:**
   - 9 devices: the mock's devices without the YAML ones and Living Room. Each shows app name · device ID · model(s) · last report, e.g. *Keller Wasser · 107EEEB46F02 · MA10300 / MA10350 / MA10700 · …*.
   - All are checked except *Dach Wind* (last report 3 days ago).
   - Above the list: no data for *Alte Station (0A0005AC99D0)*; model not supported for *Neuer Sensor (0F0005AC99F1)*.
3. Uncheck all, check *Büro & Werkstatt*, *Kühltruhe Strom* and *Keller Wasser* → Submit. → The model question for *Kühltruhe Strom* (**MA10870**), then *Keller Wasser* (**MA10350**). → *3 devices added: …*, named as in the app, with values at once.
4. **Requests:** `web` GET and POST, both `browser`, then one `api` line with the listed devices (the list), and no other.
5. **Add device** → phone ID again → the devices just added are gone from the list.
6. **Errors:**
   - `12345678901a`, 11 digits, 13 digits → *The phone ID consists of 12 digits.*
   - `999999999999` → *No devices found for this phone ID …*
   - `{"web": "blocked"}`, then phone ID `123456789012` → *Couldn't read the device list from the MOBILE-ALERTS website …*, pointing to *Enter a device ID*. The log says why (`HTTP 403`). The same for `{"web": "down"}` (`HTTP 503`) and `{"web": "changed"}` (unexpected page). Then `{"web": "ok"}`.
7. **Two dialogs.** Open the list in two tabs. In tab 1 add *Haustür*. In tab 2 check *Haustür* and *Garten Regen* → Submit. → *This device is already configured*, and Haustür is gone from the list. Check only Garten Regen → it is added.
8. **The phone ID isn't kept.** `grep -c 123456789012 config/home-assistant.log` → `0`; `grep -rl 123456789012 config/.storage` → nothing.

### 4.4 Changing and deleting devices

[mock] Setup: start with the **default poll interval** (Enter): the cloud is then read every 10 minutes, so the request log shows only what you cause. Add Living Room (`090005AC99E3`) and Office (`090005AC99E4`), then clear the request log.

1. **Rename.** ⋮ next to Office → **Change device** → name `Workshop` → Submit. → The device and its entity names change at once (*Workshop Air Pressure*); the entity IDs stay `sensor.office_…`. No request.
2. **Another model.** Add `107EEEB46F00` → **MA10300**. ⋮ next to it → **Change device** → **MA10350** → Submit.
   - It has **Moisture** instead of Temperature T2, and the Temperature T2 entity is deleted (Settings → Entities, search `107EEEB46F00`). The log has `Deleting sensor.…_temperature_t2: device 107EEEB46F00 has no such value with model MA10350`.
   - Only a model change reloads the entry: the Logbook of *Living Room Battery* shows *became unavailable*, then its value again.
3. **Delete.** ⋮ next to Workshop → **Delete**. → The device and its entities are gone, without a request; the next poll leaves it out.
4. **Dump action.** Developer tools → Actions → **MOBILE-ALERTS: Dump Raw API Response** → Perform action. → The entry's devices with `deviceid`, `lastseen`, `lowbattery`, `measurement`, and one new request. Perform again at once → the same `idx`, no new request. After 20 s → a new request and a higher `idx`.

### 4.5 Values and availability

[mock] Setup: Living Room and Office, poll interval 30.

1. **Values change** every 30 s: *Temperature T1*, *Humidity*, *Last Seen*.
2. **A device missing:** `{"drop": "090005AC99E3"}` → within 30 s all of Living Room's entities are unavailable; Office keeps updating. `{"restore": "090005AC99E3"}` → back with the next poll.
3. **Battery:** `{"low_battery": "090005AC99E3"}` → *Battery* shows **Low**; `{"battery_ok": "090005AC99E3"}` → **OK**.
4. **Cloud errors:** `{"mode": "http500"}`, then `http400`, `success_false`, `http429`, `timeout`. → Each time all entities go unavailable (timeout: within a minute), with one error in the log, e.g. `Error fetching MobileAlertsCoordinator data: …`; for 429 `… rate limit reached (HTTP 429); it blocks requests for 7 minutes`. `{"mode": "ok"}` → back; the log says `Fetching MobileAlertsCoordinator data recovered`.
5. **Device kinds.** Add `0B0005AC99E6` (wind: *Wind Direction* and *Wind Direction (Degrees)*), `150005AC99E5` (rain: running totals), `1200099803A1` (window contact) and `1200099803A2` (switch). → Plausible values; no errors in the log.
6. **Attribution.** An entity → ⋮ → **Attributes** → *Data from MOBILE-ALERTS*.

### 4.6 YAML sensors (deprecated)

[mock] The mock configuration has YAML sensors for `090005AC99E1` (types t1, t2) and `090005AC99E2` (t1, t2, h).

1. They show values and have their own request per poll (`090005AC99E1,090005AC99E2`). `sensor.temperature_t2` (*Fake MA10100 T2*: an MA10100 has no t2) is unavailable, and `grep -c "Invalid value" config/home-assistant.log` → `0`.
2. **Moving one to the UI.** Delete the three `090005AC99E2` entries under `sensor:` in `config/configuration.yaml` and restart. → Its entities stay, unavailable. Add `090005AC99E2` to the entry. → They show values again, with the same entity IDs.
3. **In both.** Add `090005AC99E2` back to `configuration.yaml` (it is now also in the entry) and restart. → The log warns once (`grep "configured in both YAML" config/home-assistant.log`); no duplicate entities; the device is read only with the entry's request.

### 4.7 Local gateway mode

#### 4.7.1 Setup for the gateway tests

[mock]

1. `bash scripts/reset-ha.sh` (option 2). In `config/configuration.yaml`, delete the three `090005AC99E2` entries under `sensor:`. The mock gateway sends this sensor, and a sensor in YAML can't be added to the entry.
2. `bash scripts/start-ha.sh` (1, poll interval 30).
3. Terminal 2: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30`.
4. **Add integration** → **Enter a device ID** → `090005AC99E2` (no model question). Then **Add device** → `090005AC99E3` (the gateway doesn't send it).

#### 4.7.2 Adding a gateway

1. The entry → **Add gateway** → **Search the network**. → `MOBILEALERTS-Gateway · 803D4E01 · <address>` and `Garage · 803D4E02 · <address>`. Choose `803D4E01`.
2. **Gateway settings:** *its proxy setting now: off, 192.168.1.1:8080*, *given back when you remove the gateway: off, 192.168.1.1:8080*; Home Assistant's address (this machine); port **8099**; *Pass the data on to the MOBILE-ALERTS cloud* on.
3. Submit. If this machine's address isn't in 192.168.1.0/24, the step first warns once: *Home Assistant's address isn't in the gateway's network (192.168.1.0/24) …*. Submit again.
   - *Setting up the gateway …* for 10–20 s, then **Gateway 803D4E01** is added.
   - Terminal 2: `Command 4` (the setting) and `Command 5` (restart), then the boot-up upload `upload 00, 15 bytes … HTTP 200`.
   - `python3 scripts/discover_gateways.py --target 127.0.0.1 --port 18003` → `0A1B2C3D4E01` has `Proxy: on, <address>:8099` and the saved original `off, 192.168.1.1:8080`.
4. **Already added.** **Add gateway** → search → only *Garage* is listed. **Enter its IP address** → `127.0.0.1` → *This gateway is already added.* (The first gateway answers first.) `gateway.local` → *Enter the gateway's IP address, e.g. 192.168.1.50 (not a host name).*
5. **Port in use.** **Add gateway** → Garage → port **8888** (the mock cloud's) → *This port is in use on Home Assistant's host …*. Terminal 2 shows no `Command 4`.
6. **The gateway sends nothing.** **Add gateway** → Garage → Home Assistant's address `10.255.255.1` (nobody there) → Submit, twice because of the warning. → After a little over a minute: *The gateway took the setting but sent nothing to Home Assistant …*. Terminal 2 shows `Command 4` and `5` twice: the setting, and a minute later the original back. The discover script shows Garage with `Proxy: on, 192.168.1.10:8080` again.
7. **Forwarding off.** **Add gateway** → Garage → *Pass the data on …* off → Submit → *Stop passing the data on to the cloud?* → Submit. → **Garage (803D4E02)** is added. Its uploads are confirmed (`HTTP 200` in terminal 2) but don't show in `gateway_uploads` of the request log.
8. **The entry stops while the dialog is open.** **Add gateway** → Garage (delete it first) → stop at the settings form. In a second tab: entry ⋮ → **Disable**. Back in the first tab: Submit. → The form again with *MOBILE-ALERTS isn't running …*; Home Assistant keeps responding. Enable the entry again.
9. **From the first dialog.** Reset as in 4.7.1, without adding devices. **Add integration** → **Add a gateway** → the same steps as items 1–3. → The entry **MOBILE-ALERTS** is created with the gateway and no devices.

#### 4.7.3 Data from the gateway

Setup: 4.7.1 and Gateway 803D4E01 added (forwarding on).

1. Within 30 s, `090005AC99E2` shows **Humidity 50 %**, Temperature T2 5 °C below T1, and *Last seen* a few seconds ago, without waiting for a poll. Its entity IDs are unchanged. `090005AC99E3` keeps its values from the cloud.
2. **The cloud fails.** `{"gateway": "http500"}`.
   - Terminal 2: `HTTP 500 (not confirmed)`, then the same upload every 2 s, 64 bytes longer with each new message.
   - The entities still update every 30 s.
   - Device *Gateway 803D4E01*: *Data server* **Not reached or error**. *Last upload* moves only with new messages (every 30 s), not with every resend.
   - The log has one warning *The data server … answered gateway 0A1B2C3D4E01 with HTTP 500 …*.
3. `{"gateway": "ok"}`. → One upload with everything kept and `HTTP 200`, then normal uploads. *Data server* **Takes the data**; the log says *… works again*.

#### 4.7.4 Choose from what my gateways hear

Setup: 4.7.1, Gateway 803D4E01 added. Restart the mock gateways with `--neighbours`, restart Home Assistant, wait for an upload.

1. **Add device** → three choices, the last *Choose from what my gateways hear*.
2. Choose it. → `09CAFE00AA01 · MA10300 · 23.5 °C, 18 °C, 61 % · <time>` and `02CAFE00AA02 · MA10100 · 8.… °C · <time>`. Not listed: `090005AC99E2` (set up). Below the list: not offered `17CAFE00AA03`. Nothing is checked.
3. Submit without a check → *Choose at least one device.* Check `09CAFE00AA01` → the device *Wireless Thermo-Hygrometer with Cable Sensor* with 23.5 °C. No request to the cloud for it; it stays available although the mock cloud doesn't know it.
4. **Add device** → this choice again → only `02CAFE00AA02` → add it (*Wireless Thermometer*).
5. Once more → the dialog ends: *Your gateways haven't heard a sensor that isn't set up yet …*.
6. Delete the gateway, wait until the log says it has its setting back, **Add device** → only two choices.

#### 4.7.5 Poll the cloud

Setup: 4.7.1, before adding a gateway.

1. **Needs a gateway.** Entry → **Configure** → **Poll the MOBILE-ALERTS cloud** off → Submit → *Add a gateway first (Add gateway) …*. Close.
2. Add Gateway 803D4E01 (forwarding on). **Configure** → off → Submit.
   - The log: *Not reading the cloud at every update any more: the gateways update the readings*. No more requests for the entry.
   - `090005AC99E2` keeps updating from the gateway. `090005AC99E3` keeps its values and goes unavailable about 21 minutes after the last cloud read: 6 transmit periods of a type 09 sensor (optional).
3. **Restart with polling off** → one request at the start, then none.
4. **No gateway running.** Delete the gateway. → The log warns *Reading the cloud at every update again, although that's turned off: no gateway is running*; a request at once, then every 30 s. **Configure** still shows the switch off. Add the gateway again → the requests stop.
5. **Nothing forwarded.** Delete the gateway, add it again with forwarding off. Restart. → No request at the start. `090005AC99E2` is unavailable until the next upload (at most 30 s), then updates. `090005AC99E3` stays unavailable: no source has data for it.
6. **On again.** **Configure** → on → *Reading the cloud at every update again*, and a request at once.
7. **Start without the cloud.** Polling on, gateway forwarding, `{"mode": "http500"}`, restart. → The entry is loaded (not *Retrying setup*); the log has *Error fetching MobileAlertsCoordinator data*. `090005AC99E2` updates with the next upload; `090005AC99E3` stays unavailable until `{"mode": "ok"}` and the next poll.

#### 4.7.6 The gateway device and diagnostics

Setup: 4.7.1, Gateway 803D4E01 added; for item 1 the mock gateways with `--neighbours`.

1. Device **Gateway 803D4E01**: model *MA10000*, serial number *803D4E01*; **Visit** opens `http://<its address>/`. Diagnostic entities:
   - *Last upload*: within the last 30 s;
   - *Data server*: *Takes the data*;
   - *Sensors heard (last hour)*: 4;
   - *Sensors not set up (last hour)*: 3 (the neighbours).
2. **Diagnostics.** Entry ⋮ → **Download diagnostics**. In the file:
   - `"version": "3.1.0"` under `integration_manifest`;
   - under `gateways`: `"gateway": "gateway-1"`, `host` and `proxy_host` `**REDACTED**`, `data_server`, `damaged_messages`;
   - devices and readings named `09-1` etc.

   Search the file for `0A1B2C3D4E01`, `803D4E01`, `090005AC99E2` and `192.168`. → None of them is in it.

#### 4.7.7 Damaged data

Setup: 4.7.1, Gateway 803D4E01 added, mock gateways started with `--upload-every 10 --neighbours --damaged-file /tmp/damaged`.

1. `touch /tmp/damaged`. After two uploads:
   - **Settings → Repairs**: *Gateway 803D4E01 sends damaged data*;
   - the log has one warning, also after more uploads;
   - `090005AC99E2`'s values and *Last seen* don't change.
2. `rm /tmp/damaged`. After three uploads: the notice is gone, the log says *sends valid data again*, and the values update again.
3. `touch /tmp/damaged`, wait for the notice, delete the gateway. → The notice is gone. `rm /tmp/damaged`.

#### 4.7.8 Removing a gateway

Setup: 4.7.1, mock gateways started with `--deaf-file /tmp/gw-deaf --no-restart-file /tmp/gw-norestart`, Gateway 803D4E01 added. Add it again before each item.

1. **Normal.** ⋮ next to the gateway → **Delete**.
   - Terminal 2: `Command 2`, `4`, `5`, `2`, then `proxy off, data would go to the cloud` instead of uploads.
   - The log: *Gateway 0A1B2C3D4E01 has its original proxy setting back (off, 192.168.1.1:8080)*.
   - The discover script shows `Proxy: off, 192.168.1.1:8080` and no saved original.
   - For 10 minutes Home Assistant watches whether the gateway's data still arrives; then `config/.storage/mobile_alerts.gateways` no longer lists it.
2. **Not reachable.** `touch /tmp/gw-deaf`, then delete the gateway.
   - Within a minute the log says *Couldn't give gateway 0A1B2C3D4E01 its original proxy setting (off, 192.168.1.1:8080) back: …*.
   - **Settings → Repairs**: *Gateway 803D4E01 still sends its data to Home Assistant*.
   - Its uploads are still passed on (`gateway_uploads` in the request log).

   `rm /tmp/gw-deaf`. → Within 10 minutes the log says *… has its original proxy setting back*. 10 minutes after that it says *… is restored after all*, the notice is gone, and `config/.storage/mobile_alerts.gateways` no longer lists it.
3. **The restart got lost.** `touch /tmp/gw-norestart`, then delete the gateway.
   - The log says *… has its original proxy setting back*, but terminal 2 still shows uploads to Home Assistant with `HTTP 200`.
   - Within about a minute the log warns *Gateway 0A1B2C3D4E01 still sends its data to Home Assistant: it didn't restart with its setting. Restarting it again*, and terminal 2 shows `Not restarting`.

   `rm /tmp/gw-norestart` before the next warning. → The next restart works: terminal 2 shows `proxy off, data would go to the cloud`. 10 minutes later `config/.storage/mobile_alerts.gateways` no longer lists the gateway.

   Optional: keep the file. → After the third warning, **Settings → Repairs**: *Gateway 803D4E01 still sends its data to Home Assistant*. `rm /tmp/gw-norestart` → within 10 minutes a restart that works; 10 minutes later the notice is gone.
4. **Deleted while the entry is disabled.** Entry ⋮ → **Disable**, then delete the gateway if Home Assistant lets you (otherwise skip this item). → No `Command 4`. Enable the entry → the log says *has its original proxy setting back*.
5. **Home Assistant stopped first.** `touch /tmp/gw-deaf`, delete the gateway, stop Home Assistant right after the *Couldn't give …* line. `rm /tmp/gw-deaf`, start. → Shortly after the start the log says *has its original proxy setting back*.
6. **Port taken.** In terminal 3: `python3 -m http.server 8099`, then restart Home Assistant.
   - **Settings → Repairs**: *Gateway 803D4E01 can't send its data to Home Assistant*, with port 8099.
   - Terminal 2 shows the uploads failing.

   Stop the server (Ctrl+C), entry ⋮ → **Reload**. → The notice is gone; uploads get `HTTP 200` again.
7. **Added again while a restore waits.** `touch /tmp/gw-deaf`, delete the gateway, wait for the notice. `rm /tmp/gw-deaf` and add the gateway again at once. → The notice is gone; 10 minutes later the gateway still uploads, with no `Command 4`.
8. **Deleting the entry** gives all its gateways their setting back the same way.

#### 4.7.9 Capture for a bug report

Debug logging is on in the mock configuration. After two or three uploads:

```bash
python3 scripts/anonymise_capture.py config/home-assistant.log -o /tmp/capture.jsonl
grep -c "0A1B2C3D4E01\|090005AC99E2" /tmp/capture.jsonl   # 0: invented IDs (00CAFE…, 09CAFE…) instead
```

The summary lists the uploads by code, the sensors and their types, and the answers.

#### 4.7.10 Requests from others

Anyone on the network can send to the proxy port, also in a gateway's name. Setup: 4.7.1, Gateway 803D4E01 added.

```bash
for id in 0A0000000001 0A0000000002 0A0000000003; do
  curl -s -o /dev/null -w "%{http_code}\n" -X PUT -H "HTTP_IDENTIFY: 80000001:$id:C0" localhost:8099/gateway/put
done                                                   # 403 three times
curl -s -o /dev/null -w "%{http_code}\n" localhost:8099/   # 400 (not an upload)
grep WARNING config/home-assistant.log | grep -c "Refusing data of gateway"   # 1: one warning per 10 minutes, the rest at debug level
```

### 4.8 Updating from earlier versions

#### Upgrade test procedure

[mock] Checks that updating keeps what users have: entity IDs, devices, names, areas, disabled and hidden entities, units and automations. You run the code of an older release (`BASE`), set it up like a user, switch to the current code and compare what Home Assistant stored. `BASE=0996066` is 2.3.3, `BASE=main` 2.3.2.

**Commit your work first:** step 1 overwrites uncommitted changes in `custom_components/mobile_alerts`.

1. **The old version on a fresh Home Assistant:**

   ```bash
   BASE=0996066
   bash scripts/reset-ha.sh   # option 2
   git restore --source="$BASE" -- custom_components/mobile_alerts
   bash scripts/start-ha.sh   # 1, Enter at the poll interval
   ```

2. **Set it up like a user.** Add these devices (each with **Add integration** → MOBILE-ALERTS in 2.x):

   | Device ID | Model question | Name |
   | --- | --- | --- |
   | `090005AC99E3` | none | Living Room |
   | `107EEEB46F02` | MA10350 | Basement |
   | `0B0005AC99E6` | none | Roof Wind |
   | `1200099803A1` | none | Front Door |
   | `180005AC99E7` | MA10870 | Freezer Power |

   Then:
   - *Basement*, water entity (`sensor.basement_moisture`): entity ID `sensor.basement_water_alarm`, name `Water alarm`.
   - *Roof Wind*, Wind Direction (Degrees): disable it.
   - *Freezer Power*, Temperature T1: hide it.
   - *Living Room* device: rename it to `Wohnzimmer`, area **Living Room**.
   - An automation: when `sensor.basement_water_alarm` changes to `on`, a persistent notification.
   - Optional: disable the entry *Front Door*.

   Wait a minute: Home Assistant saves registry changes with a delay.

3. **Snapshot of the old version:**

   ```bash
   bash scripts/stop-services.sh
   python3 scripts/registry_snapshot.py -o config/upgrade-before.json   # 5 config entries, 5 devices, 22 entities
   ```

4. **The current version:**

   ```bash
   git restore -- custom_components/mobile_alerts
   git status --short custom_components   # must print nothing
   bash scripts/start-ha.sh               # 1
   ```

   In Home Assistant:
   - one entry, **MOBILE-ALERTS**, with the 5 devices;
   - `grep "Converting 5 MOBILE-ALERTS" config/home-assistant.log` prints one line;
   - all devices show values (except Front Door, if disabled);
   - the automation still finds `sensor.basement_water_alarm`;
   - the history of *Wohnzimmer Temperature T1* goes on across the update;
   - **Settings → Repairs** has no MOBILE-ALERTS notice.

5. **Compare:**

   ```bash
   bash scripts/stop-services.sh
   python3 scripts/registry_snapshot.py -o config/upgrade-after.json
   python3 scripts/registry_snapshot.py --compare config/upgrade-before.json config/upgrade-after.json --to-hub
   ```

   Expected:
   - `after:  HA …, 1 config entries, 5 devices, 22 entities`;
   - `(5 device(s) now have the manufacturer MOBILE-ALERTS, as expected since 3.1)`;
   - `No differences besides the move into the hub.`

   If Front Door was disabled, there are four lines instead of the last one, because a disabled entry becomes a disabled device:

   ```
   devices: ~ mobile_alerts:1200099803A1 disabled_by: 'config_entry' -> 'user'
   entities: ~ sensor/1200099803A1_battery (sensor.front_door_battery) disabled_by: 'config_entry' -> 'device'
   entities: ~ sensor/1200099803A1_last_seen (sensor.front_door_last_seen) disabled_by: 'config_entry' -> 'device'
   entities: ~ sensor/1200099803A1w (sensor.front_door) disabled_by: 'config_entry' -> 'device'
   ```

   A line with `!` means a device didn't move completely.
6. **A second start changes nothing.** Start, stop, take another snapshot, compare it with `upgrade-after.json` (without `--to-hub`) → `No differences.` The log of that start has no `Converting` and no `Attaching` lines.

#### More update checks

1. **3.0's entry title.** Rename the entry to `Mobile Alerts` (⋮ → Rename) and restart. → It is called **MOBILE-ALERTS** again. Rename it to `My sensors` and restart → it stays *My sensors*.
2. **Entry of another integration.** Stop, `python3 scripts/fake_config_entry.py foreign`, start. → **Settings → Repairs**: *MOBILE-ALERTS entry from another integration*. The fake entry stays as it is; the log has `has no device id: not created by this integration`; the entry and its devices work. Delete the fake entry → the notice is gone. While such an entry exists and there is no MOBILE-ALERTS entry, MOBILE-ALERTS can't be added (one entry per integration); the notice says so.
3. **Entries of a newer version.** Stop, `python3 scripts/fake_config_entry.py newer`, start. → **Settings → Repairs**: *MOBILE-ALERTS was downgraded*; the fake entry shows a migration error. Delete it → the notice is gone.
4. **Back to 2.3.3** (optional). Stop, `git restore --source=0996066 -- custom_components/mobile_alerts`, start. → 2.3.3's notice *Mobile Alerts was downgraded*; the entry shows *Migration error*. Stop, `git restore -- custom_components/mobile_alerts`, start → everything works again (2.3.3 didn't change the entry). A real user restores the backup instead.
5. **Interrupted conversion** (optional, about 10 minutes). While Home Assistant is starting, it saves the registries up to 3 minutes after the config entries. If it stops in between, the next start attaches entities and devices to the entry again.
   1. Reset (option 2), `git restore --source=0996066 -- custom_components/mobile_alerts`, start, add `090005AC99E3` and `1200099803A1`, wait a minute.
   2. Stop, take a snapshot `config/crash-before.json`, `git restore -- custom_components/mobile_alerts`.
   3. In a second terminal, in the repository, start this watcher:

      ```bash
      until grep -qs "Converting 2 MOBILE-ALERTS device entries" config/home-assistant.log; do sleep 0.5; done; sleep 3; kill -9 "$(cat /tmp/ha_server.pid)"; echo "HA killed"
      ```

   4. Start Home Assistant (Ctrl+C after `HA killed`). Take a snapshot `config/crash-killed.json` and compare it with `crash-before.json` using `--to-hub`. → Lines with `!`: the registries still point at the old entries. (`expected one hub, found 0` or no differences: the kill came too early or too late; repeat.)
   5. Start normally. → The log has `Attaching … to the MOBILE-ALERTS hub` for each entity and both devices; both show values. A snapshot compared with `crash-before.json` using `--to-hub` → no differences besides the move into the hub.
6. **Newer Home Assistant** (optional). From 2026.8 on, a device belongs to exactly one entry, and the conversion uses another call. Run the upgrade procedure with it:

   ```bash
   python3 -m venv ~/ha-latest && ~/ha-latest/bin/pip install homeassistant   # Python 3.14
   export PATH=~/ha-latest/bin:$PATH   # start-ha.sh runs the first hass on the PATH
   ```

   The newer version converts the stored registries: run `reset-ha.sh` before going back to the devcontainer's Home Assistant.

### 4.9 Names and languages

[mock]

1. The integration, the entry and the devices' manufacturer say **MOBILE-ALERTS** (TFA models: *TFA Dostmann*). The entities' attribution says *Data from MOBILE-ALERTS*.
2. Profile → language **Deutsch** → the dialogs, notices and entity names are in German (*Gerät hinzufügen*, *Gateway hinzufügen*, …).
3. Spanish, French, Portuguese and Chinese: only the device ID step and most entity names are translated. The menus, **Add device**, gateways, options and repair notices are in English (not translated yet).

### 4.10 Documentation

Read on GitHub, after pushing:
- `README.md`;
- `docs/manual.md`;
- the newest section of `CHANGELOG.md`.

Check:
- the links and anchors work, and the images show;
- the version is the one being released;
- the CHANGELOG date is the release date;
- it makes sense to someone who doesn't know the code.

### 4.11 Statistics from the cloud

[mock] `scripts/backfill_statistics.py` is a separate script, not part of the integration ([docs/backfill.md](../docs/backfill.md)). It writes Home Assistant's statistics only after asking; no restart needed.

1. **Setup.** Home Assistant runs with the mock and has had some devices for 2 hours or more (statistics are hourly; the last 2 hours aren't compared). Profile → **Security** → **Long-lived access tokens** → **Create token**. In a second terminal, in the repository:

   ```bash
   export HA_TOKEN='the token'
   export MOBILE_ALERTS_WEB_URL=http://localhost:8888
   export MOBILE_ALERTS_API_URL=http://localhost:8888/api/pv1/device/lastmeasurement
   export MOBILE_ALERTS_PHONE_ID=123456789012
   curl -s -X POST localhost:8888/control -d '{"clear_requests": true}'; echo
   .venv/bin/python scripts/backfill_statistics.py --url http://localhost:8123 --from <last month, e.g. 2026-11> --pause 1
   ```

2. **While it runs**, one line per step with the time: *Home Assistant: … entities of … sensors to compare*, *API: last readings of …*, *Website 1/2: start page*, *Website 2/2: sensor overview*, *Website: … sensors, … requests, one every 1 s (about …)*, then per request e.g. *Website 3/N: Küche, today's page*: first every sensor's page, then the months in turns (every sensor's newest, then every sensor's next); after the last request, per sensor *Küche: … messages* or *left out, …*; last *Comparing … entities with Home Assistant's hours*. The last request number is N.
3. **The report.** →
   - *Website: N requests.* N = 2, plus 3 per device that has entities in Home Assistant (its page and two month pages).
   - *Page times are UTC+01:00, the time measured.*
   - Each device with its name from the mock's phone list, e.g. *Küche*, its oldest message (start of last month), *the website from …* (90 days or 18 months back) and its columns, e.g. `Temperatur -> sensor.…_temperature`.
   - *Hours from … to …* (Home Assistant's time zone) per entity, from the start of last month until 2 hours ago: mostly *missing*; the hours Home Assistant ran *same* or *differs* (the mock's history is invented apart from its live values).
   - *Left out*: e.g. disabled entities, entities without statistics yet.
   - The last report line: *To import: N missing hours of M entities.*, plus *Hours that differ stay as they are (--overwrite replaces them).* if any differ.
   - The phone ID isn't in the output: add `2>&1 | grep -c 123456789012` → `0`.
   - The request log (the one-liner in [1](#the-mock-cloud)): one `POST /` (the overview), then `/Home/MeasurementDetails`, all *browser*, at least 1 s apart.
4. **Stops.** Each time `Stopped: … Nothing was written.` and exit code 1; the last progress line shows the request that was refused:
   - `{"web": "busy"}` → *the website wants fewer requests (HTTP 429)*; `blocked` → *refused the request (HTTP 403)*; `down` → *answered HTTP 503*; `changed` → *the overview page has changed: no sensor list*. The request log ends at the refused request. Then `{"web": "ok"}`.
   - `{"mode": "http500"}` → *the API answered HTTP 500*. Then `{"mode": "ok"}`.
   - **Refused midway, not stopped:** `{"web_busy_after": 6}`, then `--device 090005AC99E2 --device 030005AC99E8 --from <last month>` → the progress: start page, overview, both sensors' pages, both sensors' newest month, then *Website 7/…* refused and *Website: stopped, the website wants fewer requests (HTTP 429), it asks to wait 60 s; comparing what was read*. The report: *Website: 7 requests in … s.*, *It refused the last one: …*, both sensors with this month only (*…, <this month> to <this month>*), then *To read on later, for what wasn't read:* `python scripts/backfill_statistics.py --url http://localhost:8123 --from <last month> --to <last month> --device 090005AC99E2 --device 030005AC99E8`; the same on the terminal as *To read on later: …*, before the question. Answer `n`. Then `{"web": "ok"}`, and run that command with `.venv/bin/` in front → *Website: 6 requests …*, both sensors with *<last month> to <last month>*, no *To read on later*. Answer `n`.
   - `MOBILE_ALERTS_PHONE_ID=999999999999` → *the website doesn't know this phone ID, or it has no sensors*.
   - `HA_TOKEN=wrong` → *Home Assistant refused the token*. Without `HA_TOKEN` → a hint where to create one.
   - Ctrl+C while it reads the website → *Stopped. Nothing was written.*
5. **Import.** After the report, on the terminal: *Import N missing hours of M entities into Home Assistant? It can't be undone: make a backup first. [y/N]*
   - Enter → *Not imported.*, exit code 0 (`echo $?`). Ctrl+C at the question → the same.
   - Run it again with `< /dev/null` → no question, *Not imported: no terminal to ask. Run again with --yes to import.*
   - Run it again, answer `y` → per entity *Home Assistant: sensor.…: N hours imported*, then *Imported N hours into Home Assistant.*
   - In Home Assistant, a **Statistics graph** card with an imported entity, period *hour*, last month → the hours from before the devices were added show the mock's daily wave. The History panel for last month shows them too.
   - Run it again → *missing* 0 everywhere, the imported hours *same*, *Nothing to import.*, no question. Where hours differ, the line adds *Hours that differ stay as they are (--overwrite replaces them).*
   - `--yes` → no question (only to see it: nothing is missing any more).
6. **Overwrite.** Run it with `--overwrite` → *To import: 0 missing hours and N hours that differ (overwritten), of M entities.*; the question says the same. `y` → per entity *… N hours imported (N overwritten)*, then *Imported N hours into Home Assistant, N of them overwritten.* Run it again → *differs* 0, *Nothing to import.*
7. **Rain.** Add the rain gauge `150005AC99E5` (*Garten Regen*) and wait 3 hours or more (Home Assistant's first full hour, plus the 2 hours not compared); then run it with `--device 150005AC99E5 --from <last month>`.
   - The report: `Regen -> sensor.…_rain_quantity_total, sensor.…_rain_counter_total` (the counter from the rain total), the units `mm` and `flips`, the note *Rain: the total at the hour's end. Imported hours continue Home Assistant's sum; …*. The hours Home Assistant ran are *same*.
   - Before that: both are left out with *no hours in HA to continue its sum from*.
   - Import with `y`. A **Statistics graph** card with both entities, stat type *Change*, chart type *Bar*, period *Day*, last month and this → 2.064 mm and 8 flips each full day, also before the device was added, and no jump on the day Home Assistant's own hours begin. With period *Hour*: 0.258 mm in the hours that start at 0:00, 3:00, … UTC, 0 otherwise.
   - Run it again → *Nothing to import.*
8. **How far back.** Add the voltage monitor `180005AC99E7` (type 18) and wait 3 hours or more; then run it with `--device 180005AC99E7`, without `--from`, and answer `n`.
   - The progress: its page, then the months newest first, from this one back to the month before the one 120 days ago. That's more than the start's estimate (*Website: 1 sensor, N requests*, by the stated 90 days and one month more). The oldest has no data, and the script stops there instead of going on to 2014.
   - The report: *… messages from <120 days ago>, <the oldest month read> to <this month>, none in <the oldest month read>; the website from 2014-01-01*; hours from the first whole hour after the oldest message, mostly *missing*.
   - With `--device 030005AC99E8` (type 03) instead → *the website from <90 days ago>*, months back to the one before that date's month, *none in <that month>*: the script looks one month further back than the page offers.
9. **Home Assistant not running** (optional, about 5 hours). The rain gauge `150005AC99E5` is in Home Assistant for a day or more. Stop Home Assistant shortly before a flip (the mock flips at 0:00, 3:00, … UTC), e.g. at 08:50 UTC, and start it again over 2 hours later, e.g. at 11:10 UTC. The times below are UTC; the report shows Home Assistant's time zone.
   - Between 12:00 and 13:00, `--device 150005AC99E5 --overwrite` → *Hours that differ where Home Assistant held one value: … 09:00 to … 10:00: …*, with the rain total, the rain counter and (unless its hour happens to match) the temperature. Then *--overwrite leaves the hours that differ of these entities as they are …* for the total and the counter: *… 10:00 would get -0.258 mm* and *-1 flips*, *That hour is compared from … 13:00: run again then.* *To import* counts only the temperature's hours that differ (the mock's history is invented). Answer `n`.
   - After 13:00, the same → the period *… 09:00 to … 11:00*, no *--overwrite leaves …*; *To import* counts the rain's 4 hours too. `y`. The Statistics graph card of step 7, period *Hour* → 0.258 mm at 09:00, nothing below 0.

---

## 5. With real hardware

Start with `bash scripts/start-ha.sh` → **2** (real cloud), Enter at the poll interval. Stop the mock gateways. Your gateway's ID is its MAC address: don't post the output of the discover script or a log publicly.

### 5.1 Real cloud and phone ID

[cloud]

1. **By device ID.** Add one of your sensors. → Values as in the app (up to 10 minutes older). The sensor type decides the model where it can: an `09…` sensor is an MA10300 and a `02…` sensor an MA10100, without a question; `03…` sensors still get one.
2. **From the phone ID** (in the app under Settings). → Your sensors with their app names; sensors silent for over a day aren't preselected. The app's action log shows a dashboard query at that time.

### 5.2 Real gateway

[gateway]

1. **Find it (read-only).** On the Home Assistant machine: `python3 scripts/discover_gateways.py`, or `--target <gateway IP>`. → Its ID, address, data server and proxy setting, as on its web page (`http://<gateway IP>/`). Nothing changes.
2. **Add it.** **Add gateway** → *Search the network*, or *Enter its IP address* for a gateway in another network (searches don't pass routers). Forwarding on. → Added within a minute. Between two networks, the router must pass UDP 8003 from Home Assistant to the gateway and TCP 8099 from the gateway to Home Assistant (manual: *Gateways in another network*). The errors:
   - *No gateway answered at …, UDP port 8003*: Home Assistant can't reach the gateway.
   - *… UDP port 18003*: Home Assistant still runs with the mock settings ([section 6](#6-troubleshooting)).
   - *The gateway took the setting but sent nothing to Home Assistant*: the gateway can't reach Home Assistant's address and port.
3. **Values within seconds**, and the app keeps updating. The gateway device: *Data server* **Takes the data**, *Sensors heard* your sensors plus the neighbours'; **Visit** opens its web page.
4. **Choose from what my gateways hear** → your neighbours' sensors and yours not set up yet, with values you can compare with their displays.
5. **The cloud can't be reached.** Block plain HTTP from the Home Assistant machine to the data server for 5–15 minutes:

   ```bash
   getent ahostsv4 www.data199.com | head -1   # the data server's address
   sudo nft add table inet ma_test
   sudo nft add chain inet ma_test out '{ type filter hook output priority 0; }'
   sudo nft add rule inet ma_test out ip daddr <address> tcp dport 80 reject with tcp reset
   sudo nft delete table inet ma_test          # unblock
   ```

   → *Data server* **Not reached or error**; the values keep updating; *Last upload* moves only with new messages. The gateway resends every second or two, and after unblocking the app shows the gap filled.
6. **Home Assistant stopped** for 5–10 minutes. → After the start, the gateway sends what it kept; the app gets everything. (Unplugging the gateway's network cable is different: the messages from that time are lost, and its clock starts from zero.)
7. **Without internet** (not tested yet). Add the gateway with forwarding off, **Poll the cloud** off. In your router, block internet access for the gateway and the Home Assistant machine for 15 minutes.
   - The values keep updating within seconds.
   - *Data server* shows **Not passed on**; no resends.

   Restart Home Assistant during the block. → No cloud error in the log; the entities come back with each sensor's next message.
8. **Remove it.** ⋮ → **Delete**. → The gateway's web page shows its original proxy setting again; the app keeps updating.
   - **Not reachable when deleted:** unplug its cable first. → The repair notice appears. Plug it back in → within 10 minutes the setting is back and the notice is gone.
9. **Capture for a bug report.** Entry ⋮ → **Enable debug logging**, wait for a few uploads, **Disable debug logging** (the browser downloads the log). Run `python3 scripts/anonymise_capture.py <log> -o capture.jsonl` and share only `capture.jsonl`, never the log.


### 5.3 Statistics from the real cloud

[cloud] Reads your Home Assistant and the MOBILE-ALERTS website; writes the missing hours after asking.

1. Create a long-lived token in your Home Assistant. On a computer with Python 3.12+ and aiohttp:

   ```bash
   export HA_TOKEN='the token'
   python3 scripts/backfill_statistics.py --url http://<Home Assistant>:8123 --from <last month> --to <last month>
   ```

   Type the phone ID when asked (it doesn't show). → A progress line every 1–3 s (*Website 7/36: …*), about (2 + 2 per sensor) × 2 s in all, then the report:
   - each sensor with its name from the app, its oldest message, *the website from …* and its columns;
   - per entity about 720–744 hours of last month: *same* where Home Assistant ran, *missing* where it didn't, *differs* small (e.g. under 0.5 °C) and explained by the cloud's measuring times;
   - nothing in the output is your phone ID.

   At the question, Enter → *Not imported.*
2. **Import.** Make a backup of Home Assistant (**Settings → System → Backups**). Run it again and answer `y`. → *Imported N hours into Home Assistant.* A **Statistics graph** card (period *hour*) or the History panel for last month shows the hours Home Assistant was missing. A third run → *missing* 0, *Nothing to import.*
   - **Overwrite** (with a month where hours differ, e.g. the month Home Assistant started): add `--overwrite` → the report's *To import* and the question name the hours that differ; `y` → *…, N of them overwritten.* A run after it → *differs* 0.
   - **After Home Assistant wasn't running** for an hour or more: the report lists those hours under *Hours that differ where Home Assistant held one value*. If it rained then, within 3 hours of the start `--overwrite` names the rain entities under *--overwrite leaves the hours that differ of these entities as they are* with *That hour is compared from …*; from then on they're overwritten, without an hour below 0.
   - **Rain:** the rain gauge's *Rain Quantity Total* and *Rain Counter Total* are compared too (`Regen -> …` lists both), from the hour of the gauge's oldest message: with `--device` and the gauge's ID alone, *Hours from* is that hour. After the import, a **Statistics graph** card with them, stat type *Change*, chart type *Bar*, period *Day* → the days before Home Assistant had the gauge show rain where the app's history does, and the day its own hours begin has no jump.
3. The website's **Aktionslog** (menu after entering the phone ID): no new entry for the run (December 2026: 7 runs, none listed).
4. **How far back,** without `--from`: `--device` with your air pressure sensor (type 18, its ID starts with 18) and one of type 03 → per sensor *the website from …*: 2014-01-01 for type 18 (and for the rain gauge, type 08), 90 days back for type 03 (December 2026). Each sensor: the months back to the first without data, then *none in …*; its oldest message is where its data on the website starts. For type 03 that's the month before its page's earliest date (the website had nothing older in December 2026). Answer `n`.
4. Don't post the output publicly: it holds your entity IDs and sensor names.

---

## 6. Troubleshooting

- **Port in use** (`Address already in use`): `bash scripts/stop-services.sh`, or other ports with `MOCK_API_PORT` / `HA_PORT`.
- **Home Assistant doesn't start, shows *Recovery mode* or *Unable to connect*:** `bash scripts/reset-ha.sh` (option 2), then `start-ha.sh`.
- **MOBILE-ALERTS missing under Add integration:** `ls -la config/custom_components` must show the link to the working tree; restart Home Assistant.
- **The real gateway isn't found at UDP port 18003, or uploads go to the mock:** Home Assistant still has the mock variables. A restart from the UI keeps them. Stop it and start with `start-ha.sh` → 2, then check with the `environ` command under [Test variables](#test-variables).
- ***Device not found* with the mock:** use an ID from the [table](#the-mock-cloud).
- **Old names or texts in the UI:** reload the browser with Ctrl+F5.
- **A dialog doesn't change after a code change:** restart Home Assistant; reloading the entry doesn't load new code.
