"""Constants for VRN Fahrtmonitor."""

import logging
from datetime import timedelta

DOMAIN = "vrn_monitor"
LOGGER = logging.getLogger(__package__)

SUBENTRY_TRIP = "trip"

CONF_QUERY = "query"
CONF_STOP_ID = "stop_id"
CONF_STOP_NAME = "stop_name"
CONF_LINE = "line"
CONF_PLATFORM = "platform"
CONF_DEPARTURE = "departure"
CONF_DAYS = "days"
CONF_TITLE = "title"
CONF_FORCE = "force"

CONF_WINDOW = "window_before_min"
CONF_ACTIVE_ENTITY = "active_entity"
DEFAULT_WINDOW = 45

UPDATE_INTERVAL = timedelta(seconds=150)
