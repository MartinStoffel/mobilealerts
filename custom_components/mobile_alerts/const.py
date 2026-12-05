"""Constants for Mobile Alerts integration."""

import os

DOMAIN = "mobile_alerts"

# Configuration keys
CONF_DEVICES = "devices"
CONF_PHONE_ID = "phone_id"
CONF_TYPE = "type"
CONF_MODEL_ID = "model_id"  # Device model ID (e.g., "MA10300") for config entries

# phone_id of the shared coordinator for devices without a phone id (UI devices)
UI_DEVICES_PHONE_ID = "ui_devices"

ATTRIBUTION = "Data from MobileAlerts"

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
