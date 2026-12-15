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
    CONF_DAYS,
    CONF_DEPARTURE,
    CONF_FORCE,
    CONF_LINE,
    CONF_PLATFORM,
    CONF_QUERY,
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_TITLE,
    CONF_WINDOW,
    DEFAULT_WINDOW,
    DOMAIN,
    SUBENTRY_TRIP,
)
from .vrn import DAYS, TZ, Trip, find_event, lines_and_platforms, parse_departure, planned_at, stop_candidates

TITLE = "VRN Fahrtmonitor"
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
    """Add/edit a watched trip: stop search -> pick stop -> line, platform, time, days."""

    def __init__(self) -> None:
        self._candidates: list[dict] = []
        self._stop: dict | None = None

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
            unique_id = _unique_id(trip_data)
            if any(s.unique_id == unique_id for s in self._get_entry().subentries.values()):
                return self.async_abort(reason="already_configured")
            if user_input.get(CONF_FORCE) or not (errors := await self._validate(trip_data)):
                return self.async_create_entry(
                    title=user_input.get(CONF_TITLE) or _default_title(trip_data),
                    data=trip_data,
                    unique_id=unique_id,
                )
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
        errors: dict[str, str] = {}
        if user_input is not None:
            trip_data = self._trip_data(current[CONF_STOP_ID], current[CONF_STOP_NAME], user_input)
            if user_input.get(CONF_FORCE) or not (errors := await self._validate(trip_data)):
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input.get(CONF_TITLE) or _default_title(trip_data),
                    data=trip_data,
                    unique_id=_unique_id(trip_data),
                )
        suggested = user_input or {**current, CONF_DEPARTURE: f"{current[CONF_DEPARTURE]}:00"}
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                await self._schema(current[CONF_STOP_ID]), suggested
            ),
            errors=errors,
            description_placeholders={"stop": current[CONF_STOP_NAME]},
        )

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
        """Check the trip exists in the timetable at its next run."""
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
        if find_event(dm, line=trip.line, platform=trip.platform, planned=planned) is None:
            return {"base": "trip_not_found"}
        return {}


def _unique_id(data: dict[str, Any]) -> str:
    hhmm = data[CONF_DEPARTURE].replace(":", "")
    return f"{data[CONF_STOP_ID]}_{data[CONF_LINE]}_{data[CONF_PLATFORM]}_{hhmm}"


def _default_title(data: dict[str, Any]) -> str:
    return f"{data[CONF_LINE]} {data[CONF_DEPARTURE]} {data[CONF_STOP_NAME]} ({data[CONF_PLATFORM]})"
