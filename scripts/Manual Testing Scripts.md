# Manual Testing Guide - MOBILE-ALERTS Integration

## Overview

This guide explains how to manually test the MOBILE-ALERTS Home Assistant integration. You can choose between:

- **Mock API** - Test with simulated devices (no real hardware needed)
- **Real API** - Test with your actual MOBILE-ALERTS devices

The test environment automatically sets up Home Assistant with the MOBILE-ALERTS integration.

## Quick Start

### 1. Start the Test Environment

```bash
cd /workspaces/mobilealerts
bash scripts/start-ha.sh
```

You will be prompted to choose:

1. **Mock API** (default) - For testing without real devices
2. **Real API** - For testing with actual MOBILE-ALERTS devices

The script will then:

- ✅ Start Mock API Server on port 8888 (if option 1 selected)
- ✅ Start Home Assistant on port 8123
- ✅ Create symlink to `custom_components/mobile_alerts` in config directory
- ✅ Configure environment variables (Mock API only)
- ✅ Display available test devices (Mock API only)

**Mock API vs Real API:**

- **Mock API** (Option 1):

  - Uses test devices with fake data
  - No internet connection required
  - Sets `MOBILE_ALERTS_API_URL` to `http://localhost:8888`
  - Perfect for development and testing

- **Real API** (Option 2):
  - Connects to actual MOBILE-ALERTS cloud service
  - Requires real devices and internet connection
  - No `MOBILE_ALERTS_API_URL` set (uses default production API)
  - Use your real Device IDs from the MOBILE-ALERTS app

**Important:** The script automatically creates a symlink so Home Assistant finds the MOBILE-ALERTS integration:

```bash
ln -s /workspaces/mobilealerts/custom_components /workspaces/mobilealerts/config/custom_components
```

This is why the integration shows up in Home Assistant UI.

### 2. Open Home Assistant UI

Open your browser to: **http://localhost:8123** (or the port in [`HA_PORT`](#ha_port))

Attention: port forwarding in VS Code 8123 to localhost:8123 must be active, because HA runs in dev container connected via WDSL or SSH remote extension.

### 3. Add a Device

1. Go to **Settings** → **Devices & Services**
2. Click **Add Integration**
3. Search for **MOBILE-ALERTS**
4. Enter a Device ID:
   - **Mock API**: Use test Device IDs (see table below)
   - **Real API**: Use your actual Device ID from MOBILE-ALERTS app
5. Watch the detection and sensor creation

### 4. Stop the Test Environment

```bash
bash scripts/stop-services.sh
```

### 5. Reset Home Assistant (Clean Slate)

If you need to reset Home Assistant to a clean state (e.g., after testing, corrupted data, or onboarding issues):

```bash
bash scripts/reset-ha.sh
```

This interactive script will:

- ✅ Stop Home Assistant and Mock API Server
- ✅ Remove all runtime files (.storage, database, logs, etc.)
- ✅ Ask you how to handle configuration.yaml:
  - **Option 1:** Keep current configuration
  - **Option 2:** Restore default test configuration (from `tests/default_configuration.yaml`)
  - **Option 3:** Restore from Git (git checkout)
- ✅ Keep only `configuration.yaml` (based on your choice)

**When to use reset:**

- Home Assistant shows "Unable to connect"
- Onboarding stuck or failed
- Testing different configurations
- Starting fresh after integration changes

After reset, simply run `bash scripts/start-ha.sh` again to start with a clean environment.

## Test controls: fast polling and fault injection

### Fast polling

Normally the integration polls every 10 minutes. For testing, `start-ha.sh` asks for a poll interval; press Enter for the production default or type e.g. `30`. You can also set it beforehand:

```bash
MOBILE_ALERTS_SCAN_INTERVAL_SECONDS=30 bash scripts/start-ha.sh
```

The minimum is 20 seconds. When the override is active, the HA log shows a warning `Polling every 30 seconds because MOBILE_ALERTS_SCAN_INTERVAL_SECONDS is set (testing aid only)`. Don't use it with the real API: MOBILE-ALERTS allows at most 3 calls per minute per sensor.

### Changing values

Every poll of the mock API returns fresh timestamps (`ts`, `c`, `lastseen`) and slightly changed `t1` and `h` values. If an entity's value or its "Last Seen" sensor stops changing, polling has stopped. `t2` never changes, because for some models it is a flag (MA10350 water, MA10870 AC power).

### Fault injection (`/control`)

Change how the mock API answers while HA is running:

```bash
# Every API call fails with HTTP 400 (issue #54) / HTTP 500 / HTTP 429 (rate limit) / success:false
curl -X POST localhost:8888/control -d '{"mode": "http400"}'
curl -X POST localhost:8888/control -d '{"mode": "http500"}'
curl -X POST localhost:8888/control -d '{"mode": "http429"}'
curl -X POST localhost:8888/control -d '{"mode": "success_false"}'

# Answer only after 35 s (the integration gives up after 30 s)
curl -X POST localhost:8888/control -d '{"mode": "timeout"}'

# Back to normal
curl -X POST localhost:8888/control -d '{"mode": "ok"}'

# One device disappears from the responses / comes back
curl -X POST localhost:8888/control -d '{"drop": "090005AC99E2"}'
curl -X POST localhost:8888/control -d '{"restore": "090005AC99E2"}'

# Report low battery for one device / back to OK
curl -X POST localhost:8888/control -d '{"low_battery": "090005AC99E1"}'
curl -X POST localhost:8888/control -d '{"battery_ok": "090005AC99E1"}'

# A device's last reading is 3 days old / current again
curl -X POST localhost:8888/control -d '{"stale": "0B0005AC99E6"}'
curl -X POST localhost:8888/control -d '{"fresh": "0B0005AC99E6"}'

# Web viewer (phone ID list): refuses (HTTP 403) / is down (HTTP 503) /
# shows a page without the list (website changed) / back to normal
curl -X POST localhost:8888/control -d '{"web": "blocked"}'
curl -X POST localhost:8888/control -d '{"web": "down"}'
curl -X POST localhost:8888/control -d '{"web": "changed"}'
curl -X POST localhost:8888/control -d '{"web": "ok"}'

# Show the current state / reset everything
curl localhost:8888/control
curl -X POST localhost:8888/control -d '{"reset": true}'
```

Several keys can be combined in one call, e.g. `{"mode": "ok", "restore": "090005AC99E2"}`.

### Request log (`/requests`)

Shows the last 50 API calls with time, requested device IDs and the active mode. Use it to check which devices are polled and how often:

```bash
# Full log as JSON
curl -s localhost:8888/requests | python3 -m json.tool
# Compact: one line per request (time in UTC, mode, device ids)
curl -s localhost:8888/requests | python3 -c 'import json, sys; [print(r["time"][11:19], r["mode"], ",".join(r["deviceids"])) for r in json.load(sys.stdin)["requests"]]'
# Empty the log; the reply shows "logged_requests": 0
curl -s -X POST localhost:8888/control -d '{"clear_requests": true}'; echo
```

HA keeps polling while you look: with poll interval 30, a new request can arrive a moment after clearing. Check the times.

The web viewer requests ("Choose from my phone ID") are logged separately, under `web_requests`. One line per request, web viewer first, then API:

```bash
curl -s localhost:8888/requests | python3 -c 'import json, sys; d = json.load(sys.stdin); [print("web", r["time"][11:19], r["method"], "browser" if r["browser"] else "NOT A BROWSER", r["web"]) for r in d["web_requests"]]; [print("api", r["time"][11:19], r["mode"], ",".join(r["deviceids"])) for r in d["requests"]]'
```

### Mock web viewer (phone ID)

The mock also plays the MOBILE-ALERTS website `measurements.mobile-alerts.eu`, which "Choose from my phone ID" reads. `start-ha.sh` points the integration at it (`MOBILE_ALERTS_WEB_URL`). Its phone ID is **`123456789012`**; any other phone ID gets "unknown". The list has all mock devices with invented app names (table below), plus two that can't be added: **Alte Station** `0A0005AC99D0` (the API has no data for it) and **Neuer Sensor** `0F0005AC99F1` (values no model has). Like the real website, the mock answers HTTP 403 to requests without a browser User-Agent.

---

## Upgrade test procedure

Checks that updating keeps what users have: entity IDs, devices, names, areas, disabled and hidden entities, units and automations. You run the integration code of an older release (`BASE`) with the test tools of your current branch, set it up like a real user, then switch to the current code and compare what Home Assistant stored.

**Before you start:** commit your work. Step 1 overwrites uncommitted changes in `custom_components/mobile_alerts`.

**1. Old version on a fresh HA**

```bash
BASE=main   # the release users update from (main = 2.3.2)
bash scripts/reset-ha.sh   # option 2
git restore --source="$BASE" -- custom_components/mobile_alerts
bash scripts/start-ha.sh   # 1 (Mock API), Enter at the poll interval prompt
```

