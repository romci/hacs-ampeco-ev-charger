"""Constants for the AMPECO EV Charger integration."""

from datetime import timedelta

DOMAIN = "ampeco_ev_charger"
SCAN_INTERVAL = timedelta(seconds=30)
IDLE_SCAN_INTERVAL = timedelta(minutes=5)

# API
DEFAULT_API_HOST = "https://vendor.eu.charge.ampeco.tech"
CONF_API_HOST = "api_host"

# Config flow constants
CONF_CHARGEPOINT_ID = "chargepoint_id"
CONF_AUTH_TOKEN = "auth_token"
CONF_EVSE_ID = "evse_id"

# Sensor types
SENSOR_TYPE_CHARGER_STATUS = "charger_status"
SENSOR_TYPE_CHARGING_SESSION = "charging_session"

# Service names
SERVICE_START_CHARGING = "start_charging"
SERVICE_STOP_CHARGING = "stop_charging"
SERVICE_SET_MAX_CURRENT = "set_max_current"

# Max current limits and PATCH defaults
MIN_CURRENT_A = 6
MAX_CURRENT_A = 16
DEFAULT_MAX_CURRENT_A = 16
DEFAULT_MIN_CHARGING_CURRENT = MIN_CURRENT_A
DEFAULT_ENABLE_KEEP_AWAKE = True

# Minimum time between set_max_current PATCH calls while a session is active
SET_MAX_CURRENT_ACTIVE_SESSION_COOLDOWN = timedelta(seconds=30)

# Error messages
ERROR_AUTH_INVALID = "invalid_auth"
ERROR_CANNOT_CONNECT = "cannot_connect"

# Add these constants
DEFAULT_TIMEOUT = 10
MAX_RETRIES = 3
MIN_TIME_BETWEEN_RETRIES = timedelta(seconds=30)
BACKOFF_MULTIPLIER = 2
