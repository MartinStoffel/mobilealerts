# Statistics from the MOBILE-ALERTS cloud

`scripts/backfill_statistics.py` is a separate script, not part of the integration. It compares Home Assistant's hourly statistics of your MOBILE-ALERTS sensors with the history the MOBILE-ALERTS cloud keeps.

**This version only reports.** It shows which hours Home Assistant is missing and which differ, and writes nothing. Filling the missing hours comes in a later version.

## What it can and can't fill

- **Hourly statistics:** mean, min and max per hour. Home Assistant keeps these for years and shows them in the history and statistics graphs. They exist for these values:
  - temperature;
  - humidity;
  - air pressure;
  - CO2;
  - wind speed and gusts;
  - wind direction in degrees, averaged as angles (see below).
- **Not filled:**
  - **The detailed history** (every single value). Home Assistant has no way to add it afterwards, and deletes it after 10 days anyway.
  - **Rain** (its statistics are running totals): not yet.
  - **Battery, last seen, contacts, water and power:** these have no statistics.
- **How far back:** as far as the cloud keeps data, which the MOBILE-ALERTS website states:
  - 90 days;
  - 18 months for the Pro sensors (MA10120, MA10320, MA10650, MA10660 and type 0E).

## What you need

- **Python 3.12 or newer, with aiohttp** (`pip install aiohttp`), on a computer that reaches Home Assistant and the internet. Home Assistant's own Python environment has both.
- **The script:** [`scripts/backfill_statistics.py`](../scripts/backfill_statistics.py).
- **A long-lived access token of an administrator:** in Home Assistant, your profile → **Security** → **Long-lived access tokens** → **Create token**.
- **Your phone ID:** in the MOBILE-ALERTS app under **Settings**.

## Running it

```bash
export HA_TOKEN='the token'
python3 backfill_statistics.py --url http://homeassistant.local:8123
```

The script asks for the phone ID; what you type doesn't show. Alternatively, set it in `MOBILE_ALERTS_PHONE_ID`.

While it runs, it shows what it's doing, with the time: one line per step and per website request, e.g. `19:02:20 Website 4/38: Küche, 2026-11`. The report follows at the end. These lines go to the error output, so `> report.txt` saves only the report.

| Option | Meaning |
| --- | --- |
| `--url` | Home Assistant's address (default `http://homeassistant.local:8123`) |
| `--from 2026-09`, `--to 2026-11` | Only these months (default: everything the cloud keeps) |
| `--device 0300…` | Only this sensor; repeat it for several |
| `--pause 5` | Seconds between two requests to the website (default 5, at least 1) |
| `--tolerance C=0.3` | When an hour counts as the same: units `C`, `%`, `hPa`, `ppm`, `m/s`, `deg` (defaults 0.2, 1, 0.3, 10, 0.3, 10) |

## What it does

1. **Reads Home Assistant:**
   - the MOBILE-ALERTS entities;
   - their statistics settings;
   - their hourly statistics.

   Disabled entities and entities without statistics are left out.
2. **Asks the cloud's API** for each sensor's last reading, in one request.
3. **Reads the MOBILE-ALERTS website** (measurements.mobile-alerts.eu), as your browser would:
   - the sensor overview of your phone ID;
   - then, per sensor, its page and one page per month.

   One request every 5 seconds: 10–15 minutes for 17 sensors with everything the cloud keeps, a few minutes for one month.
4. **Checks each sensor's page:** it looks for the API's last reading among the rows. That shows which column holds which value, and the time offset the website uses for its times. A sensor whose last reading isn't found is left out.
5. **Computes the hourly mean, min and max** the way Home Assistant does, and compares them with Home Assistant's hours.

## The report

- **Devices:** per sensor, its name from the app, the number of messages and months read, and which column went to which entity. *Cells that can't be read* are values the website shows as text, e.g. a sensor error. They are left out; the report shows the 5 most frequent texts with their count.
- **Hours** per entity, compared from … to … (in Home Assistant's time zone, as the header says):
  - **missing**: the cloud has the hour, Home Assistant doesn't;
  - **same**: mean, min and max within the tolerance;
  - **differs**: both have the hour, with different values;
  - **HA only**: Home Assistant has the hour, the cloud doesn't (e.g. a gap in the cloud's data).

  The last 2 hours aren't compared: Home Assistant may still be computing them.
- **Largest differences:** the 10 hours that differ most, with both values. Hours can differ for these reasons:
  - Home Assistant notes a value when it arrives. With cloud polling that's up to 10 minutes after it was measured; the cloud has the time it was measured.
  - With cloud polling, Home Assistant sees only the newest message every 10 minutes. A sensor that sends more often, e.g. the wind sensor every 7 minutes, has messages Home Assistant never gets.
  - Home Assistant wasn't running for part of the hour.
  - After an outage of local gateway mode, Home Assistant got only each sensor's newest message.
- **Units:** the hours are compared in the cloud's units (°C, %, hPa, ppm, m/s). If Home Assistant keeps an entity's statistics in another unit, e.g. wind speed in km/h (its default in the metric system) or temperatures in °F, Home Assistant converts them for the comparison; the report names those entities. Beaufort has no fixed conversion: such entities are left out.
- **Wind direction:** the website shows it as a word ("Nordost", "Norden"); the script turns it into degrees (45°) and averages the angles as Home Assistant does for angles: 350° and 10° make 0° (north), not 180°. The integration's *Wind Direction (Degrees)* entity has ordinary statistics, so Home Assistant's own hours for it are arithmetic means: hours with wind around north differ, and the cloud's are the right ones there.
- **Left out:** entities and why.
- **Pages without the API's last reading:** for each sensor whose page the script couldn't match, what the API sent and the page's columns and newest rows. It contains no IDs: paste it in a bug report.

## The website

- The website is a website, not an interface for programs: it can change or go away, and the script then stops. It answers only browsers, so the script identifies as one fixed browser, as the integration's **Choose from your phone ID** does.
- The script sends one request at a time, with a pause. It stops at the first refusal (HTTP 403 or 429) or changed page, and doesn't try again in other ways.
- The website's **Aktionslog** (action log) doesn't list the script's runs: tested in December 2026 with 7 runs, none appeared. It seems to list only the app's own queries.
- What the cloud never received (e.g. while your gateway had no connection) can't be filled from it.

## Privacy

- **Token and phone ID** are used for this run only. They are never stored or printed. Anyone with your phone ID can read your sensors, so don't share it.
- **The report** contains your entity IDs and your sensors' names from the app. Remove them before you post it anywhere.