**2. Set it up like a real user** (http://localhost:8123)

Add these devices (Settings → Devices & services → Add integration → MOBILE-ALERTS):

| Device ID      | Model question  | Name          |
| -------------- | --------------- | ------------- |
| `090005AC99E3` | none            | Living Room   |
| `107EEEB46F02` | choose MA10350  | Basement      |
| `0B0005AC99E6` | none            | Roof Wind     |
| `1200099803A1` | none            | Front Door    |
| `180005AC99E7` | choose MA10870  | Freezer Power |

Then customize:

- **Basement**, water entity (`sensor.basement_moisture`): change the entity ID to `sensor.basement_water_alarm` and the name to `Water alarm`.
- **Roof Wind**, Wind Direction (Degrees): disable it.
- **Freezer Power**, Temperature T1: hide it (Visible off).
- **Living Room** device: rename it to `Wohnzimmer` and set the area **Living Room**.
- Create an automation: trigger = state of `sensor.basement_water_alarm` changes to `on`, action = a persistent notification. Save it.

Wait one minute: HA saves registry changes with a delay.

**3. Snapshot of the old version**

```bash
bash scripts/stop-services.sh   # waits until HA has saved everything and exited
python3 scripts/registry_snapshot.py -o config/upgrade-before.json
```

It prints `5 config entries, 5 devices, 22 entities`.

**4. Current version**

```bash
git restore -- custom_components/mobile_alerts   # back to your branch's code
git status --short custom_components             # must print nothing
bash scripts/start-ha.sh                         # 1 (Mock API)
```

In HA: all devices show values; the automation still finds `sensor.basement_water_alarm`; the history of `sensor.living_room_temperature_t1` (now shown as *Wohnzimmer Temperature T1*) contains the values from before the switch.

```bash
bash scripts/stop-services.sh
python3 scripts/registry_snapshot.py -o config/upgrade-after.json
python3 scripts/registry_snapshot.py --compare config/upgrade-before.json config/upgrade-after.json
```

Expected: `No differences.` Each line otherwise names one changed field, for example `entities: ~ sensor/107EEEB46F02water (sensor.basement_water_alarm) entity_id: ...`. Send me the output if anything shows up. From Step 10 on (3.0), the devices move into the hub: add `--to-hub` to the compare, see the Step 10 card.

---

## Test cards for the refactoring steps

Each step of the current refactoring ends with a test card. Run the automated tests first (VS Code task **Pytest**, or `python -m pytest tests`), then the manual checks.

**Restart Home Assistant after checking out or pulling a new step** (`bash scripts/stop-services.sh`, then `bash scripts/start-ha.sh`, or the card's reset). Home Assistant loads the integration's code only at startup. Restarting from the UI (Settings → System → ⋮ → Restart Home Assistant) works too; reloading an entry does not load new code.

### Step 1 — Mock API you can steer

1. `bash scripts/reset-ha.sh` (option 2), then `bash scripts/start-ha.sh`: choose **1 (Mock API)** and poll interval **30**.
2. The HA log (`config/home-assistant.log`) contains the warning `Polling every 30 seconds ...`.
3. Add the integration with device `090005AC99E3` (MA10230; detected without a model question). Open the device page.
4. Wait a minute: **Temperature T1**, **Humidity** and **Last Seen** change every 30 s.
5. `curl -X POST localhost:8888/control -d '{"mode": "http500"}'` → within 30 s all entities of the device become **unavailable**.
6. `curl -X POST localhost:8888/control -d '{"mode": "ok"}'` → within 30 s they show values again.
7. `curl -s localhost:8888/requests | python3 -m json.tool` → one entry per poll, each with `"deviceids": ["090005AC99E3"]`, and `"mode": "http500"` for the failed ones.
8. Restart without the override (`bash scripts/stop-services.sh`, `start-ha.sh`, press Enter at the interval prompt) → the log has **no** polling warning.

### Step 2 — CI runs lint and tests

Locally first (devcontainer or `.venv`):

1. `ruff check .` → `All checks passed!`
2. `python -m pytest tests` → all tests pass.

Then on GitHub:

1. Push the branch to your fork: `git push -u origin proxy`.
2. Open **Actions** → workflow **Validate** for the push. It has six jobs:
   - `validate-hassfest`, `validate-hacs` (unchanged)
   - `Ruff`
   - `Pytest (HA 2025.3)`, `Pytest (HA 2026.7.4)`, `Pytest (HA latest)`
3. All six are green. In each pytest job, the step **Installed versions** shows the Home Assistant version that was tested: 2025.3.x, 2026.7.4, and 2026.8 or newer.
4. If a single pytest job fails, the others still finish (`fail-fast: false`). Please send me the failing job's log.

### Step 3 — Upgrade contract

1. `python -m pytest tests` → all pass, including `test_upgrade_contract.py` (2 tests) and `test_registry_snapshot.py` (2 tests).
2. Run the [Upgrade test procedure](#upgrade-test-procedure) with `BASE=main` → `No differences.`
3. Check that the compare does catch changes: start HA again, rename any MOBILE-ALERTS entity ID, stop HA, then
   ```bash
   python3 scripts/registry_snapshot.py -o config/upgrade-renamed.json
   python3 scripts/registry_snapshot.py --compare config/upgrade-after.json config/upgrade-renamed.json
   ```
   → exactly one line with the old and the new entity ID, exit code 1 (`echo $?`).
4. `bash scripts/stop-services.sh` now waits up to 30 s for HA to exit before it force-kills it (before: 2 s, which could lose the last registry changes).

### Step 4 — API layer

1. `python -m pytest tests` → all pass (`test_api.py` now runs against the mock server over real HTTP).
2. `bash scripts/start-ha.sh`: Mock API, poll interval **30**. Add `090005AC99E3` and `1200099803A1` (if they're not there yet).
3. `curl -X POST localhost:8888/control -d '{"mode": "success_false"}'` → within 30 s all entities become **unavailable**, and the log has one line `Error fetching MobileAlertsCoordinator data: Error communicating with API: API error 99: Mock error (mode success_false)`. (Before: the poll counted as successful, so the entities showed *unknown* instead of unavailable, and an `API error: 99` line was logged on every poll.)
4. `curl -X POST localhost:8888/control -d '{"mode": "ok"}'` → values are back within 30 s; the log says `Fetching MobileAlertsCoordinator data recovered`.
5. Same with `{"mode": "http400"}` (the issue #54 symptom) → unavailable, log line ends with `HTTP 400`; `ok` → back.
6. `curl -X POST localhost:8888/control -d '{"drop": "1200099803A1"}'`, wait a minute → `grep "not found in API response" config/home-assistant.log` finds nothing at ERROR level any more (before: one error per entity and poll). The dropped device's entities show "unknown" for now; Step 6 makes them unavailable. `{"restore": "1200099803A1"}` afterwards.
7. While `{"mode": "success_false"}` is set, try to add another device (e.g. `090005AC99E1`) → the form shows an API error instead of "device not found". `ok` again afterwards.

### Step 5 — Coordinator lifecycle

All UI devices share one coordinator (one API request per poll). Before this step it was tied to the first device that was set up: renaming, reloading, disabling or removing that device stopped polling for **all** devices, while their entities kept showing the last values as if they were current.

Setup: `bash scripts/reset-ha.sh` (option 2), `bash scripts/start-ha.sh` with Mock API and poll interval **30**. Add, in this order: **A** `090005AC99E3`, **B** `090005AC99E4`, **C** `1200099803A1`.

To see which devices are polled (one line per request: time in UTC, mode, device ids):

```bash
curl -s -X POST localhost:8888/control -d '{"clear_requests": true}'; echo   # reply ends with "logged_requests": 0
date -u +%T
sleep 65
curl -s localhost:8888/requests | python3 -c 'import json, sys; [print(r["time"][11:19], r["mode"], ",".join(r["deviceids"])) for r in json.load(sys.stdin)["requests"]]'
```

Every line has a time after the `date` output: requests that came in after clearing. With poll interval 30 you get two or three lines.

With the default mock config, every poll also contains `090005AC99E1` and `090005AC99E2`: the YAML sensors in `config/configuration.yaml` share the coordinator with the UI devices. The lists below leave them out.

1. `python -m pytest tests` → all pass (new: `test_coordinator_lifecycle.py`).
2. **Rename A** (Settings → Devices & services → MOBILE-ALERTS → A's ⋮ → Rename). → The requests still contain B and C every 30 s, and B's temperature keeps changing.
3. **Disable B** (⋮ → Disable) → the requests contain only A and C. **Enable B** again → B is back in the requests and shows values.
4. **Remove A** (⋮ → Delete) → the requests contain only B and C; B and C keep updating.
5. **Setup error:** `curl -X POST localhost:8888/control -d '{"mode": "http500"}'`, then reload C (⋮ → Reload) → C shows **Retrying setup** (before: C looked loaded but had no entities, and never retried). `{"mode": "ok"}` → within about a minute C sets itself up again, without you doing anything.
6. **Restart with errors:** set `{"mode": "http500"}` again and restart HA (Settings → System → ⋮ top right → Restart Home Assistant). → All MOBILE-ALERTS entries show **Retrying setup**. `{"mode": "ok"}` → they all recover by themselves within a couple of minutes.

### Step 6 — Availability and config flow

Four fixes in what the entities show:

- A device missing from the API response showed **unknown** (or its last value). Now its entities are **unavailable**.
- Adding a device in the UI replaced the stored readings of all other devices with the new device's reading.
- The battery sensor always showed **OK**: it looked for a field the API doesn't send.
- An entity whose value the device doesn't report (the YAML `Fake MA10100 T2`: an MA10100 has no t2) logged `Invalid value for entity sensor.temperature_t2: unknown` on every poll.

Setup: `bash scripts/reset-ha.sh` (option 2, the default mock config with the YAML sensors), `bash scripts/start-ha.sh` with Mock API and poll interval **30**. Add **A** `090005AC99E3` and **B** `090005AC99E4`. Open A's and B's device pages side by side (Settings → Devices & services → MOBILE-ALERTS → device).

1. `python -m pytest tests` → all pass (new: `test_entity_availability.py`, availability and battery tests in `test_sensor.py`).
2. **Device missing:** `curl -X POST localhost:8888/control -d '{"drop": "090005AC99E3"}'` → within 30 s **all** of A's entities (temperature, humidity, battery, last seen) show **Unavailable**; B keeps updating. `{"restore": "090005AC99E3"}` → A has values again after the next poll.
3. **Adding a device:** add **C** `150005AC99E5` (rain gauge), without a name. → A and B keep their values during and after adding, nothing goes unavailable or unknown, and C shows values right away.
4. **Battery:** `curl -X POST localhost:8888/control -d '{"low_battery": "090005AC99E3"}'` → within 30 s A's Battery shows **Low** with a low-battery icon. `{"battery_ok": "090005AC99E3"}` → **OK** again.
5. **Value the device doesn't report:** Settings → Entities, search `temperature_t2` → `sensor.temperature_t2` (YAML `Fake MA10100 T2`) is **Unavailable**. The log has no `Invalid value` lines:

   ```bash
   grep -c "Invalid value" config/home-assistant.log   # 0
   ```

6. **API errors:** `{"mode": "success_false"}` → all MOBILE-ALERTS entities **Unavailable**; `{"mode": "ok"}` → back within 30 s.

### Step 7 — Edge cases, docs, release 2.3.3

- A device in YAML and in the UI ended up with duplicate or missing entities depending on what Home Assistant set up first. Now the UI entry always wins.
- New repair notices for entries this version can't use: one created by another integration with the same domain (ha_mobilealerts), and one from a newer version after a downgrade.
- `dump_raw_response` makes one API request instead of one per device.
- The add-device dialog had no text for "Device not yet supported" (English) and "already configured" (all languages).
- Version 2.3.3, CHANGELOG, user manual `docs/manual.md`, shorter README.

Setup: `bash scripts/reset-ha.sh` (option 2: the default mock config, with YAML sensors for `090005AC99E1` and `090005AC99E2`), `bash scripts/start-ha.sh` with Mock API and poll interval **30**.

1. `python -m pytest tests` → all pass (new: `test_edge_cases.py`, `test_translations.py`, one-request test in `test_service_dump_raw_response.py`).
2. **YAML and UI, same device:** add `090005AC99E2` in the UI with the name **Garden** (if asked for the model: MA10300). → The Garden device has no entities yet, because the YAML sensors still hold them (expected, see the manual). Restart Home Assistant (Settings → System → ⋮ → Restart Home Assistant). →
   - The log warns once: `grep "configured in both YAML" config/home-assistant.log`.
   - Garden has its entities with values, and they kept the entity IDs of the YAML sensors (`sensor.temperature_t1_2`, `sensor.temperature_t2_2`, `sensor.humidity`, `sensor.battery_2`, `sensor.last_seen_2`), not new `sensor.garden_…` IDs.
   - `grep -c "does not generate unique IDs" config/home-assistant.log` → `0`.
   - The request log has `090005AC99E2` once per poll.

   Restart two more times: same result each time. Home Assistant sets things up in a different order now and then; before, that could lose Garden's entities.
3. **Disabled UI entry:** disable Garden (⋮ → Disable), restart. → Garden's entities are still listed under Garden (disabled), not as loose YAML entities, and the requests contain only `090005AC99E1`. Enable Garden again → back with values.
4. **Entry from another integration:** `bash scripts/stop-services.sh`, `python3 scripts/fake_config_entry.py foreign`, `bash scripts/start-ha.sh`. →
   - Settings → Repairs shows **MOBILE-ALERTS entry from another integration** (German UI: *MOBILE-ALERTS-Eintrag einer anderen Integration*), naming *Gateway 001D8C0E1234 (fake)*.
   - On the MOBILE-ALERTS page that entry shows **Failed to set up**; Garden keeps working.
   - Delete the fake entry (⋮ → Delete) → the notice is gone (reload the Repairs page).
5. **Downgrade:** stop, `python3 scripts/fake_config_entry.py newer`, start. → Settings → Repairs shows **MOBILE-ALERTS was downgraded** (*MOBILE-ALERTS wurde auf eine ältere Version zurückgesetzt*), naming *MOBILE-ALERTS (fake version 2)*; the entry shows a migration error; Garden keeps working. Delete the fake entry → the notice is gone.
6. **dump_raw_response:** clear the request log and note the time (`date -u +%T`), then Developer tools → Actions → **MOBILE-ALERTS: Dump Raw API Response** → Perform action. → The response lists all devices. The request log has **one** line at the time of the action (and the regular polls every 30 s); before, a second request followed 10 s later.
7. **Upgrade test procedure** (above) from `main` to this branch → `registry_snapshot.py --compare` prints **No differences**.
8. **Docs:** after pushing, read `docs/manual.md` and `README.md` on GitHub: links work, images show, and it makes sense to someone who doesn't know the code.

### Step 8 — Source-independent data model

This step is mostly internal, preparing for 3.0 and the local gateway. Entities now read a `Reading` (values, last seen, low battery) instead of the raw API response. The coordinator, not the API client, keeps the device list and the readings. UI and YAML devices get their entities from the same function, so their unique IDs can't drift apart. Users should see no difference, except:

- HTTP 429 (rate limit) gets its own log message.
- A YAML device listed twice with the same `type` no longer logs `does not generate unique IDs`.
- A timestamp the API sends out of range no longer fails the poll for all devices.

Setup: `bash scripts/reset-ha.sh` (option 2, default mock config with the YAML sensors), `bash scripts/start-ha.sh` with Mock API and poll interval **30**. Add **A** `090005AC99E3`, **B** `0B0005AC99E6` (wind) and **C** `107EEEB46F02` (choose MA10350).

1. `python -m pytest tests` → all pass. New: `test_models.py`, `test_coordinator.py` and `test_build_entities.py`; `test_api.py` was rewritten for the new API client.
2. **Everything as before:** A, B and C show values right away. B has **Wind Direction** and **Wind Direction (Degrees)**. C has **Moisture** (the water detector), not a T2 temperature. The YAML sensors (`sensor.temperature_t1`, `sensor.humidity`, …) show values; `sensor.temperature_t2` is Unavailable as in Step 6.
3. **Rate limit:** `curl -X POST localhost:8888/control -d '{"mode": "http429"}'` → within 30 s all MOBILE-ALERTS entities are **Unavailable**. The log has one line `Error fetching MobileAlertsCoordinator data: MOBILE-ALERTS API rate limit reached (HTTP 429); it blocks requests for 7 minutes`. `{"mode": "ok"}` → values are back within 30 s, and the log says `Fetching MobileAlertsCoordinator data recovered`.
4. **Step 6 checks still work:** `{"drop": "090005AC99E3"}` → only A goes Unavailable; `{"restore": ...}` brings it back. `{"low_battery": "090005AC99E3"}` → A's Battery shows **Low**; `{"battery_ok": ...}` → **OK**. A's **Last Seen** shows the time of the last poll.
5. **dump_raw_response** (Developer tools → Actions) → the same layout as in the manual: per entry, `devices` with `deviceid`, `lastseen`, `lowbattery` and `measurement`.
6. **Duplicate YAML line:** in `config/configuration.yaml`, copy the last item (`Fake MA10300 h`, type `h`) so it's listed twice, then restart HA. → `sensor.humidity` works, and `grep -c "does not generate unique IDs" config/home-assistant.log` prints `0` (before: `1`). Remove the copy again.
7. **Upgrade test procedure** (above) with `BASE=main` → `No differences.` This compares the YAML sensors' entities too.

### Step 9 — Hub entry and "Add device"

New installs get one entry, **MOBILE-ALERTS** (the hub), instead of one entry per device:

- **Adding the integration** creates the hub with the first device. Further devices are added with **Add device** (German: *Gerät hinzufügen*) on the MOBILE-ALERTS integration page. Each device is a subentry of the hub, with its own device page as before.
- **Changing a device:** the device's ⋮ menu under the hub has **Change device** (German: *Gerät ändern*), where you can edit the name and the model. Only models that match the device's values are offered. **Delete** removes the device and its entities.
- **One request:** all devices of the hub are read in one request per interval.
- **Reload on every change:** adding, changing or removing a device reloads the hub. All its devices are read again (one request) and are unavailable for a moment. Step 11 avoids this.
- **YAML devices:** a device that is in `configuration.yaml` can't be added. The message says to remove it there and restart; the entity IDs are kept.
- **2.x entries:** device entries from 2.x keep working next to the hub until Step 10 converts them.
- **Minimum Home Assistant version:** now 2025.3 (`hacs.json`).
- **Fixed:** the label of the model question was missing in Spanish, French, Portuguese and Chinese.

Setup: `bash scripts/reset-ha.sh` (option 2, default mock config with the YAML sensors for `090005AC99E1` and `090005AC99E2`), `bash scripts/start-ha.sh` with Mock API and poll interval **30**.

1. `python -m pytest tests` → all pass. New: `test_hub.py`; `test_config_flow.py` was rewritten for the hub.
2. **First device:** Settings → Devices & services → Add integration → **MOBILE-ALERTS**. The form is titled *Set up MOBILE-ALERTS*. Enter `090005AC99E3`, name `Living Room` → Submit. → The integration page shows one entry, **MOBILE-ALERTS**, with **Living Room** under it. Its device page shows values.
3. **Only one hub:** Add integration → MOBILE-ALERTS again → it stops at once with *MOBILE-ALERTS is already set up … choose Add device*.
4. **Add device:** on the MOBILE-ALERTS integration page, **Add device** → `107EEEB46F02` → the model question appears → choose **MA10300**. → A second device appears under the hub, with **Temperature T2**.
5. **Refused devices:**
   - Add device `090005AC99E3` → *This device is already configured*.
   - Add device `090005AC99E1` (a YAML sensor) → *This device is configured in configuration.yaml …*.
   - Add device `090005AC99` → *Device ID must be 12 characters long*.
6. **Change device:** ⋮ next to `107EEEB46F02` → **Change device**. The model list has MA10300 (selected) and MA10350. Choose **MA10350**, name `Basement` → Submit. → The device is called **Basement** and has **Moisture** instead of Temperature T2. The old Temperature T2 entity stays as *no longer provided*; delete it in its settings. (Since the Step 11 review fixes, it is deleted automatically.)
7. **One request per poll:** clear the request log and print it after 65 s (commands in Step 5). → Each poll has one line `090005AC99E3,107EEEB46F02` for the hub, and one line `090005AC99E1,090005AC99E2` for the YAML sensors (they keep their own request).
8. **Remove a device:** ⋮ next to Basement → **Delete**. → The device and its entities are gone (Settings → Entities, search `107EEEB46F02`), and the next requests contain only `090005AC99E3`.
9. **Setup error:** `curl -X POST localhost:8888/control -d '{"mode": "http500"}'`, then reload the hub (its ⋮ → Reload). → **Retrying setup**. `{"mode": "ok"}` → it recovers by itself within a couple of minutes.
10. **Old entries untouched:** run the [Upgrade test procedure](#upgrade-test-procedure) with `BASE=main` → `No differences.` The 2.x entries keep working as they are; the migration comes in Step 10.

### Step 9b — Add devices from the phone ID

Adding the integration and **Add device** now start with a menu: **Enter a device ID** (as in Step 9) or **Choose from my phone ID** (German: *Geräte-ID eingeben* / *Aus meiner Phone ID auswählen*).

- **Choose from my phone ID:** Home Assistant reads the device list of the phone from the MOBILE-ALERTS website (`measurements.mobile-alerts.eu`), then all listed devices in one API request. You choose from a list: name from the app · device ID · model(s) · last report.
- **Preselected:** devices that reported in the last 24 hours. Devices already set up (hub, 2.x entries, YAML) are not listed. Devices without data in the cloud, or with a model the integration doesn't know, are named above the list and can't be chosen.
- **Model question:** for each chosen device with several matching models, one after the other, with the device's name.
- **Names:** the devices get their names from the app.
- **Several devices at once:** the hub reloads once, not once per device.
- **The phone ID** is used for this one request; it is not stored or logged. The form says so, and that the app's action log shows the request as a dashboard query.
- **The website** answers only browsers, so this request sends a fixed browser User-Agent. If the website refuses anyway, is down or has changed, the form shows an error that points to **Enter a device ID**.
- Texts in English and German; the other languages show the new steps in English.

Setup: `bash scripts/reset-ha.sh` (option 2, default mock config with the YAML sensors for `090005AC99E1` and `090005AC99E2`), `bash scripts/start-ha.sh` with Mock API and poll interval **30**. The start output lists `MOBILE_ALERTS_WEB_URL=http://localhost:8888`. Then:

```bash
curl -X POST localhost:8888/control -d '{"stale": "0B0005AC99E6"}'
curl -s -X POST localhost:8888/control -d '{"clear_requests": true}'; echo
```

1. `python -m pytest tests` → all pass. New: `test_web_viewer.py`, `test_phone_flow.py`; `test_mock_api_server.py` covers the mock web viewer.
2. **Menu:** Settings → Devices & services → Add integration → **MOBILE-ALERTS** → *Set up MOBILE-ALERTS* with **Enter a device ID** and **Choose from my phone ID**.
3. **The list:** choose **Choose from my phone ID**. The form explains the website, the action log and that the phone ID isn't stored. Enter `123456789012` → *Choose devices*:
   - 10 devices (the 12 mock devices without the 2 YAML ones), e.g. *Wohnzimmer / Sofa · 090005AC99E3 · MA10230 · 2026-12-05 15:40* and *Büro & Werkstatt · 090005AC99E4 · MA10238 · …*. Ambiguous ones show both models, e.g. *Keller Wasser · 107EEEB46F02 · MA10300 / MA10350 · …*.
   - All are checked except **Dach Wind** (stale: last report 3 days ago).
   - Above the list: no data *Alte Station (0A0005AC99D0)*; model not supported *Neuer Sensor (0F0005AC99F1)*. The HA log has `Could not detect device model for device 0F0005AC99F1`.
4. **Choose and create:** uncheck all, check **Wohnzimmer / Sofa**, **Büro & Werkstatt**, **Kühltruhe Strom** and **Keller Wasser** → Submit. → Model question for *Kühltruhe Strom (180005AC99E7)*: **MA10870**; then for *Keller Wasser (107EEEB46F02)*: **MA10350**. → The hub with these 4 devices, named as in the app. Kühltruhe Strom has **Power**, Keller Wasser has **Moisture**.
5. **Requests:** print the log (command under *Request log* above). → `web` GET and POST, both `browser`; then one `api` line with the 12 listed devices that aren't in YAML (the list), one with the 4 chosen devices (the hub's setup), and the YAML sensors' polls `090005AC99E1,090005AC99E2`.
6. **Add several:** clear the log. Hub → **Add device** → **Choose from my phone ID** → `123456789012`. → Only the remaining 6 devices are listed. Check only **Dach Wind** and **Haustür** → Submit → *2 devices added: Dach Wind, Haustür*. Both appear under the hub with values. The log has one `api` line for the list and **one** for the hub's reload, with all 6 hub devices (not one reload per device).
7. **Add one:** Add device → phone ID → check only **Garten Regen** → the usual *Created* dialog; the device is called **Garten Regen**.
8. **Errors** (Add device → Choose from my phone ID):
   - `12345678901a`, `12345678901` (11 digits) and `1234567890123` (13 digits) → *The phone ID consists of 12 digits.*
   - `999999999999` → *No devices found for this phone ID …*
   - `curl -X POST localhost:8888/control -d '{"web": "blocked"}'`, phone ID `123456789012` → *Couldn't read the device list from the MOBILE-ALERTS website … **Enter a device ID** instead.* The HA log has `Could not read the device list from the MOBILE-ALERTS website: HTTP 403: the website refused the request`. The same with `{"web": "down"}` (`HTTP 503`) and `{"web": "changed"}` (`unexpected page`).
   - Still with `{"web": "changed"}`: close the dialog, Add device → **Enter a device ID** → `030005AC99E8` → works (model question). Then `{"web": "ok"}`.
9. **Phone ID not kept:** `grep -c 123456789012 config/home-assistant.log` → `0`. `grep -rl 123456789012 config/.storage` → prints nothing.
10. **German:** profile language Deutsch → Add device → *Geräte-ID eingeben* / *Aus meiner Phone ID auswählen*; the phone step and the list are in German.
11. **Live, with your phone ID (optional):** `bash scripts/reset-ha.sh`, `bash scripts/start-ha.sh` with the **real API** (the website is then the real one too). Add integration → **Choose from my phone ID** → your phone ID → your sensors with their app names. Wohnung ALT (no data since 2021) is either listed but not checked, or named under *no data*. Cancel, or add a few. The MOBILE-ALERTS app's action log shows a dashboard query at that time.

### Step 10 — Automatic migration to the hub

At the first start of this version, Home Assistant turns the 2.x device entries (one entry per device) into devices of one hub entry, **MOBILE-ALERTS**, before any of them loads:

- **The hub:** the oldest enabled 2.x entry becomes the hub; the other entries disappear once their device has moved. If a hub exists already (e.g. from testing Step 9), the devices move into it.
- **Kept:** each device keeps its device page, entities, entity IDs, unique IDs, names, area, labels, disabled and hidden flags, history and statistics. Automations keep working. The device is listed under the hub with the name it was added with.
- **Disabled entries:** the device of a disabled 2.x entry stays disabled in the hub (now as *disabled by the user*), so you can enable it on its own. Only if all entries were disabled is the hub disabled too.
- **Failure:** an entry that can't be converted stays as it was and shows a migration error. Settings → Repairs shows **MOBILE-ALERTS couldn't convert a device** (German: *MOBILE-ALERTS konnte ein Gerät nicht umwandeln*) with the error. The next start tries again. If the hub's own entry fails, nothing is converted that time.
- **Interrupted:** Home Assistant saves the entity and device registries up to 3 minutes after the config entries while it is starting. If it stops in between, the next start attaches the entities and devices to the hub again.
- **HA before 2026.1:** changing an entity ID there detaches the entity from its device's subentry and links the device to the hub without one; deleting that device later left its device page behind (HA bug, fixed in 2026.1). Every start repairs this and removes such left-over devices. The devcontainer's HA 2026.7.4 doesn't have the bug, so only the automated test `test_repairs_what_entity_renames_leave` checks it.
- 2.x entries no longer load next to the hub; their code is gone. Entries of another integration (ha_mobilealerts) are left alone, with the notice from Step 7.
- `scripts/registry_snapshot.py --compare BEFORE AFTER --to-hub` checks the move: every device of a 2.x entry is a device of the hub, its entities and device belong to it, and nothing else changed.

1. `python -m pytest tests` → all pass. New: `test_migration.py`. Removed: `test_coordinator_lifecycle.py` (it tested 2.x entries side by side, which no longer load). Adapted to the hub: `test_edge_cases.py`, `test_entity_availability.py`, `test_service_dump_raw_response.py`, `test_upgrade_contract.py`, `test_registry_snapshot.py`.
2. **Upgrade from 2.3.3:** the [Upgrade test procedure](#upgrade-test-procedure) with `BASE=0996066` (2.3.3). In its step 2, also disable the entry **Front Door** (⋮ next to it → Disable). Step 3 still prints `5 config entries, 5 devices, 22 entities`. In step 4, before stopping:
   - The MOBILE-ALERTS page shows one entry, **MOBILE-ALERTS**, with the 5 devices under it. `grep "Converting 5 MOBILE-ALERTS" config/home-assistant.log` prints one line.
   - All devices show values except Front Door (disabled). The automation and the history work as the procedure says.
   - Settings → Repairs: no MOBILE-ALERTS notice.

   Compare with `--to-hub`:

   ```bash
   python3 scripts/registry_snapshot.py --compare config/upgrade-before.json config/upgrade-after.json --to-hub
   ```

   Expected: `after:  HA …, 1 config entries, 5 devices, 22 entities`, then exactly these four lines (Front Door's device and entities, disabled before and after):

   ```
   devices: ~ mobile_alerts:1200099803A1 disabled_by: 'config_entry' -> 'user'
   entities: ~ sensor/1200099803A1_battery (sensor.front_door_battery) disabled_by: 'config_entry' -> 'device'
   entities: ~ sensor/1200099803A1_last_seen (sensor.front_door_last_seen) disabled_by: 'config_entry' -> 'device'
   entities: ~ sensor/1200099803A1w (sensor.front_door) disabled_by: 'config_entry' -> 'device'
   ```

   A line with `!` means a device didn't move completely. Send me the output if it differs.
3. **Second start changes nothing:** `bash scripts/start-ha.sh`, then `bash scripts/stop-services.sh`, `python3 scripts/registry_snapshot.py -o config/upgrade-again.json`, `python3 scripts/registry_snapshot.py --compare config/upgrade-after.json config/upgrade-again.json` → `No differences.` The log of this start has no `Converting` and no `Attaching` lines.
4. **Enable the disabled device:** start HA. Front Door's device page → ✏️ (device settings) → **Enabled** on → Update. → Its three entities are enabled again and show values within about a minute (Home Assistant reloads the hub 30 s after entities are enabled).
5. **Entry from another integration:** stop, `python3 scripts/fake_config_entry.py foreign`, start. → Settings → Repairs shows **MOBILE-ALERTS entry from another integration**. The fake entry stays as it is and shows a migration error; the log has `has no device id: not created by this integration`. The hub and its devices work. Delete the fake entry → the notice is gone.
6. **Interrupted conversion (optional, about 10 minutes):** a fresh 2.3.3 with two devices.

   ```bash
   bash scripts/reset-ha.sh   # option 2
   git restore --source=0996066 -- custom_components/mobile_alerts
   bash scripts/start-ha.sh   # 1 (Mock API)
   ```

   Add `090005AC99E3` (Living Room) and `1200099803A1` (Front Door). Wait a minute, then:

   ```bash
   bash scripts/stop-services.sh
   python3 scripts/registry_snapshot.py -o config/crash-before.json
   git restore -- custom_components/mobile_alerts
   ```

   In a **second terminal**, in the repository, start this watcher. It kills Home Assistant 3 s after the conversion, after the config entries were saved but before the registries were:

   ```bash
   until grep -qs "Converting 2 MOBILE-ALERTS device entries" config/home-assistant.log; do sleep 0.5; done; sleep 3; kill -9 "$(cat /tmp/ha_server.pid)"; echo "HA killed"
   ```

   In the first terminal `bash scripts/start-ha.sh` (1, Mock API). The watcher prints `HA killed`; start-ha.sh then waits in vain (Ctrl+C is fine). Check the state the kill left:

   ```bash
   python3 scripts/registry_snapshot.py -o config/crash-killed.json   # warns: not stopped cleanly (expected)
   python3 scripts/registry_snapshot.py --compare config/crash-before.json config/crash-killed.json --to-hub
   ```

   → Lines `entities: ! … is not in the hub's subentry for …` and `devices: ! …`: the registries still point at the old entries, as intended. (`expected one hub, found 0`: killed too early, nothing was saved; `No differences besides the move into the hub.`: killed too late. In both cases repeat from the reset.)

   Now start normally: `bash scripts/stop-services.sh`, `bash scripts/start-ha.sh`. → The log has `Attaching sensor.… to the MOBILE-ALERTS hub` for each entity and `Attaching device … to the MOBILE-ALERTS hub` for both devices; both devices show values under the hub. Stop, `python3 scripts/registry_snapshot.py -o config/crash-after.json`, compare `config/crash-before.json config/crash-after.json --to-hub` → `No differences besides the move into the hub.`
7. **Newer Home Assistant (optional):** from 2026.8 on, a device belongs to exactly one config entry and the migration moves it with a different call. CI runs the automated tests on the newest HA; to see it for real, repeat item 2 with it:

   ```bash
   python3 -m venv ~/ha-latest && ~/ha-latest/bin/pip install homeassistant   # needs Python 3.14
   export PATH=~/ha-latest/bin:$PATH   # start-ha.sh runs the first hass on the PATH
   hass --version                      # 2026.8 or later
   ```

   Then item 2 in this shell; the expected output is the same. The newer HA converts the stored registries to its format: afterwards run `bash scripts/reset-ha.sh` before starting the devcontainer's HA (2026.7.4) again.

### Step 11 — Device changes without a reload, release 3.0.0

Since Step 9, every change of a device reloaded the hub: all devices were read again and were unavailable for a moment. Now:

- **Add device** doesn't reload the hub. The new devices are polled from then on, and their entities start with the values the add dialog read, so adding makes no request of its own. The other devices aren't interrupted. (If the dialog's values are older than one poll interval, one request reads only the new devices; if that fails, their entities are unavailable until the next poll. The automated tests cover both.)
- **Delete** a device: no reload, no request; polls leave it out.
- **Change device**, name only: the device and its entities are renamed at once; entity IDs stay; no reload, no request.
- **Change device**, another model: the hub still reloads, because the entities differ.
- **A new hub** starts with the values the dialog read: one request fewer than in Steps 9 and 9b.
- **YAML sensors** keep their own request, as before. (The Step 9 card said this would change in Step 11; the plan keeps them apart, so I corrected that card.)
- Version **3.0.0**: CHANGELOG, user manual v2 (adding from the phone ID, changing and deleting devices, **Upgrading to 3.0**, the new repair notice), README.
- **Fixed:** two bullets were listed twice in the 2.3.3 changelog (my mistake in Step 7).

Setup: `bash scripts/reset-ha.sh` (option 2, default mock config with the YAML sensors for `090005AC99E1` and `090005AC99E2`), `bash scripts/start-ha.sh` with Mock API and the **default poll interval** (press Enter at the question). Polls then come only every 10 minutes, so the request log shows the requests your actions cause. Clear and print it with the commands under [Request log](#request-log-requests). Lines `090005AC99E1,090005AC99E2` are the YAML sensors' polls; ignore them.

1. `python -m pytest tests` → all pass. New in `test_hub.py`: adding one and several devices, adding while the cloud fails, deleting, renaming, a model change, deleting and adding again. New in `test_coordinator.py`: the readings handed over by the dialog, and a poll that runs while a device is added.
2. **New hub, one request:** clear the log. Add integration → **MOBILE-ALERTS** → **Enter a device ID** → `090005AC99E3`, name `Living Room` → Submit. → Living Room shows values. The log has **one** line, `090005AC99E3` (the dialog reading the device). Before this step, the hub's setup made a second one.
3. **Add a device:** clear the log. **Add device** → **Enter a device ID** → `090005AC99E4`, name `Office` → Submit. → Office shows values at once. The log has one line, `090005AC99E4`, and no other.
4. **Add several from the phone ID:** clear the log. **Add device** → **Choose from my phone ID** → `123456789012` → uncheck all, check **Dach Wind**, **Haustür** and **Garten Regen** → Submit → *3 devices added: …*. → All three show values. The log has one line with the 10 listed devices that aren't set up yet (the list), and no other.
5. **Nothing interrupted:** open the **Logbook** (sidebar) and choose the entity **Living Room Battery**. → Since the start, only its first value; no *became unavailable* (before this step, each of items 3 and 4 caused one).
6. **Rename:** clear the log. ⋮ next to **Office** → **Change device** → name `Workshop`, model unchanged → Submit. → The device is called **Workshop**, and its entities at once too (e.g. *Workshop Air Pressure*); their entity IDs stay `sensor.office_…`. The log stays empty.
7. **Delete:** clear the log. ⋮ next to **Haustür** → **Delete**. → The device and its entities are gone; the log stays empty. Then **Developer tools → Actions → MOBILE-ALERTS: Dump Raw API Response → Perform action**. → The response lists 4 devices, without `1200099803A1`, and the log has one line with the same 4.
8. **A model change still reloads:** **Add device** → **Enter a device ID** → `107EEEB46F02` → model **MA10300**. Then ⋮ next to it → **Change device** → model **MA10350** → Submit. → It has **Moisture** instead of Temperature T2. The Logbook of **Living Room Battery** now shows *became unavailable*, then its value again: the hub reloaded, as expected for a model change.
9. **Upgrade from 2.3.3 still works:** the [Upgrade test procedure](#upgrade-test-procedure) with `BASE=0996066`, as in Step 10 item 2 but without disabling Front Door. Compare with `--to-hub` → `No differences besides the move into the hub.`
10. **Downgrade (optional):** stop HA, `git restore --source=0996066 -- custom_components/mobile_alerts`, start. → **Settings → Repairs** shows **Mobile Alerts was downgraded**; the MOBILE-ALERTS entry shows **Migration error**; the YAML sensors work. Stop, `git restore -- custom_components/mobile_alerts`, start. → Everything works again: 2.3.3 didn't change the entry. (A real user restores the backup instead; the manual says so.)
11. **Read:** `docs/manual.md` (chapters *Adding devices*, *Changing and deleting devices*, *Upgrading to 3.0*, *Repair notices*), the v3.0.0 section of `CHANGELOG.md`, and the README. The release date in the changelog is today's; change it when you release.

### Step 11 review fixes — whole-integration review

A review of the whole integration found these; all fixed, each with an automated test that fails without its fix:

- **Change device, model:** the entities of the old model that the new one doesn't have are deleted (before: left as *no longer provided*). Only those: entities left over from older versions are not touched.
- **Change device, devices without a model** (added before 2.0, only a value type stored): the model is offered but not preset, so changing only the name no longer sets one. Automated test only; such devices can't be created with the current dialog.
- **Phone list in two dialogs:** a device added in the other dialog meanwhile can't be chosen (*This device is already configured*) and disappears from the list. If it is added while the model questions are open, only the others are added.
- **Second "Add integration" dialog:** shows *MOBILE-ALERTS is already being set up in another window …* instead of `already_in_progress`, in all languages.
- **Dump action:** reads the devices again and waits for the answer. Before, a second call within 10 s returned the previous readings. Within 20 s of the last request it returns that request's readings (rate limit).
- **Device added after a failed poll:** shows the values it was just read with; the other devices stay unavailable until the next good poll.
- **Unexpected errors** in the phone step and in Change device show *An unexpected error occurred* (or the form with the device's own model) instead of closing the dialog.
- **Deleted while being read:** a device deleted while its first read was running no longer gets that reading back.
- Unused code removed from `device.py`; the action's description in `services.yaml` updated; `reset-ha.sh` asks for `[1-3]` (there is no option 4).

Setup: `bash scripts/reset-ha.sh` (option 2), `bash scripts/start-ha.sh` with Mock API and poll interval **30**.

1. `python -m pytest tests` → all pass. New tests in `test_hub.py`, `test_config_flow.py`, `test_phone_flow.py`, `test_coordinator.py`, `test_service_dump_raw_response.py`.
2. **Two "Add integration" dialogs:** before the hub exists, open Add integration → **MOBILE-ALERTS** in two browser tabs. → The second shows *MOBILE-ALERTS is already being set up in another window. Finish or close that one first.* (German: *… wird bereits in einem anderen Fenster eingerichtet …*). Close it; in the first tab, add `090005AC99E3`, name `Living Room`.
3. **Model change deletes the old entities:** **Add device** → **Enter a device ID** → `107EEEB46F00` → model **MA10300**. ⋮ next to it → **Change device** → **MA10350** → Submit. → It has **Moisture**; **Settings → Entities**, search `107EEEB46F00`: no Temperature T2 entity. The log has `Deleting sensor.…_temperature_t2: device 107EEEB46F00 has no such value with model MA10350`.
4. **Phone list in two dialogs:** open **Add device** → **Choose from my phone ID** → `123456789012` in two tabs, up to the list. In tab 1 check only **Haustür** → Submit. In tab 2 check **Haustür** and **Garten Regen** → Submit. → *This device is already configured*, and Haustür is no longer in the list. Check only **Garten Regen** → Submit → it is added.
5. **Dump action:** **Developer tools → Actions → MOBILE-ALERTS: Dump Raw API Response → Perform action**; note a `measurement` `idx`. Perform again at once → the same `idx`, and the request log has no extra line. Wait 30 s and perform again → a higher `idx`.
6. **Device added after a failed poll (optional, timing):** `curl -X POST localhost:8888/control -d '{"mode": "http500"}'`, wait until Living Room shows unavailable (up to 30 s), then `{"mode": "ok"}` and **at once** Add device → `0B0005AC99E6`. → Its values show while Living Room is still unavailable; at the next poll Living Room is back. If the poll came first, everything is simply available: try again.
7. **Reset prompt:** `bash scripts/reset-ha.sh` asks `Choose option [1-3]`.

### Step 12 — Gateway packet decoder (3.1)

New module `custom_components/mobile_alerts/local/decoder.py`. It turns the 64-byte messages the gateway uploads into readings with the cloud's keys and units (`t1`, `h`, `r`, …), so local values will feed the same entities. **Nothing uses it yet** (the proxy comes in Step 14): Home Assistant behaves exactly as before, and no restart is needed for this step.

- **Decoded:** sensor types 01–12, 15 and 18. That covers every type in the API documentation except 17 (MA10870) and 20, whose layout nobody has documented. Their messages still give device ID, time and battery, with no values.
- **Rain:** 0.258 mm per flip, as the cloud counts (the library uses 0.25). The rain entity is a running total, so a different scale would look like a reset whenever local and cloud readings alternate.
- **Sensor errors:** the cloud's values 43530 (not connected) and 65295 (out of range). The entities already handle these.
- **Wind above 25.5 m/s:** speed and gust use the high bits as MMMMobileAlerts does. python-mobilealerts has the two bits the other way round.
- **MA10880 switch:** which key and how it was pressed. The key counters `kp1c`–`kp4c` are counted by the cloud and are not in the message.

1. `python -m pytest tests/test_gateway_decoder.py` → 95 passed. The full suite passes too.
2. **Decode a message by hand (optional):**

   ```bash
   .venv/bin/python -c "from custom_components.mobile_alerts.local.decoder import decode_block; p = decode_block(bytes.fromhex('D2618FBA911603A0000000B31BBE00C40A3000C40A301A0000000000000000000000000000000000000000000000000000000000000000000000000000000068')); print(p); print(p.to_reading().measurement)"
   ```

   → `device_id='03A0000000B3'`, received 2021-11-13 13:16:01 UTC, `{'ts': 1636809361, 't1': 19.6, 'h': 48.0}`.
3. Change one digit in the middle of the hex, for example `00C40A30` → `00C50A30`, and run it again. → `PacketError: wrong checksum`.

**Open until real gateway messages are available** (capture mode, Step 14):

- whether the local rain total equals the cloud's;
- which high bit belongs to wind speed and which to gust;
- the layout of type 17 (MA10870).

### MA10450 and MA10700 values

`device.py` gave both models a *Humidity 1* value (`h1`) that the cloud never sends. That entry was a leftover from an early version, when most models had `h1` until real data showed `h`.
- **MA10450:** indoor and outdoor temperature (outdoor sensor TX51-IT), cloud keys `t1`, `t2`.
- **MA10700:** a floating pool sensor plus a thermo-hygro sensor, cloud keys `t1`, `h`, `t2` (pool).

Both now match the cloud API documentation. When a device's values fit, both models are offered in the model question.

Setup: `bash scripts/reset-ha.sh` (option 2), `bash scripts/start-ha.sh` with Mock API, Home Assistant restarted.

1. `python -m pytest tests` → all pass.
2. Add the integration with `090005AC99E1` (any device). **Add device** → **Enter a device ID** → `107EEEB46F02`. → The model question offers **MA10300**, **MA10350** and **MA10700**. Choose **MA10700** → the device has Temperature T1, Temperature T2 (the pool) and Humidity, and no *Humidity 1*.
3. **Add device** → `180005AC99E7`. → The model question offers **MA10101**, **MA10450** and **MA10870**. Choose **MA10450** → Temperature T1 and Temperature T2 (outdoor), no *Humidity 1*.

### Step 13 — Find gateways and read their settings (3.1)

New module `custom_components/mobile_alerts/local/gateway.py`. It finds MOBILE-ALERTS gateways on the LAN over UDP (port 8003), reads their settings, and can change the proxy setting: write it, reboot the gateway, read it back. **Nothing in Home Assistant uses it yet** (the "Add gateway" dialog comes in Step 14): Home Assistant behaves exactly as before, and no restart is needed.

- **Writing:** only the proxy fields change. Everything else is copied byte for byte from what the gateway reported, as MMMMobileAlerts' gateway sketch does. Then the gateway reboots (about 10 s), and the module reads the settings back to check them. Setting the proxy and then the original again gives back the gateway's exact bytes.
- **Saved original:** python-mobilealerts and ha_mobilealerts leave the original proxy setting in unused bytes of the gateway. It is shown, and kept when writing.
- **`scripts/discover_gateways.py`** lists the gateways and their settings. **It is read-only:** it only sends "find" requests, never "set" or "reboot". It runs with plain `python3`, without Home Assistant.

1. `python -m pytest tests/test_gateway_config.py` → 35 passed. The full suite passes too.
2. **Mock gateways.** In terminal 1: `python3 tests/mock_gateway.py`. In terminal 2: `python3 scripts/discover_gateways.py --target 127.0.0.1 --port 18003`.
   → Two gateways:
   - `0A1B2C3D4E01`, `Proxy: off, 192.168.1.1:8080`;
   - `0A1B2C3D4E02` "Garage", `Proxy: on, 192.168.1.10:8080`, with `Saved original proxy … off, 192.168.1.1:8080`.

   Terminal 1 logs only `Command 1 for 000000000000` (find). Stop it with Ctrl-C.
3. **Your gateway (read-only).** `python3 scripts/discover_gateways.py`.
   → Your gateway with its ID, IP address, data server and proxy setting. Open the gateway's own web page (`http://<gateway IP>/`): the settings match, and nothing has changed.
   - If nothing answers, try `--target <gateway IP>`. If this machine has several networks, also try `--bind <its LAN IP>`.
   - The output contains your gateway's ID (its MAC address) and network settings: don't post it publicly. For the next step it's enough to tell me whether it answered (to the broadcast, to its IP, or both) and what the `Proxy:` and `Data server:` lines say.

---

## Test Device IDs (Mock API Only)

When using **Mock API** (Option 1), these test devices are available:

The mock server provides these test devices:

| Device ID      | Model   | Type                                | Test Case                        | App name (web viewer) |
| -------------- | ------- | ----------------------------------- | -------------------------------- | --------------------- |
| `090005AC99E1` | MA10100 | Thermometer                         | t1                               | Gewächshaus           |
| `090005AC99E2` | MA10300 | Thermo-Hygrometer                   | t1,t2,h                          | Küche                 |
| `090005AC99E3` | MA10230 | Room Climate Station                | Many keys + averages             | Wohnzimmer / Sofa     |
| `090005AC99E4` | MA10238 | Air Pressure Station                | t1, h, ap                        | Büro & Werkstatt      |
| `030005AC99E8` | MA10200 | Thermo-Hygrometer                   | **Ambiguous** - t1, h            | Schlafzimmer          |
| `0B0005AC99E6` | MA10660 | Anemometer                          | ws, wg, wd (direction 0-15)      | Dach Wind             |
| `180005AC99E7` | MA10870 | Voltage Monitor                     | **Ambiguous** - t2 = AC power    | Kühltruhe Strom       |
| `107EEEB46F00` | MA10300 | Thermo-Hygrometer with Cable Sensor | t2 = cable temp                  | Teich (Kabel)         |
| `107EEEB46F02` | MA10350 | Water Detector                      | **Ambiguous** - t2 = water level | Keller Wasser         |
| `150005AC99E5` | MA10650 | Wireless Rain Gauge                 | Rain sensors (r, rf, rr)         | Garten Regen          |
| `1200099803A1` | MA10800 | Window/Door Contact                 | Boolean sensor                   | Haustür               |
| `1200099803A2` | MA10880 | Wireless Switch                     | Key press events                 | Schalter Flur         |
| `0F0005AC99F1` | –       | Unsupported                         | Values no model has              | Neuer Sensor          |
| `0A0005AC99D0` | –       | Only in the web viewer              | No API data                      | Alte Station          |

### Important: MA10300 vs MA10350 Ambiguity

**MA10300** and **MA10350** have identical measurement keys: `{t1, t2, h}`

But `t2` means different things:

- **MA10300**: t2 = Cable temperature → Creates `MobileAlertsTemperatureSensor`
- **MA10350**: t2 = Water level → Creates `MobileAlertsWaterSensor`

**Test this by:**

1. Adding device `107EEEB46F00` (MA10300) - should show Temperature sensor for t2
2. Adding device `107EEEB46F02` (MA10350) - should show Water sensor for t2
   - **First time?** You'll be asked which model you have (both options match the data)
   - **Select MA10350** → Water sensor is created ✅

---

## File Structure

```
tests/
├── mock_api_server.py         # Mock API server (provides fake device data)
└── default_configuration.yaml # Default test configuration for HA


scripts/
├── start-ha.sh                # Start Home Assistant with mock server
├── stop-services.sh           # Stop all services
├── reset-ha.sh                # Reset HA to clean state (interactive)
├── setup.sh                   # Initial project setup
└── Manual Testing Scripts.md  # This file
```

---

## How the Mock API Server Works

### Test Data

The mock server simulates real MOBILE-ALERTS devices:

```python
TEST_DEVICES = {
    "107EEEB46F02": {
        "name": "MA10350 - Water Detector",
        "model": "MA10350",
        "measurement": {
            "t1": 22.1,      # Temperature
            "t2": 1,         # Water detected (0=no, 1=yes)
            "h": 38.5,       # Humidity
        }
    }
}
```

### API Endpoints

The mock server provides these endpoints:

| Endpoint                          | Method | Purpose                      |
| --------------------------------- | ------ | ---------------------------- |
| `/api/pv1/device/lastmeasurement` | POST   | Fetch device data (main API) |
| `/api/pv1/device/register`        | POST   | Register a device            |
| `/health`                         | GET    | Health check                 |

### Health Check

Verify the mock server is running:

```bash
curl http://localhost:8888/health
```

Response:

```json
{
  "status": "healthy",
  "devices": ["090005AC99E1", "090005AC99E2", ...],
  "device_count": 7
}
```

---

## Troubleshooting

### Port Already in Use

**Problem:** `Address already in use`

**Solution:**

```bash
# Kill existing processes
bash scripts/stop-ha.sh

# Or manually specify different ports
export MOCK_API_PORT=9999
bash scripts/start-ha.sh
```

### Home Assistant Not Starting

**Problem:** Stuck on "Waiting for Home Assistant to start"

**Solution:**

1. Check if port 8123 is in use: `lsof -i :8123`
2. Kill existing process: `bash tests/stop-test-server.sh`
3. Check Home Assistant logs: `~/.homeassistant/home-assistant.log`

### Device Not Found

**Problem:** "Device not found" error when adding device

**Solution:**

1. Make sure you're using a valid test Device ID (see table above)
2. Check mock server is running: `curl http://localhost:8888/health`
3. Verify Device ID in logs: `docker logs <container>`

### API Connection Failed

**Problem:** Home Assistant can't connect to API

**Solution:**

1. Verify environment variable is set:

   ```bash
   echo $MOBILE_ALERTS_API_URL
   # Should output: http://localhost:8888/api/pv1/device/lastmeasurement
   ```

2. Test API manually:
   ```bash
   curl -X POST http://localhost:8888/api/pv1/device/lastmeasurement \
     -H "Content-Type: application/json" \
     -d '{"deviceids":"107EEEB46F02"}'
   ```

---

## Testing Specific Features

### Test 1: Device Detection

**Goal:** Verify automatic device model detection

1. Add `090005AC99E1` (MA10100 - only t1)

   - ✅ Should be detected as MA10100
   - ✅ Creates Temperature sensor for t1

2. Add `090005AC99E3` (MA10230 - t1, h, h3havg, h24havg, h7davg, h30davg)
   - ✅ Should be detected as MA10230
   - ✅ Creates sensors for all keys

### Test 2: Ambiguous Device Detection

**Goal:** Verify disambiguation dialog for MA10300 vs MA10350

1. Add `107EEEB46F00` (MA10300)

   - ✅ Should be detected automatically (no dialog)
   - ✅ t2 creates Temperature sensor

2. Add `107EEEB46F02` (MA10350)
   - ⚠️ May show dialog asking "Which device is this?"
   - ✅ Select "MA10350"
   - ✅ t2 creates Water sensor

### Test 3: Boolean Sensors

**Goal:** Verify window/door contact sensor (MA10800)

1. Add `1200099803A1` (MA10800)
   - ✅ Should be detected as MA10800
   - ✅ Creates Binary Sensor (Contact) for `w` key
   - ✅ Shows as "Open/Closed" in UI

### Test 4: Rain Gauge with Total Counters

**Goal:** Verify rain gauge sensors and understand total counters

1. Add `150005AC99E5` (MA10650 - Rain Gauge)
   - ✅ Should be detected as MA10650
   - ✅ Creates three sensors:
     - `sensor.rain_temperature_t1` - Temperature (4.1°C)
     - `sensor.rain_rain_quantity_total` - **Total rainfall in mm (never resets)**
     - `sensor.rain_rain_counter_total` - **Total flip count (never resets)**

2. Understand the data:
   - `r` = 254.646 mm (Total since device was installed)
   - `rf` = 987 (Total flips since device was installed, 1 flip = 0.258 mm)
   - `rr` = 0.258 (Rain rate in current interval - may vary)

3. **Important:** These are cumulative totals that never reset!
   - To measure rainfall per hour/day/month/year, use **Utility Meter** (see README)
   - Utility Meter will automatically calculate differences from these total values

### Test 5: Sensor Type Override

**Goal:** Verify MA10350 uses WaterSensor for t2 (not TemperatureSensor)

1. Compare sensors:
   - MA10300 `t2`: Shows as "Cable Temperature" (°C)
   - MA10350 `t2`: Shows as "Water" (0/1 or on/off)

### Step 14a — "Add gateway": the gateway sends to Home Assistant (3.1)

New: **Add gateway** on the MOBILE-ALERTS hub. Home Assistant becomes the gateway's HTTP proxy. Every upload of the gateway reaches Home Assistant first (a real gateway passes each sensor message on within seconds), which updates the entities at once and passes the data on to the MOBILE-ALERTS cloud. The cloud's answer goes back to the gateway.

- **No answer from the cloud, no confirmation:** the gateway keeps the data and sends it again with its next upload. Home Assistant uses the values the first time; a message sent again has the same time and is skipped.
- **Forwarding** goes only to the data server in the gateway's settings (`www.data199.com`), with the gateway's own headers, and through the gateway's original HTTP proxy if it had one. Uploads of gateways not added are refused (HTTP 403).
- **The dialog checks the connection:** after its restart the gateway sends a short boot-up message through Home Assistant. Only then is it added. Without that message the original setting is written back.
- **Original setting:** kept in Home Assistant and in the gateway (as python-mobilealerts does). Removing the gateway writes it back.
- **Values:** the newest reading wins, from the gateway or from the cloud. Cloud polling goes on (the option to turn it off comes in 14b).
- **Not yet:** removing a gateway while MOBILE-ALERTS is disabled (Step 15).

Setup: `bash scripts/start-ha.sh` with **Mock API**. It now also sets `MOBILE_ALERTS_GATEWAY_UDP_PORT=18003` and `MOBILE_ALERTS_GATEWAY_FORWARD_URL`, so Home Assistant talks to the mock gateways and forwards to the mock cloud. The hub must have device `090005AC99E2` (add it if not). Restart Home Assistant.

1. `python -m pytest tests` → all pass. New: `test_gateway_proxy.py`, `test_gateway_hub.py`; more tests in `test_coordinator.py`, `test_gateway_config.py`, `test_mock_api_server.py`, `test_translations.py`.
2. **Mock gateways.** In terminal 2: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30`. (`0.0.0.0` so the search reaches it. A mock gateway uploads only after Home Assistant has set its proxy; the Garage's starting proxy 192.168.1.10 is a stand-in and gets nothing.)
3. **Add the gateway.** MOBILE-ALERTS → **Add gateway** → **Search the network**.
   → A list with `MOBILEALERTS-Gateway · 803D4E01 · <address>` and `Garage · 803D4E02 · <address>`. (If the search finds nothing, the dialog says so and asks for the address: enter `127.0.0.1`.)
   Choose `803D4E01`. → **Gateway settings**:
   - *Its proxy setting now: off, 192.168.1.1:8080*, *Given back when you remove the gateway: off, 192.168.1.1:8080*;
   - address = this machine's LAN address, port **8099**, **Pass the data on to the MOBILE-ALERTS cloud** on.

   Submit. → *Setting up the gateway …* for about 10 s (the mock's restart), then the gateway is added as **Gateway 803D4E01**.
   - Terminal 2: `Command 2`, `Command 4`, `Command 5`, then `0A1B2C3D4E01: upload 00, 15 bytes to <address>:8099: HTTP 200`.
   - `curl -s localhost:8888/requests | python3 -m json.tool | grep -A8 gateway_uploads` → the boot-up message, `"identify": "803D4E01:0A1B2C3D4E01:00"`, `"user_agent": null`.
   - `python3 scripts/discover_gateways.py --target 127.0.0.1 --port 18003` → `0A1B2C3D4E01` has `Proxy: on, <address>:8099` and `Saved original proxy … off, 192.168.1.1:8080`.
4. **Values from the gateway.** Within 30 s terminal 2 shows `upload C0, 64 bytes … HTTP 200`. → `090005AC99E2` shows **Humidity 50.0 %**, Temperature T2 = Temperature T1 − 5 (the mock gateway's values; the mock cloud has other ones), and **Last seen** a few seconds ago, without waiting for a poll. Entity IDs unchanged.
5. **Cloud down.** `curl -X POST localhost:8888/control -d '{"gateway": "http500"}'`. → The next upload: `HTTP 500 (not confirmed)`; the entities still update. Then the same 64 bytes again every 2 seconds, as a real gateway does (since Step 15f), and with the next message `128 bytes` (the old message sent again with the new one). The Home Assistant log has one warning, *The data server answered gateway 0A1B2C3D4E01 with HTTP 500 …*. Then `{"gateway": "ok"}` → the next upload is confirmed, the log says *… works again*, and the uploads after it are 64 bytes again.
6. **Forwarding off.** **Add gateway** → `Garage`. → *Its proxy setting now: on, 192.168.1.10:8080*, *Given back …: off, 192.168.1.1:8080* (the original another tool left in the gateway). Turn forwarding off → Submit → *Stop passing the data on to the cloud?* → Submit → added as **Garage (803D4E02)**. Its uploads are confirmed (`HTTP 200`) but don't appear in `/requests` → `gateway_uploads`.
7. **Port in use.** **Add gateway** → **Enter its IP address** → `127.0.0.1`. → *This gateway is already added.* (The first gateway answers first; expected with two mock gateways on one address.) Instead remove **Garage** (⋮ → Delete), **Add gateway** → `Garage`, port **8888** (the mock cloud's) → Submit. → *This port is in use …*; terminal 2 shows no `Command 4`. Close the dialog.
8. **Remove the gateway.** Gateway 803D4E01 → ⋮ → **Delete**. → Terminal 2: `Command 2`, `4`, `5`, `2`. The log: *Gateway 0A1B2C3D4E01 has its original proxy setting back (off, 192.168.1.1:8080)*. The discover script shows `Proxy: off, 192.168.1.1:8080` and no saved original. Its next uploads: `proxy off, data would go to the cloud`.

**With your gateway (optional).** Restart with `bash scripts/start-ha.sh` → **Real MOBILE-ALERTS API** (no test variables: UDP port 8003, forwarding to the real cloud). Stop the mock gateways first.

9. **Add gateway** → **Search the network**. If it finds nothing (a gateway in another network than Home Assistant never answers the search: broadcasts don't pass routers), the dialog asks for the address: enter the gateway's IP. Or choose **Enter its IP address** right away. Check that **Home Assistant's address** is the Pi's LAN address; port 8099; forwarding on. Submit. → Up to a minute, then the gateway is added.
   - Error *The gateway took the setting but sent nothing to Home Assistant*: TCP port 8099 is blocked on the Pi (firewall). The gateway has its original setting again.
   - Error *No gateway answered at …, UDP port 8003*: Home Assistant's host can't reach the gateway there. Run `python3 scripts/discover_gateways.py --target <gateway IP>` **on the same host as Home Assistant**: if that finds nothing either, the router or a firewall between the two networks doesn't pass UDP port 8003. For the next steps the way back matters too: the gateway must reach Home Assistant's address on TCP port 8099 through the router (the dialog checks that and otherwise shows *sent nothing to Home Assistant*).
   - Error *No gateway answered at …, UDP port 18003*: Home Assistant still runs with the mock settings. Home Assistant's own restart keeps them; stop it and start it with `bash scripts/start-ha.sh` → **Real MOBILE-ALERTS API**. Check with `tr '\0' '\n' < /proc/$(cat /tmp/ha_server.pid)/environ | grep MOBILE_ALERTS`: nothing about `GATEWAY_UDP_PORT` may be listed. The text must say UDP port **8003**.
10. Within a few minutes (at once if a sensor reports an event, e.g. a door contact opens), your sensors' **Last seen** jumps, and the MOBILE-ALERTS app still shows new values. To capture the cloud's answer, see Step 14b, step 10.
11. **Resend with real hardware (optional, D1).** Stop Home Assistant, start it with `MOBILE_ALERTS_GATEWAY_FORWARD_URL=http://127.0.0.1:9/gateway/put` in front of `bash scripts/start-ha.sh` (port 9: nobody listens). → Uploads get no confirmation: the log warns once *Couldn't pass the data of gateway …*, the gateway's green LED blinks constantly, and the app gets no new values. After 15–20 minutes, restart normally. → The next upload in the log (*code C0, N bytes*) is bigger than usual (the kept messages), the LED stops blinking, and the app fills the gap. Tell me N and roughly how long the LED blinked.
12. **Remove** the gateway (⋮ → Delete). → The discover script shows your original setting again (`Proxy: off, …`), and the app keeps updating.

### Step 14b — "Poll the cloud" option, capture mode (3.1)

New:

- **Option *Poll the MOBILE-ALERTS cloud*** (MOBILE-ALERTS → ⚙ **Configure**), on by default.
  - **Off:** Home Assistant reads the cloud only when it starts and when you add a device. After that only the gateways update the values.
  - **Availability with polling off:** a device goes unavailable when its newest reading is older than 6 transmit periods of its sensor type. That's 42 min for most sensors, 21 min for MA10320/MA10250 (type 09/0E), 60 min for MA10230 (type 12). Contacts, buttons and the rain sensor never go unavailable: contacts and buttons send only on events, and your rain sensor's messages while dry came days apart. The periods come from python-mobilealerts; for the types your gateway sent (02, 03, 07, 09, 0B, 12, 18) they're measured from its uploads.
  - **Needs a gateway:** you can turn polling off only once a gateway is added. While no gateway runs (removed, or its port taken), the cloud is polled anyway.
  - **Applies at once:** no reload. Turning polling back on reads the cloud right away.
- **Starting without the cloud:** with a gateway, a failed cloud read at start no longer stops MOBILE-ALERTS. Before, it showed *Retrying setup*, and the gateway's data was refused meanwhile. Now the entities wait for the gateway's next upload or the next poll. Without gateways nothing changes.
- **Capture:** with debug logging on, every gateway upload is one log line *Upload {…}* (logger `custom_components.mobile_alerts.capture`). The line holds the gateway's headers and data and the answer it got. It replaces the debug line *Data server answered gateway …*.
  - `scripts/anonymise_capture.py` turns a log into test data. It invents new IDs for the gateway and the sensors; the sensor type stays.
  - The cloud's readings in the same log follow, each once, with the same invented IDs: only sensors the gateway heard.
  - It writes nothing if a real ID would be left.
- **Local answer:** your gateway's capture showed that the real cloud answers exactly like python-mobilealerts' local answer, so Home Assistant answers that way.

Setup:
- Start with `bash scripts/start-ha.sh` → **Mock API**, poll interval 30 s.
- Run the mock gateways in terminal 2: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30`.
- The hub needs devices `090005AC99E2` (the mock gateway sends it) and `090005AC99E3` (it doesn't).
- Restart Home Assistant.
- Newest mock API requests: `curl -s localhost:8888/requests | python3 -m json.tool | grep '"time"' | tail -2`.

1. `python -m pytest tests` → all pass.
   - New: `test_anonymise_capture.py`.
   - New: `test_gateway_capture.py`, with real uploads of your gateway (`tests/fixtures/gateway_capture.jsonl`, anonymised: invented IDs, real values). It checks the decoded values, the transmit periods and the cloud's answers, compares the decoded values with the cloud's readings of the same messages (7 sensor types) and the rain gauge's counter with the cloud's, and sends the uploads through the proxy into a hub.
   - More tests in `test_coordinator.py`, `test_gateway_hub.py`, `test_gateway_proxy.py`, `test_translations.py`.
2. **Off needs a gateway.** Do this before adding a gateway: MOBILE-ALERTS → ⚙ **Configure** → turn off **Poll the MOBILE-ALERTS cloud** → Submit. → *Add a gateway first (Add gateway) …*. Close the dialog.
3. **Add gateway** `803D4E01`, as in Step 14a, step 3.
4. **Polling off.** ⚙ **Configure** → off → Submit.
   - The log says *Not reading the cloud at every update any more: the gateways update the readings*.
   - The newest request time in the mock API stops advancing (check after a minute or two).
   - `090005AC99E2` still updates every 30 s from the mock gateway: **Humidity 50.0 %**, Last seen a few seconds ago.
   - `090005AC99E3` keeps its values. After 21 minutes it shows unavailable (optional).
   - ⚙ **Configure** again: the switch is off. Close.
5. **Restart with polling off.** Restart Home Assistant. → One request at the start, then no more. `090005AC99E3` has values from that request.
6. **Gateway removed → polled anyway.** Gateway 803D4E01 → ⋮ → **Delete**.
   - The log warns: *Reading the cloud at every update again, although that's turned off: no gateway is running*.
   - There's a request right away, and then one every 30 s.
   - ⚙ **Configure** still shows the switch off.

   Add the gateway again. → *Not reading the cloud …* again, and the requests stop.
7. **Polling on.** ⚙ **Configure** → on → Submit. → The log says *Reading the cloud at every update again*, and there's a request right away.
8. **Start without the cloud.** Run `curl -X POST localhost:8888/control -d '{"mode": "http500"}'`, then restart Home Assistant.
   - MOBILE-ALERTS is loaded, not *Retrying setup*. The log has *Error fetching MobileAlertsCoordinator data*.
   - `090005AC99E2`'s entities are unavailable until the mock gateway's next upload (at most 30 s), then show values.
   - `090005AC99E3` stays unavailable.
   - Run `curl -X POST localhost:8888/control -d '{"mode": "ok"}'`. → `090005AC99E3` is back with the next poll.
9. **Capture.** Debug logging is on in the test configuration.
   1. After two or three uploads, run `python3 scripts/anonymise_capture.py config/home-assistant.log -o /tmp/capture.jsonl`. The summary should look like this:
      - *N uploads from 1 gateway(s), by code: 00 …, C0 …*
      - *1 sensors, types: 09*
      - *Answers: data_server HTTP 200 x…*
      - *M cloud readings of sensors the gateway heard, 1 sensor(s) it didn't hear left out* (`090005AC99E3`)
   2. Run `grep -c "0A1B2C3D4E01\|090005AC99E2" /tmp/capture.jsonl`. → `0`: the file has `00CAFE000001` and `09CAFE000001` instead.

**With your gateway**, once it reaches Home Assistant (Step 14a, step 9):

10. **Capture for me.**
    1. Get a log with captured uploads:
       - **Test Home Assistant:** `config/home-assistant.log` has them already; wait for 2–3 uploads (up to 20 minutes).
       - **Another Home Assistant:** MOBILE-ALERTS → ⋮ **Enable debug logging**, wait for 2–3 uploads, then ⋮ **Disable debug logging**. The browser downloads the log.
    2. Run `python3 scripts/anonymise_capture.py <log> -o capture.jsonl` and look at the summary.
    3. Send me **capture.jsonl, never the log**. From it I add real packets and the cloud's readings as test data.
11. **Polling off with your gateway (optional).** Values keep arriving every few minutes. Sensors the gateway doesn't hear go unavailable after 42 minutes (most types).

### Step 15a — A removed gateway gets its setting back, whatever happens (3.1)

New:
- **The gateway list:** Home Assistant keeps a list of the gateways it pointed at itself (`config/.storage/mobile_alerts.gateways`) until each has its original setting back. It also notes the address each gateway's data last came from. So a gateway is also restored when:
  - it was deleted while MOBILE-ALERTS was disabled: when MOBILE-ALERTS is enabled again, or deleted;
  - Home Assistant stopped before the restore was done: at the next start.
- **The gateway doesn't answer:**
  - A repair notice appears: *Gateway 80… still sends its data to Home Assistant*.
  - Its data still goes on to the cloud while Home Assistant runs, but not into the entities. That's also true if forwarding was off: with its original setting the data goes to the cloud anyway.
  - Home Assistant tries again every 10 minutes, and right away when the gateway's data comes from a new address (DHCP).
  - Addresses tried: the stored one, then where its data last came from, then a search.
  - The notice goes away once the gateway has its setting back.
- **Port taken:** a repair notice *Gateway 80… can't send its data to Home Assistant*. Its data then reaches neither Home Assistant nor the cloud. The notice goes away after a reload with the port free, or when the gateway is deleted.
- **Adding a gateway again** stops its pending restore.

Setup:
- Start with `bash scripts/start-ha.sh` → **Mock API**, poll interval 30 s.
- Run the mock gateways in terminal 2: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30 --deaf-file /tmp/gw-deaf`. While `/tmp/gw-deaf` exists, the mock gateways ignore all UDP requests, as a gateway that can't be reached would, but keep uploading.
- The hub needs device `090005AC99E2` and gateway **803D4E01**. Add the gateway as in Step 14a, step 3, if it isn't there.
- Restart Home Assistant.

1. `python -m pytest tests` → all pass.
   - New: the section *Restore whatever happens* in `test_gateway_hub.py`.
   - New: `test_gateway_repair_notices` in `test_translations.py`, and `test_mock_deaf_while_file_exists` (the mock's `--deaf-file`) in `test_gateway_config.py`.
2. **The list.** Wait for an upload (terminal 2, at most 30 s), then run `python3 -m json.tool config/.storage/mobile_alerts.gateways`. → `0A1B2C3D4E01` with its settings, and `"address"`: the address its data came from.
3. **The gateway doesn't answer.** Run `touch /tmp/gw-deaf`, then delete gateway 803D4E01 (⋮ → **Delete**).
   - Within 20 seconds, the log says *Couldn't give gateway 0A1B2C3D4E01 its original proxy setting (off, 192.168.1.1:8080) back: …*.
   - **Settings → Repairs** shows *Gateway 803D4E01 still sends its data to Home Assistant*.
   - Terminal 2 keeps showing uploads with `HTTP 200`, and they appear in `curl -s localhost:8888/requests | python3 -m json.tool | grep -A3 gateway_uploads`.
4. **Tried again.** Run `rm /tmp/gw-deaf`. Within 10 minutes:
   - The log says *Gateway 0A1B2C3D4E01 has its original proxy setting back (off, 192.168.1.1:8080)* and *… is restored after all*.
   - The repair notice is gone.
   - Terminal 2 shows `Command 4` and `Command 5` (set, restart), and no more uploads.
   - The list from step 2 no longer has the gateway.
5. **Deleted while disabled.** Add the gateway again. MOBILE-ALERTS → ⋮ → **Disable**. If the gateway is still listed under it, delete it; if Home Assistant doesn't let you, skip this step.
   - Terminal 2 shows no `Command 4`.
   - MOBILE-ALERTS → **Enable**. → The log says *has its original proxy setting back*.
6. **Home Assistant stopped first.** Add the gateway again. Run `touch /tmp/gw-deaf`, delete the gateway, and stop Home Assistant right after the *Couldn't give gateway …* line. Run `rm /tmp/gw-deaf` and start Home Assistant. → Shortly after the start, the log says *has its original proxy setting back*.
7. **Port taken.** Add the gateway again (port 8099). In terminal 3, run `python3 -m http.server 8099`, then restart Home Assistant.
   - **Settings → Repairs** shows *Gateway 803D4E01 can't send its data to Home Assistant*, with port 8099 and the error.
   - Terminal 2 shows its uploads failing.
   - Stop the server in terminal 3 (Ctrl+C), then MOBILE-ALERTS → ⋮ → **Reload**. → The notice is gone, and the uploads show `HTTP 200` again.
8. **Added again.** Run `touch /tmp/gw-deaf`, delete the gateway, and wait for the repair notice. Run `rm /tmp/gw-deaf` and add the gateway again right away.
   - The notice is gone.
   - After 10 minutes, the gateway still uploads (terminal 2), and there's no `Command 4`.

**With your gateway (optional):**

9. **Not reachable when deleted.** Unplug the gateway's network cable, then delete it in Home Assistant. → The repair notice appears. Plug the cable back in. → Within 10 minutes the notice is gone, and the gateway's web page shows *Use Proxy: No*. Add it again afterwards if you want to keep testing.

### Step 15b — Add device: choose from what the gateways hear (3.1)

New:
- **Add device** on a hub with a gateway has a third entry: *Choose from what my gateways hear*. It's offered only while MOBILE-ALERTS runs with a gateway. The first dialog (adding the integration) never offers it: there's no gateway yet.
- The list holds every sensor the gateways heard since MOBILE-ALERTS was last started that isn't set up yet: ID · model · up to 4 values · time, newest first. **Nothing is preselected**: the gateways hear the neighbours' sensors too.
- The model comes from the sensor type (the ID's first two characters). A type 09 sensor is an MA10300, never an MA10350 or MA10700. For type 03 there are three possible models, so you're asked.
- Sensors whose values the gateway can't read (type 17) are named below the list and not offered.
- The sensor's message gives the first values: no cloud request. It stays available even if the cloud doesn't know it.

Setup:
- Start with `bash scripts/start-ha.sh` → **Mock API**, poll interval 30 s.
- Run the mock gateways in terminal 2 with neighbours: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30 --neighbours`. Each upload then also has messages of `09CAFE00AA01` (type 09, 23.5 °C), `02CAFE00AA02` (type 02, about 8 °C) and `17CAFE00AA03` (type 17). The mock API knows none of them.
- The hub needs device `090005AC99E2` and gateway **803D4E01** (Step 14a, step 3).
- Restart Home Assistant, then wait for an upload in terminal 2 (at most 30 s).

1. `python -m pytest tests` → all pass.
   - New in `test_gateway_hub.py`: *Add device: choose from what the gateways hear*, `test_heard_values`, `test_heard_sensors_*`, `test_route_reports_all_heard`, `test_mock_neighbours`.
   - New: `test_models_for_sensor_type` (`test_device_model_detection.py`) and `test_models_from_messages` (`test_gateway_capture.py`, your real data).
2. **The menu.** MOBILE-ALERTS → **Add device**. → Three entries, the last one *Choose from what my gateways hear*.
3. **The list.** Choose it.
   - Listed: `09CAFE00AA01 · MA10300 · 23.5 °C, 18 °C, 61 % · <time>` and `02CAFE00AA02 · MA10100 · 8.x °C · <time>`.
   - Not listed: `090005AC99E2` (already set up).
   - Below the list: *Not offered … 17CAFE00AA03*.
   - Nothing is checked.
4. **Nothing chosen.** Submit without checking anything. → *Choose at least one device.*
5. **Add one.** Check `09CAFE00AA01` and submit.
   - A device *Wireless Thermo-Hygrometer with Cable Sensor* is added with Temperature 23.5 °C.
   - `curl -s localhost:8888/requests | python3 -m json.tool | grep -c 09CAFE00AA01` → the next polls ask for it, but the mock API doesn't know it. Its entities stay available and update with each upload (terminal 2).
6. **Add the other.** **Add device** → *Choose from what my gateways hear* → only `02CAFE00AA02` is left. Add it. → *Wireless Thermometer*, about 8 °C.
7. **Nothing new.** **Add device** → *Choose from what my gateways hear*. → The dialog ends: *Your gateways haven't heard a sensor that isn't set up yet …*, naming `17CAFE00AA03`.
8. **Without a gateway.** Delete gateway 803D4E01, wait until the log says it has its setting back, then **Add device**. → Only two entries.
**With your gateway (optional):**

9. **Your neighbours.** **Add device** → *Choose from what my gateways hear*. → The sensors around you that aren't set up, with values you can compare with their displays. Your own sensors are not listed (all set up). Close the dialog without adding anything.

### Step 15c — The gateway as a device, diagnostics, network warning (3.1)

New:
- **Each gateway is a device** (model MA10000) under MOBILE-ALERTS, with three diagnostic sensors:
  - *Last upload*: when its last upload came.
  - *Data server*: *Takes the data*, *Not reached or error* (the gateway keeps its data and sends it again), or *Not passed on* (forwarding off). Unknown until the first upload.
  - *Sensors heard (last hour)*: all sensors it heard, also the neighbours'.
  - Its **Visit** link opens the gateway's own web page (status, firmware).
  - Deleting the gateway removes its device.
- **Diagnostics download** (MOBILE-ALERTS → ⋮ → **Download diagnostics**): options, devices with their models, gateways with their settings and status, the latest readings, the gateway list (counts). Left out: gateway IDs, IP addresses, device IDs (only the type stays: `09-1`) and names.
- **Network warning in "Add gateway":** if Home Assistant's address isn't in the gateway's network (its own address and netmask), the settings step warns once. Submitting again uses the address anyway (gateways behind a router, like yours).

Setup:
- Start with `bash scripts/start-ha.sh` → **Mock API**, poll interval 30 s.
- Run the mock gateways in terminal 2: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 30 --neighbours`.
- The hub needs device `090005AC99E2` and gateway **803D4E01** (Step 14a, step 3).
- Restart Home Assistant.

1. `python -m pytest tests` → all pass.
   - New in `test_gateway_hub.py`: *The gateway's device, diagnostics*, `test_other_network_warned_once`, `test_outside_gateway_network`.
   - New: `test_gateway_entity_names` in `test_translations.py`.
2. **The device.** Settings → Devices & services → MOBILE-ALERTS → device **Gateway 803D4E01**.
   - Model *MA10000*, serial number *803D4E01*.
   - Diagnostic: *Last upload* within the last 30 seconds, *Data server: Takes the data*, *Sensors heard (last hour): 4* (`090005AC99E2` and the three neighbours).
3. **Cloud failing.** `curl -s -X POST localhost:8888/control -d '{"gateway": "http500"}'`, wait for an upload. → *Data server: Not reached or error*. `curl -s -X POST localhost:8888/control -d '{"gateway": "ok"}'` → back to *Takes the data* with the next upload.
4. **Diagnostics.** MOBILE-ALERTS → ⋮ → **Download diagnostics**. Open the file:
   - `gateways`: `"gateway": "gateway-1"`, `host` and `proxy_host` `**REDACTED**`, `data_server: "ok"`, `sensors_heard_last_hour`.
   - `devices` and `readings` use `09-1` etc.
   - Search the file for `0A1B2C3D4E01`, `803D4E01`, `090005AC99E2` and `192.168`. → None of them is in it.
5. **Network warning.** Delete the gateway and wait until the log says it has its setting back. **Add gateway** → **Search the network** → `803D4E01`. The mock gateway's own address is `192.168.1.50`, netmask `255.255.255.0`.
   - Change the address to `10.0.0.1` and submit. → The step shows again: *Home Assistant's address isn't in the gateway's network (192.168.1.0/24) …*
   - Put this machine's address back and submit. → If that address is in 192.168.1.0/24, the gateway is set up. If not, the warning shows once more (a different address); submit again → set up as before.
6. **Deleted.** Delete the gateway again. → Its device is gone from the device list.

**With your gateway (optional):**

7. **Your device.** Its *Data server* shows *Takes the data*, *Sensors heard* your sensors plus the neighbours'. **Visit** opens its web page.
8. **The warning.** Your gateway is in another network than Home Assistant, so adding it again would show the warning once. You don't need to re-add it for this.

### Step 15d — Manual v3, CHANGELOG, version 3.1.0 (3.1)

New:
- **User manual v3** (`docs/manual.md`):
  - a chapter **Local gateway mode**: requirements (ports, Docker), adding a gateway and its errors, what changes on the gateway, polling the cloud, gateways in another network, when Home Assistant isn't running, removing a gateway (with the one known limit), capturing uploads;
  - **Choose from what your gateways hear** under *Adding devices*;
  - the gateway's entities, two new repair notices, **Diagnostics**, and a note on gateways under *Removing the integration*.
- **CHANGELOG** v3.1.0 (dated 2026-12-06: change it at release).
- **Version 3.1.0** in `manifest.json`.
- **README**: local gateway mode in the intro, the quick start and the manual's contents.
- No other code change. The manifest's `iot_class` stays `cloud_polling`: the cloud is still the default and the only source without a gateway.

Setup: restart Home Assistant (the version number changed).

1. `python -m pytest tests` → all pass (no new tests).
2. **Version.** MOBILE-ALERTS → ⋮ → **Download diagnostics**. → `"version": "3.1.0"` under `integration_manifest`.
3. **Read** `docs/manual.md` → **Local gateway mode**, best on GitHub after you push (the links work there).
   - Does it match what you saw with your gateway: the dialog, the ports, the removal?
   - **Gateways in another network** describes a second router in general terms, without your network.
   - The links in the table of contents, in the README and in the CHANGELOG lead to the right sections.
4. **Read** the CHANGELOG entry 3.1.0 and the README. Anything missing or wrong?

### Step 15e — Damaged gateway data, sensors not set up (3.1)

Why: after your gateway couldn't reach Home Assistant for 33 minutes, it sent 64 damaged messages (bits cleared: wrong checksums, times 15 days back). Home Assistant skipped them silently, so you only saw values stop. And sensors the gateway heard but that weren't set up showed nowhere except in **Add device**.

New:
- **Damaged data:** Home Assistant counts each gateway's damaged messages: a wrong checksum, or a time more than a day back or more than 5 minutes ahead (that also catches damaged messages whose checksum fits by chance).
  - From 5 damaged among the last 10: a warning in the log and the repair notice *Gateway … sends damaged data*. A further damaged upload doesn't warn again.
  - After 10 valid messages in a row: the notice goes away; the log says *sends valid data again* (info).
  - Diagnostics per gateway: `damaged_messages`, `sends_damaged_data`.
- **Sensors not set up (last hour)**, a fourth diagnostic sensor on the gateway's device: heard in the last hour, neither in the hub nor in YAML.
- Mock gateway **`--damaged-file PATH`**: while the file exists, its messages are damaged the way yours were.
- Manual: the new sensor, the notice, and *When Home Assistant isn't running* with what your outage tests showed.

Setup:
- Start with `bash scripts/start-ha.sh` → **Mock API**, poll interval 30 s.
- Terminal 2: `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 10 --neighbours --damaged-file /tmp/damaged`. Each upload has 4 messages: `090005AC99E2` and three neighbours.
- The hub needs device `090005AC99E2` and gateway **803D4E01** (Step 14a, step 3).
- Restart Home Assistant.

1. `python -m pytest tests` → all pass.
   - New in `test_gateway_hub.py`: `test_route_checks_messages`, `test_gateway_status_damaged`, `test_mock_damaged_block`, `test_damaged_data_notice`, `test_damaged_data_notice_gone_with_gateway`, `test_sensors_not_set_up`.
2. **Sensors not set up.** Device **Gateway 803D4E01** → *Sensors heard (last hour)*: 4, *Sensors not set up (last hour)*: 3 (the neighbours).
3. **Damaged.** `touch /tmp/damaged`. The mock logs *Damaged messages*. After two uploads (8 damaged messages):
   - **Settings → Repairs**: *Gateway 803D4E01 sends damaged data*.
   - The log has one warning *Gateway 0A1B2C3D4E01 sends damaged data*, also after further uploads.
   - The values and *Last Seen* of `090005AC99E2` don't change.
4. **Valid again.** `rm /tmp/damaged`. After three uploads (12 valid messages): the notice is gone, the log says *sends valid data again*, and the values update again.
5. **Diagnostics.** MOBILE-ALERTS → ⋮ → **Download diagnostics** → under `gateways`: `damaged_messages` (8 or more), `sends_damaged_data: false`.
6. **Gone with the gateway.** `touch /tmp/damaged`, wait for the notice, then delete the gateway. → The notice is gone. (`rm /tmp/damaged` afterwards.)

**With your gateway (optional):**

7. Its device shows *Sensors not set up (last hour)*: 5 or 6, your sensors you didn't check in the phone list (the rain gauge only when it sent within the hour).

### Step 15f — The gateway resends while the cloud fails (3.1)

Why: your cloud outage test (`block_data_server.sh`, 13:22–13:37). While the cloud didn't confirm, your gateway sent its upload again every 1.5–2 seconds, with each new message added: 538 uploads in 14½ minutes. The resend worked: the first confirmed upload had all 33 messages, and the app showed the gap filled. But *Last upload* changed with every resend, about 37 history rows a minute.

New:
- Only an upload's new messages count. A message that was in the gateway's upload before was handled then. So *Last upload* is when the gateway last sent new data, and readings, the heard list and the damaged-data check see each message once. Every resend still goes on to the cloud.
- The mock gateway sends data not confirmed again every 2 seconds, like yours.
- Manual: *Last upload*, and what happens when the cloud can't be reached (with your test's result).

Setup:
- As for Step 15e: **Mock API**, poll interval 30 s, and in terminal 2 `python3 tests/mock_gateway.py --host 0.0.0.0 --upload-every 10`.
- The hub needs device `090005AC99E2` and gateway **803D4E01**.
- Restart Home Assistant.

1. `python -m pytest tests` → all pass.
   - New in `test_gateway_hub.py`: `test_route_counts_new_messages`, `test_mock_sends_unconfirmed_again`; `test_gateway_device` also checks that a resend doesn't move *Last upload*.
2. **Cloud down.** `curl -s -X POST localhost:8888/control -d '{"gateway": "http500"}'`.
   - The mock's terminal: after the next upload, `HTTP 500 (not confirmed)` every 2 seconds with the same size, 64 bytes more every 10 seconds.
   - Device **Gateway 803D4E01**: *Data server: Not reached or error*. *Last upload* moves every 10 seconds (with each new message), not every 2.
   - The values of `090005AC99E2` keep updating every 10 seconds.
   - The log has one warning *The data server answered gateway 0A1B2C3D4E01 with HTTP 500 …*.
3. **Cloud back** after a minute: `curl -s -X POST localhost:8888/control -d '{"gateway": "ok"}'`.
   - The mock's terminal: one upload with everything kept (about 6 messages, 384 bytes) and HTTP 200, then 64 bytes every 10 seconds, nothing in between.
   - *Data server: Takes the data*; the log says *… works again*.

**With your gateway (optional):**

4. `~/src/manew/block_data_server.sh` for 5 minutes, then again to unblock. → While blocked, *Last upload* moves 2–3 times a minute, not 35. Afterwards the app shows the gap filled.

### Step 15g — The model from the sensor type, whichever way you add (3.1)

Why: Step 15b used the sensor type only in *Choose from what my gateways hear*. The first two characters of a device ID are its sensor type, so the device ID and phone ID ways can use it too.

New:
- Adding by device ID or phone ID, and changing a device's model: models of another sensor type are left out, if one of the models the values match has the device's type. An 09… with t1, t2 and h is an MA10300, no longer also offered as MA10350 or MA10700; an 02… with t1 is an MA10100, not an MA10120. Models whose type isn't known stay (03…: MA10200 and two of them, still the model question).
- IDs whose type matches none of the models (the mock's invented `107EEEB46F02`, `180005AC99E7`): the values decide alone, as before.
- Manual: how the model is recognized. CHANGELOG.

1. `python -m pytest tests` → all pass. New: `test_models_for_device` (`test_device_model_detection.py`), `test_model_from_sensor_type` (`test_config_flow.py`, `test_phone_flow.py`), `test_change_model_choices_by_sensor_type`.

**With your phone ID (optional):**

2. **Add device** → *Choose from my phone ID* → the list shows one model for your 09… sensors (MA10300) and 02… sensors (MA10100). Choose one you haven't added → no model question. Your 03… sensors still get it.

### Step 15h — Set up with a gateway, or nothing yet (3.1)

Why: adding the integration needed a device ID or a phone ID. With a gateway, its sensors can be chosen from what it hears, so neither is needed.

New:
- Adding the integration offers **Add a gateway (it sends its data to Home Assistant directly)** and **Nothing yet: add devices and gateways later**, next to the device ID and the phone ID.
- **Add a gateway**: the same steps as **Add gateway** on the hub (shared code, `gateway_flow.GatewaySteps`). The MOBILE-ALERTS entry is created with the gateway and no devices; its sensors are added with **Add device** → *Choose from what my gateways hear*.
- **Nothing yet**: an empty entry; nothing is asked from the cloud.
- Manual: *Adding devices*, *Adding a gateway*. CHANGELOG.

1. `python -m pytest tests` → all pass. New: `test_set_up_later` (`test_config_flow.py`), `test_first_setup_with_gateway` (`test_gateway_hub.py`), `test_first_setup_gateway_messages` (`test_translations.py`).

**With your gateway (optional; it replaces your test setup):**

2. Delete the MOBILE-ALERTS entry. → Your gateway gets its original setting back; the test devices and their history go too.
3. **Add integration** → **MOBILE-ALERTS** → **Add a gateway** → *Search the network* or *Enter its IP address* → your gateway → **Submit**. → After its restart, the entry **MOBILE-ALERTS** with the gateway's device and no others.
4. Wait a few minutes, then **Add device** → *Choose from what my gateways hear* → your sensors (and neighbours'), with models and values. Add some; their values come from the gateway.

### Fix after 15h — "Add gateway" froze Home Assistant (3.1)

Why: found by the 15h mutation check, in the dialog since 14a. If setting the gateway up failed before it had to wait for anything (the MOBILE-ALERTS entry stopped while the dialog was open, or an unexpected error at once), the dialog said "done" without having shown its progress. Home Assistant then submitted the settings step again and again without letting anything else run: Home Assistant froze and had to be killed.

New: in that case the dialog goes straight to the next step: the settings form again, with the reason.

1. `python -m pytest tests` → all pass. New in `test_gateway_hub.py`: `test_hub_stopped_while_adding_gateway` (before the fix it hung until its 60-second timeout), `test_unexpected_error_adding_gateway` (an unexpected error at once and while the progress shows).

**In Home Assistant (optional, mock or real gateway):**

2. MOBILE-ALERTS entry → **Add gateway** → find a gateway → stop at the settings form (don't submit yet).
3. In a second browser tab: the MOBILE-ALERTS entry → ⋮ → **Disable**.
4. Back in the first tab: **Submit**. → The form again, with "MOBILE-ALERTS isn't running" (or the dialog closes). Home Assistant keeps responding. Before the fix it froze here.
5. Enable the entry again.

### Step 15i — MOBILE-ALERTS, no "Add entry" (3.1)

Why: you asked for "MOBILE-ALERTS" instead of "MOBILE-ALERTS" everywhere in the user interface, and **Add entry** only said that MOBILE-ALERTS was already set up.

New:
- `manifest.json`: name **MOBILE-ALERTS** and `"single_config_entry": true`. With that, Home Assistant hides **Add entry** once the entry exists, and **Add integration** shows its own "already set up" message without starting the dialog. `hacs.json`: name MOBILE-ALERTS.
- The entry is called MOBILE-ALERTS. An entry still called exactly "MOBILE-ALERTS" is renamed at the start; a name you gave it stays.
- Manufacturer **MOBILE-ALERTS** on the devices (sensors and gateways). The TFA models keep "TFA Dostmann". Existing devices get it when the entry loads.
- All texts in all languages (en, de, es, fr, pt, zh-Hans, the action). URLs and log messages are unchanged. The manual and README use MOBILE-ALERTS where they quote the UI; the product (cloud, app, gateway) stays "MOBILE-ALERTS" in the prose.
- The notice for a leftover entry of another integration (ha_mobilealerts) now says it has to be deleted before MOBILE-ALERTS can be added. That's the cost of `single_config_entry`: Home Assistant refuses a new entry while any entry of the domain exists.
- CHANGELOG.

1. `python -m pytest tests` → all pass. New: `test_leftover_entry_blocks_hub` (`test_config_flow.py`), `test_hub_gets_the_new_title` (`test_migration.py`). Changed: `test_only_one_hub` (now Home Assistant's `single_instance_allowed`), plus manufacturer checks in `test_gateway_device`, `test_into_an_existing_hub` and `test_older_entry_formats`.

**In Home Assistant (your test setup):**

2. Restart Home Assistant, then reload the browser page (Ctrl+F5: the browser keeps the old names). **Settings → Devices & services**: the integration is called **MOBILE-ALERTS**, and so is its entry (unless you had renamed it).
3. Open it. → No **Add entry**; **Add device** and **Add gateway** are still there.
4. **Add integration** → search "mobile". → **MOBILE-ALERTS**; choosing it shows Home Assistant's message that it's already set up, and no dialog.
5. Open a sensor's device page and the gateway's device page. → Manufacturer **MOBILE-ALERTS**.
6. Optional: profile language Deutsch → the dialogs and notices say MOBILE-ALERTS.

### Docs after 15i — without internet, links to the manual (3.1)

Why: you noted that "needs internet" isn't true any more, and that the README could link to the documentation.

New:
- Manual: a section **Without internet** under *Local gateway mode*:
  - add the gateway with forwarding off;
  - add the sensors from what it hears;
  - turn cloud polling off.

  The overview no longer says that Home Assistant needs internet in every case.
- README: a link to the manual in the intro, *without internet*, and the first-setup choices from 15h in the quick start. The manifest's `documentation` now points at the manual, so Home Assistant's **Documentation** link opens it. It points at upstream `main`, like the repair notices' links: live once merged there.
- CHANGELOG 3.1.0 intro. No code change.

1. `python -m pytest tests` → all pass (no new tests).
2. **Read** `docs/manual.md#without-internet` and the README intro on GitHub.

**With your gateway (optional, not tested yet):**

3. Delete the gateway and add it again with **Pass the data on** off (confirm). **Configure** → **Poll the MOBILE-ALERTS cloud** off.
4. In your router, block internet access for the gateway and for Home Assistant's machine for 15 minutes. → The values keep updating within seconds. The gateway device shows *Data server: Not passed on*, and the gateway doesn't send the same data again (*Last upload* moves only with new messages).
5. Restart Home Assistant during the block. → No error about the cloud in the log (it isn't read: see the next card); the entities come back with each sensor's next message.
6. Unblock. Add the gateway again with forwarding on if you want the app back.

### No cloud read at the start when nothing is forwarded (3.1)

Why: you noted that with **Poll the cloud** off and a gateway that doesn't pass its data on, the cloud doesn't need to be read at the start either. It has nothing new from the gateway, and without internet the read only fails.

New:
- The hub's start skips the cloud read when **Poll the cloud** is off and none of its gateways forwards. The devices are unavailable until their next message.
- In all other cases nothing changes. With polling on, or one gateway that forwards, the cloud is still read at the start. A hub with polling off but no gateway left is read at the start and polled as before.
- With forwarding off, Home Assistant confirms each upload itself (unchanged since 14a), with the same reply the cloud sent your gateway, so the gateway doesn't send it again.
- Manual (*Polling the cloud*, *Without internet*), CHANGELOG.

1. `python -m pytest tests` → all pass. New in `test_gateway_hub.py`: `test_poll_off_nothing_forwarded`, `test_poll_on_not_forwarded_reads_at_start`, `test_poll_off_one_of_two_gateways_forwards`, `test_poll_off_without_gateways_reads_at_start`.

**With your gateway (optional):** a gateway added with forwarding off, **Poll the cloud** off.

2. Restart Home Assistant. → The log has no cloud request (with debug logging: no `Fetching … device(s)` line). The devices show *unavailable* until their next message, then update within seconds.
3. The gateway device: *Data server: Not passed on*; *Last upload* moves only with new messages (no resends).

### One name in the docs: MOBILE-ALERTS (3.1)

Why: you saw the docs still mixing "mobilealerts" and "Mobile Alerts" with MOBILE-ALERTS.

New:
- README, CHANGELOG, `docs/` and this guide say MOBILE-ALERTS everywhere, also for the cloud, the app, the gateway and the API.
- Kept: URLs, the repository name, code names (`mobile_alerts`, `MobileAlerts…` classes, `MOBILE_ALERTS_…` variables), the other projects (python-mobilealerts, ha_mobilealerts, MMMMobileAlerts), the mock gateway's name `MOBILEALERTS-Gateway`, and the notice that version 2.3.3 itself shows (*Mobile Alerts was downgraded*).
- So the docs quote the log correctly, the log messages say MOBILE-ALERTS too, and so does the dump action's error. The entities' attribution (shown under *Attributes*) now says *Data from MOBILE-ALERTS*; 15i had missed it.
- All anchor links in the docs and in the repair notices checked: none broken.

1. `python -m pytest tests` → all pass (`test_service_dump_raw_response.py` adjusted).
2. **Read** README and `docs/manual.md` on GitHub. → One name.
3. After a restart: an entity → ⋮ → **Attributes** → *Data from MOBILE-ALERTS*.

---

## Environment Variables

### `MOBILE_ALERTS_API_URL`

This environment variable controls which API Home Assistant uses:

- **Not set** (default): Uses production MOBILE-ALERTS API
- **Set to mock URL**: Uses local test server

The `start-ha.sh` script automatically manages this:

- **Option 1 (Mock API)**: Sets `MOBILE_ALERTS_API_URL=http://localhost:8888/api/pv1/device/lastmeasurement`
- **Option 2 (Real API)**: Variable is unset (uses production API)

You can also set it manually:

```bash
# Use real API
unset MOBILE_ALERTS_API_URL

# Use mock server
export MOBILE_ALERTS_API_URL="http://localhost:8888/api/pv1/device/lastmeasurement"
```

### `MOBILE_ALERTS_WEB_URL`

The website "Choose from my phone ID" reads the device list from. Not set: the real `https://measurements.mobile-alerts.eu`. `start-ha.sh` sets it to the mock (`http://localhost:8888`) with Mock API and unsets it with the real API. Testing aid only, like `MOBILE_ALERTS_API_URL`.

### `MOCK_API_PORT`

Change the mock server port:

```bash
export MOCK_API_PORT=9999
bash scripts/start-ha.sh
```

### `HA_PORT`

Run the test Home Assistant on another port than 8123, e.g. when another Home Assistant already uses 8123 on the same machine:

```bash
export HA_PORT=8125
bash scripts/start-ha.sh    # UI: http://localhost:8125
bash scripts/stop-services.sh
```

- `config/configuration.yaml` reads the port with `server_port: !env_var HA_PORT 8123` (Home Assistant has no command line option for it). `start-ha.sh` adds that line to older test configs by itself.
- `stop-services.sh` stops the port that `start-ha.sh` used (remembered in `/tmp/ha_server.port`), so it doesn't touch a Home Assistant on 8123.
- In the devcontainer, forward the new port in VS Code (**Ports** panel → Forward a Port), because only 8123 is mapped by default.

---

## Common Test Scenarios

### Scenario 1: New Device Setup (MA10350)

```
1. Run: bash tests/start-test-server.sh
2. Open: http://localhost:8123
3. Settings → Devices & Services → Create Integration
4. Search: MOBILE-ALERTS
5. Device ID: 107EEEB46F02
6. Name: My Water Sensor (optional)
7. Submit
   → Dialog appears: "Select Device Model"
   → Choose: MA10350 - Wireless Thermo-Hygrometer with Water Detector
8. ✅ Device created with Water, Temperature, Humidity sensors
```

### Scenario 2: Testing All Devices

```bash
# Run all test devices in sequence
for DEVICE in 090005AC99E1 090005AC99E2 090005AC99E3 107EEEB46F00 107EEEB46F02 1200099803A1 1200099803A2; do
    echo "Adding $DEVICE"
    # Use HA API or UI to add device
done
```

### Scenario 3: Verify Sensor Types

```
1. Add all devices from "Test Device IDs" table
2. Go to Settings → Devices & Services → Entities
3. Verify sensor types:
   - t1, t3, t4, h, h1-h4: Sensor (temperature/humidity)
   - t2 (MA10300): Sensor (temperature)
   - t2 (MA10350): Sensor (water/binary)
   - w (MA10800): Binary Sensor (contact)
```

---

## Advanced: Modify Test Data

To change what the mock server returns, edit `tests/mock_api_server.py`:

```python
TEST_DEVICES["107EEEB46F02"] = {
    "name": "MA10350 - Water Detector",
    "measurement": {
        "t1": 22.1,      # Modify temperature
        "t2": 1,         # 0 = no water, 1 = water detected
        "h": 38.5,       # Modify humidity
    }
}
```

Then restart the server for changes to take effect.

---

## Troubleshooting

### "MOBILE-ALERTS integration not found in Home Assistant"

**Problem:** The integration doesn't appear in the "Create Integration" list.

**Solution:**

1. Check if symlink was created:

   ```bash
   ls -la ~/.homeassistant/custom_components/
   ```

2. If missing, create it manually:

   ```bash
   mkdir -p ~/.homeassistant/custom_components
   ln -s /workspaces/mobilealerts/custom_components/mobile_alerts ~/.homeassistant/custom_components/
   ```

3. Restart Home Assistant:
   ```bash
   bash tests/stop-test-server.sh
   bash tests/start-test-server.sh
   ```

### "Mock API Server is already running"

**Problem:** Script says server is already running.

**Solution:**

```bash
bash scripts/stop-ha.sh
# Wait 2 seconds
bash scripts/start-ha.sh
```

Or manually stop:

```bash
kill $(lsof -t -i:8888)
kill $(lsof -t -i:8123)
```

### "Device not found" error when adding a device

**Problem:** The device ID you entered doesn't exist in the mock server.

**Solution:**
Use one of the test Device IDs from the table above. Check your spelling (case-sensitive).

### Home Assistant shows "Recovery Mode"

**Problem:** Home Assistant couldn't start properly or shows "Unable to connect" after user creation.

**Solution:**

Use the reset script to clean everything:

```bash
bash scripts/reset-ha.sh
```

When prompted, choose:

- **Option 2** to restore default test configuration
- Or **Option 3** to restore from Git

Then start fresh:

```bash
bash scripts/start-ha.sh
```

**What the reset script does:**

- Stops all running services
- Removes `.storage/`, `home-assistant.log*`, `home-assistant_v2.db*`
- Removes `.HA_VERSION`, `.uuid`, `.ha_run.lock`
- Removes `deps/`, `blueprints/`, `custom_components/` (will be recreated by symlink)
- Restores `configuration.yaml` based on your choice

**Alternative (manual):**

```bash
bash scripts/stop-services.sh
rm -rf config/.storage config/home-assistant* config/.HA_VERSION config/deps
bash scripts/start-ha.sh
```

### "Ambiguous device" prompt on every device add

**Problem:** When adding MA10300 or MA10350, you see a model selection prompt each time.

**This is expected behavior!** Since both devices have identical measurement keys, the system asks you to clarify which one you have. This is by design to handle the disambiguation correctly.

---

## References

- [MOBILE-ALERTS API Documentation](https://docs.mobilealerts.eu)
- [Home Assistant Developer Docs](https://developers.home-assistant.io)
- [Integration Testing Guide](../../docs/)

---

## Questions?

See the main README or open an issue on GitHub.
