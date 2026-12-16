"""Config flow: one entry (options: window, holiday switch), one subentry per trip."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TimeSelector,
)
from homeassistant.util import dt as dt_util

from .api import VrnApiError, VrnClient
from .const import (
    CONF_ACTIVE_ENTITY,
    CONF_ARRIVAL,
    CONF_DAYS,
    CONF_DEPARTURE,
    CONF_EXIT_QUERY,
    CONF_EXIT_STOP_ID,
    CONF_EXIT_STOP_NAME,
    CONF_FORCE,
    CONF_INTERVAL,
    CONF_LINE,
    CONF_PLATFORM,
    CONF_QUERY,
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_TITLE,
    CONF_WINDOW,
    DEFAULT_INTERVAL,
    DEFAULT_WINDOW,
    DOMAIN,
    SUBENTRY_TRIP,
)
from .vrn import (
    DAYS,
    MAX_RIDE,
    TZ,
    Trip,
    find_arrival_by_trip_code,
    find_event,
    lines_and_platforms,
    parse_departure,
    planned_at,
    stop_candidates,
    trip_code,
)

TITLE = "VRN Fahrtmonitor"
# arrival pages (100 each) searched for the run at the exit stop; ~50 min each at a busy stop
EXIT_LOOKUP_PAGES = 4
WEEKDAYS = DAYS[:5]


class VrnMonitorConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title=TITLE, data={}, options={CONF_WINDOW: DEFAULT_WINDOW})
        return self.async_show_form(step_id="user")

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return VrnOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TRIP: TripSubentryFlow}


class VrnOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_WINDOW, default=DEFAULT_WINDOW): NumberSelector(
                    NumberSelectorConfig(min=5, max=180, step=5, mode=NumberSelectorMode.BOX)
                ),
                probatio.Required(CONF_INTERVAL, default=DEFAULT_INTERVAL): NumberSelector(
                    NumberSelectorConfig(
                        min=30, max=600, step=10, mode=NumberSelectorMode.BOX, unit_of_measurement="s"
                    )
                ),
                probatio.Optional(CONF_ACTIVE_ENTITY): EntitySelector(
                    EntitySelectorConfig(domain=["input_boolean", "binary_sensor", "switch", "schedule"])
                ),
            }
        )
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(schema, self.config_entry.options)
        )


def _trip_schema(lines: list[str], platforms: list[str]) -> probatio.Schema:
    def choice(options: list[str]) -> SelectSelector:
        return SelectSelector(
            SelectSelectorConfig(options=options, custom_value=True, mode=SelectSelectorMode.DROPDOWN)
        )

    return probatio.Schema(
        {
            probatio.Required(CONF_LINE): choice(lines),
            probatio.Required(CONF_PLATFORM): choice(platforms),
            probatio.Required(CONF_DEPARTURE): TimeSelector(),
            probatio.Required(CONF_DAYS, default=WEEKDAYS): SelectSelector(
                SelectSelectorConfig(
                    options=DAYS, multiple=True, mode=SelectSelectorMode.LIST, translation_key=CONF_DAYS
                )
            ),
            probatio.Optional(CONF_TITLE): TextSelector(),
            probatio.Optional(CONF_FORCE, default=False): BooleanSelector(),
        }
    )


def _next_run(trip: Trip, now: datetime) -> datetime | None:
    """Planned departure of the next run of this trip (today included if still ahead)."""
    today: date = now.astimezone(TZ).date()
    for offset in range(8):
        day = today + timedelta(days=offset)
        if DAYS[day.weekday()] in trip.days and planned_at(trip, day) >= now:
            return planned_at(trip, day)
    return None


class TripSubentryFlow(ConfigSubentryFlow):
    """Add/edit a watched trip: stop search -> pick stop -> line, platform, time, days -> exit stop."""

    def __init__(self) -> None:
        self._candidates: list[dict] = []
        self._stop: dict | None = None
        self._exit_candidates: list[dict] = []
        self._trip: dict[str, Any] = {}  # trip data so far, without exit stop
        self._title: str | None = None  # title typed by the user
        self._board: dict | None = None  # boarding event of the next run (None: forced, not found)
        self._planned: datetime | None = None  # its planned departure
        self._current_exit: dict | None = None  # reconfigure: exit stop before editing
        self._reconfiguring = False

    @property
    def _client(self) -> VrnClient:
        return VrnClient(async_get_clientsession(self.hass))

    # --- add -------------------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._candidates = stop_candidates(await self._client.stopfinder(user_input[CONF_QUERY]))
            except VrnApiError:
                errors["base"] = "cannot_connect"
            else:
                if not self._candidates:
                    errors[CONF_QUERY] = "no_stops"
                elif len(self._candidates) == 1:
                    self._stop = self._candidates[0]
                    return await self.async_step_trip()
                else:
                    return await self.async_step_stop()
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({probatio.Required(CONF_QUERY): TextSelector()}),
            errors=errors,
        )

    async def async_step_stop(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._stop = next(c for c in self._candidates if c["id"] == user_input[CONF_STOP_ID])
            return await self.async_step_trip()
        options = [
            SelectOptionDict(value=c["id"], label=f"{c['name']} ({c['id']})") for c in self._candidates
        ]
        schema = probatio.Schema(
            {
                probatio.Required(CONF_STOP_ID): SelectSelector(
                    SelectSelectorConfig(options=options, sort=False)
                )
            }
        )
        return self.async_show_form(step_id="stop", data_schema=schema)

    async def async_step_trip(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        assert self._stop is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            trip_data = self._trip_data(self._stop["id"], self._stop["name"], user_input)
            errors = await self._validate(trip_data)
            if user_input.get(CONF_FORCE) or not errors:
                return await self._to_exit(trip_data, user_input)
        return self.async_show_form(
            step_id="trip",
            data_schema=self.add_suggested_values_to_schema(
                await self._schema(self._stop["id"]), user_input or {}
            ),
            errors=errors,
            description_placeholders={"stop": self._stop["name"]},
        )

    # --- edit ------------------------------------------------------------------------------

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        current = dict(subentry.data)
        self._reconfiguring = True
        if current.get(CONF_EXIT_STOP_ID):
            self._current_exit = {"id": current[CONF_EXIT_STOP_ID], "name": current[CONF_EXIT_STOP_NAME]}
        errors: dict[str, str] = {}
        if user_input is not None:
            trip_data = self._trip_data(current[CONF_STOP_ID], current[CONF_STOP_NAME], user_input)
            errors = await self._validate(trip_data)
            if user_input.get(CONF_FORCE) or not errors:
                return await self._to_exit(trip_data, user_input)
        suggested = user_input or {**current, CONF_DEPARTURE: f"{current[CONF_DEPARTURE]}:00"}
        if user_input is None and subentry.title != _default_title(current):
            suggested[CONF_TITLE] = subentry.title  # keep a name the user gave
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                await self._schema(current[CONF_STOP_ID]), suggested
            ),
            errors=errors,
            description_placeholders={"stop": current[CONF_STOP_NAME]},
        )

    # --- exit stop (optional) ---------------------------------------------------------------

    async def _to_exit(self, trip_data: dict[str, Any], user_input: dict[str, Any]) -> SubentryFlowResult:
        self._trip = trip_data
        self._title = user_input.get(CONF_TITLE) or None
        return await self.async_step_exit()

    async def async_step_exit(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            query = str(user_input.get(CONF_EXIT_QUERY) or "").strip()
            if not query:
                return self._finish({})
            if self._board is None:
                errors["base"] = "exit_needs_timetable"
            elif self._current_exit and query == self._current_exit["name"]:
                return await self._set_exit(self._current_exit)
            else:
                try:
                    self._exit_candidates = stop_candidates(await self._client.stopfinder(query))
                except VrnApiError:
                    errors["base"] = "cannot_connect"
                else:
                    if not self._exit_candidates:
                        errors[CONF_EXIT_QUERY] = "no_stops"
                    elif len(self._exit_candidates) == 1:
                        return await self._set_exit(self._exit_candidates[0])
                    else:
                        return await self.async_step_exit_stop()
        return self._exit_form(errors, user_input)

    async def async_step_exit_stop(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            return await self._set_exit(
                next(c for c in self._exit_candidates if c["id"] == user_input[CONF_EXIT_STOP_ID])
            )
        options = [
            SelectOptionDict(value=c["id"], label=f"{c['name']} ({c['id']})") for c in self._exit_candidates
        ]
        schema = probatio.Schema(
            {
                probatio.Required(CONF_EXIT_STOP_ID): SelectSelector(
                    SelectSelectorConfig(options=options, sort=False)
                )
            }
        )
        return self.async_show_form(step_id="exit_stop", data_schema=schema)

    def _exit_form(self, errors: dict[str, str], user_input: dict[str, Any] | None) -> SubentryFlowResult:
        if user_input is None and self._current_exit:
            user_input = {CONF_EXIT_QUERY: self._current_exit["name"]}
        schema = probatio.Schema({probatio.Optional(CONF_EXIT_QUERY): TextSelector()})
        return self.async_show_form(
            step_id="exit",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
            description_placeholders={
                "stop": self._trip[CONF_STOP_NAME],
                "line": self._trip[CONF_LINE],
                "departure": self._trip[CONF_DEPARTURE],
            },
        )

    async def _set_exit(self, stop: dict) -> SubentryFlowResult:
        """Find the run's planned arrival at the exit stop (same line and tripCode), then finish."""
        assert self._board is not None and self._planned is not None
        errors: dict[str, str] = {}
        if (code := trip_code(self._board)) is None:
            errors["base"] = "exit_needs_timetable"
        else:
            try:
                event = await self._find_exit_arrival(stop["id"], code)
            except VrnApiError:
                errors["base"] = "cannot_connect"
            else:
                if event is None:
                    errors["base"] = "exit_not_on_route"
                else:
                    arrival = dt_util.parse_datetime(event["arrivalTimePlanned"])
                    assert arrival is not None
                    return self._finish(
                        {
                            CONF_EXIT_STOP_ID: stop["id"],
                            CONF_EXIT_STOP_NAME: stop["name"],
                            CONF_ARRIVAL: arrival.astimezone(TZ).strftime("%H:%M"),
                        }
                    )
        return self._exit_form(errors, {CONF_EXIT_QUERY: stop["name"]})

    async def _find_exit_arrival(self, stop_id: str, code: str) -> dict | None:
        """The run's arrival at the exit stop, paging forward until MAX_RIDE after the departure."""
        assert self._planned is not None
        start = self._planned - timedelta(minutes=2)
        for _ in range(EXIT_LOOKUP_PAGES):
            arrivals = await self._client.arrivals(stop_id, at=start, limit=100)
            event = find_arrival_by_trip_code(
                arrivals, line=self._trip[CONF_LINE], code=code, after=self._planned
            )
            if event is not None:
                return event
            times = [
                t
                for e in arrivals.get("stopEvents") or []
                if e.get("arrivalTimePlanned") and (t := dt_util.parse_datetime(e["arrivalTimePlanned"]))
            ]
            if not times or max(times) <= start or max(times) >= self._planned + MAX_RIDE:
                return None
            start = max(times)
        return None

    def _finish(self, exit_data: dict[str, Any]) -> SubentryFlowResult:
        data = {**self._trip, **exit_data}
        title = self._title or _default_title(data)
        unique_id = _unique_id(data)
        if self._reconfiguring:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=title,
                data=data,
                unique_id=unique_id,
            )
        if any(s.unique_id == unique_id for s in self._get_entry().subentries.values()):
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(title=title, data=data, unique_id=unique_id)

    # --- helpers ---------------------------------------------------------------------------

    @staticmethod
    def _trip_data(stop_id: str, stop_name: str, user_input: dict[str, Any]) -> dict[str, Any]:
        return {
            CONF_STOP_ID: stop_id,
            CONF_STOP_NAME: stop_name,
            CONF_LINE: str(user_input[CONF_LINE]).strip(),
            CONF_PLATFORM: str(user_input[CONF_PLATFORM]).strip(),
            CONF_DEPARTURE: parse_departure(user_input[CONF_DEPARTURE]).strftime("%H:%M"),
            CONF_DAYS: [d for d in DAYS if d in user_input[CONF_DAYS]],
        }

    async def _schema(self, stop_id: str) -> probatio.Schema:
        """Offer lines/platforms seen in the live departures; free text stays possible."""
        try:
            lines, platforms = lines_and_platforms(await self._client.departures(stop_id, limit=100))
        except VrnApiError:
            lines, platforms = [], []
        return _trip_schema(lines, platforms)

    async def _validate(self, data: dict[str, Any]) -> dict[str, str]:
        """Check the trip exists in the timetable at its next run; keep its boarding event."""
        self._board = self._planned = None
        if not data[CONF_DAYS]:
            return {CONF_DAYS: "no_days"}
        trip = Trip(
            stop_id=data[CONF_STOP_ID],
            stop_name=data[CONF_STOP_NAME],
            line=data[CONF_LINE],
            platform=data[CONF_PLATFORM],
            departure=parse_departure(data[CONF_DEPARTURE]),
            days=tuple(data[CONF_DAYS]),
        )
        planned = _next_run(trip, dt_util.now())
        if planned is None:
            return {"base": "trip_not_found"}
        try:
            dm = await self._client.departures(trip.stop_id, at=planned - timedelta(minutes=2))
        except VrnApiError:
            return {"base": "cannot_connect"}
        if (event := find_event(dm, line=trip.line, platform=trip.platform, planned=planned)) is None:
            return {"base": "trip_not_found"}
        self._board, self._planned = event, planned
        return {}


def _unique_id(data: dict[str, Any]) -> str:
    """Boarding stop, line, platform, departure; plus the exit stop if any (v0.1.x ids unchanged)."""
    hhmm = data[CONF_DEPARTURE].replace(":", "")
    base = f"{data[CONF_STOP_ID]}_{data[CONF_LINE]}_{data[CONF_PLATFORM]}_{hhmm}"
    return f"{base}_{data[CONF_EXIT_STOP_ID]}" if data.get(CONF_EXIT_STOP_ID) else base


def _default_title(data: dict[str, Any]) -> str:
    if data.get(CONF_EXIT_STOP_NAME):
        return (
            f"{data[CONF_LINE]} {data[CONF_DEPARTURE]} {data[CONF_STOP_NAME]} → {data[CONF_EXIT_STOP_NAME]}"
        )
    return f"{data[CONF_LINE]} {data[CONF_DEPARTURE]} {data[CONF_STOP_NAME]} ({data[CONF_PLATFORM]})"
