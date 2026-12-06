"""Constants for Mobile Alerts integration."""

import os

DOMAIN = "mobile_alerts"

# Configuration keys
CONF_DEVICES = "devices"
CONF_PHONE_ID = "phone_id"
CONF_TYPE = "type"
CONF_MODEL_ID = "model_id"  # Device model ID (e.g., "MA10300") for config entries

# Hub option: read the cloud at every update (default), or let the gateways
# update the readings (only while a gateway runs)
CONF_POLL_CLOUD = "poll_cloud"

# The phone_id 2.x device entries stored; now the key of the coordinator
# shared by YAML devices without a phone id
UI_DEVICES_PHONE_ID = "ui_devices"

ATTRIBUTION = "Data from MOBILE-ALERTS"

# Version of the config entries this integration creates and reads. Entries
# with a higher version come from a newer release (a downgrade).
# 1: one entry per device (2.x). 2: one hub entry, devices as subentries (3.0).
CONFIG_ENTRY_VERSION = 2
LEGACY_ENTRY_VERSION = 1

# The hub: the one config entry holding all UI devices as subentries
HUB_UNIQUE_ID = "mobile_alerts_hub"
HUB_TITLE = "MOBILE-ALERTS"
# 3.0's title: renamed at start, unless the user gave the hub another one
OLD_HUB_TITLE = "Mobile Alerts"
SUBENTRY_DEVICE = "device"
SUBENTRY_GATEWAY = "gateway"

# Shown for the devices and gateways (device page, "Manufacturer")
MANUFACTURER = "MOBILE-ALERTS"

# User manual, linked from repair notices
MANUAL_URL = "https://github.com/CestLaGalere/mobilealerts/blob/main/docs/manual.md"

# Scan interval in minutes
SCAN_INTERVAL_MINUTES = 10

# Testing aid only (like MOBILE_ALERTS_API_URL in api.py): poll more often,
# e.g. against tests/mock_api_server.py. Not for production use. The minimum
# keeps even a misused override below the API rate limit (3 calls/min/sensor).
SCAN_INTERVAL_OVERRIDE_ENV = "MOBILE_ALERTS_SCAN_INTERVAL_SECONDS"
MIN_SCAN_INTERVAL_SECONDS = 20


def scan_interval_seconds() -> int:
    """Return the polling interval in seconds, honouring the test override."""
    default = SCAN_INTERVAL_MINUTES * 60
    raw = os.getenv(SCAN_INTERVAL_OVERRIDE_ENV)
    if not raw:
        return default
    try:
        return max(int(raw), MIN_SCAN_INTERVAL_SECONDS)
    except ValueError:
        return default
