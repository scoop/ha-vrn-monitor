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
CONF_EXIT_QUERY = "exit_query"
CONF_EXIT_STOP_ID = "exit_stop_id"
CONF_EXIT_STOP_NAME = "exit_stop_name"
CONF_ARRIVAL = "arrival"

CONF_WINDOW = "window_before_min"
CONF_ACTIVE_ENTITY = "active_entity"
DEFAULT_WINDOW = 45

CONF_INTERVAL = "update_interval_s"
DEFAULT_INTERVAL = 150  # seconds between checks while a trip is watched
# arrival monitor starts this long before the planned arrival while that is still ahead; a busy
# exit stop's list from now would not reach a run arriving much later
ARRIVAL_LEAD = timedelta(minutes=10)
