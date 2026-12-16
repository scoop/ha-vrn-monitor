"""Polls the departure monitor of every stop that has a trip inside its check window."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import VrnApiError, VrnClient
from .const import (
    ARRIVAL_LEAD,
    CONF_ACTIVE_ENTITY,
    CONF_ARRIVAL,
    CONF_DAYS,
    CONF_DEPARTURE,
    CONF_EXIT_STOP_ID,
    CONF_EXIT_STOP_NAME,
    CONF_INTERVAL,
    CONF_LINE,
    CONF_PLATFORM,
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_WINDOW,
    DEFAULT_INTERVAL,
    DEFAULT_WINDOW,
    DOMAIN,
    LOGGER,
    SUBENTRY_TRIP,
)
from .vrn import (
    DELAYED,
    ON_TIME,
    Trip,
    arrival_at,
    departure_active,
    find_arrival,
    find_event,
    in_window,
    parse_departure,
    planned_at,
    run_day,
    transport_id,
    trip_code,
    trip_status,
    vehicle_position,
)

type VrnConfigEntry = ConfigEntry[VrnCoordinator]


@dataclass
class VrnData:
    now: datetime
    active: bool
    departures: dict[str, dict] = field(default_factory=dict)  # stop_id -> DM response
    errors: dict[str, str] = field(default_factory=dict)  # stop_id -> error message
    arrivals: dict[str, dict] = field(default_factory=dict)  # exit stop_id -> arrival monitor response
    arrival_errors: dict[str, str] = field(default_factory=dict)  # exit stop_id -> error message
    positions: dict[str, dict] = field(default_factory=dict)  # subentry_id -> vehicle position


def trip_from_subentry(data: dict) -> Trip:
    return Trip(
        stop_id=data[CONF_STOP_ID],
        stop_name=data[CONF_STOP_NAME],
        line=data[CONF_LINE],
        platform=data[CONF_PLATFORM],
        departure=parse_departure(data[CONF_DEPARTURE]),
        days=tuple(data[CONF_DAYS]),
        exit_stop_id=data.get(CONF_EXIT_STOP_ID),
        exit_stop_name=data.get(CONF_EXIT_STOP_NAME),
        arrival=parse_departure(data[CONF_ARRIVAL]) if data.get(CONF_ARRIVAL) else None,
    )


class VrnCoordinator(DataUpdateCoordinator[VrnData]):
    config_entry: VrnConfigEntry

    def __init__(self, hass: HomeAssistant, entry: VrnConfigEntry, client: VrnClient) -> None:
        interval = timedelta(seconds=int(entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL)))
        super().__init__(hass, LOGGER, name=DOMAIN, config_entry=entry, update_interval=interval)
        self.client = client
        self.trips: dict[str, Trip] = {
            sub.subentry_id: trip_from_subentry(dict(sub.data))
            for sub in entry.get_subentries_of_type(SUBENTRY_TRIP)
        }
        # subentry_id -> estimate seen at the last check; keeps the window open while a bus is late
        self.last_estimated: dict[str, datetime] = {}
        # trips with exit stop: arrival estimate seen at the last check, and the planned arrival of
        # the run last seen in the exit stop's arrival list (gone afterwards = arrived)
        self.last_arrival_estimated: dict[str, datetime] = {}
        self.seen_at_exit: dict[str, datetime] = {}
        # trips with exit stop: (planned departure, tripCode) of the run, from the boarding stop
        self.run_codes: dict[str, tuple[datetime, str]] = {}

    @property
    def window_min(self) -> int:
        return int(self.config_entry.options.get(CONF_WINDOW, DEFAULT_WINDOW))

    def _active(self) -> bool:
        """Holiday hook: if an entity is configured and it is 'off', nothing is checked."""
        entity_id = self.config_entry.options.get(CONF_ACTIVE_ENTITY)
        if not entity_id:
            return True
        state = self.hass.states.get(entity_id)
        return state is None or state.state != STATE_OFF

    async def _async_update_data(self) -> VrnData:
        data = VrnData(now=dt_util.now(), active=self._active())
        if not data.active:
            return data
        departure_stops: set[str] = set()
        arrivals_watched: dict[str, list[datetime]] = {}  # exit stop -> planned arrivals watched
        for sub_id, trip in self.trips.items():
            boarding, arrival = self._needed(sub_id, data.now)
            if boarding:
                departure_stops.add(trip.stop_id)
            if arrival is not None and trip.exit_stop_id is not None:
                arrivals_watched.setdefault(trip.exit_stop_id, []).append(arrival)

        requests = [("dep", s, self.client.departures(s)) for s in sorted(departure_stops)] + [
            ("arr", s, self.client.arrivals(s, at=start))
            for s in sorted(arrivals_watched)
            for start in _arrival_starts(arrivals_watched[s], data.now)
        ]
        results = await asyncio.gather(*(r[2] for r in requests), return_exceptions=True)
        for (mode, stop_id, _), res in zip(requests, results, strict=True):
            if isinstance(res, VrnApiError):
                (data.errors if mode == "dep" else data.arrival_errors)[stop_id] = str(res)
            elif isinstance(res, BaseException):
                raise res
            elif mode == "dep":
                data.departures[stop_id] = res
            elif stop_id in data.arrivals:  # several start times at one exit stop: one list
                data.arrivals[stop_id]["stopEvents"] += res["stopEvents"]
            else:
                data.arrivals[stop_id] = res
        for sub_id in self.trips:
            self._remember(sub_id, data)
        await self._locate(data)
        return data

    async def _locate(self, data: VrnData) -> None:
        """Vehicle position of every trip whose run reports realtime: one stop-list request per run.

        Informational only: a failed request leaves the position empty and the status untouched.
        """
        runs = {sub_id: run for sub_id in self.trips if (run := self._run(sub_id, data)) is not None}
        legs = await asyncio.gather(
            *(self.client.trip_stop_times(*run) for run in runs.values()), return_exceptions=True
        )
        for sub_id, leg in zip(runs, legs, strict=True):
            if isinstance(leg, VrnApiError):
                LOGGER.debug("No vehicle position for %s: %s", self.trips[sub_id].line, leg)
            elif isinstance(leg, BaseException):
                raise leg
            elif (position := vehicle_position(leg, data.now)) is not None:
                data.positions[sub_id] = position

    def _run(self, sub_id: str, data: VrnData) -> tuple[str, str, str, datetime] | None:
        """(line id, tripCode, boarding stop, planned departure) of the trip's run, if it reports realtime.

        Taken from the boarding stop's event, or after departure from the exit stop's (same run).
        """
        status = self._status(sub_id, data)
        if status["status"] not in (ON_TIME, DELAYED):
            return None
        trip = self.trips[sub_id]
        planned = datetime.fromisoformat(status["planned"])
        event = None
        if (dm := data.departures.get(trip.stop_id)) is not None:
            event = find_event(dm, line=trip.line, platform=trip.platform, planned=planned)
        arrivals = data.arrivals.get(trip.exit_stop_id or "")
        if event is None and arrivals is not None and status["arrival_planned"]:
            planned_arrival = datetime.fromisoformat(status["arrival_planned"])
            code = self._run_code(sub_id, planned)
            event = find_arrival(arrivals, line=trip.line, planned=planned_arrival, code=code)
        if event is None or (line_id := transport_id(event)) is None or (code := trip_code(event)) is None:
            return None
        return line_id, code, trip.stop_id, planned

    def _run_day(self, sub_id: str, now: datetime) -> date | None:
        return run_day(
            self.trips[sub_id],
            now,
            self.window_min,
            last_estimated=self.last_estimated.get(sub_id),
            last_arrival_estimated=self.last_arrival_estimated.get(sub_id),
        )

    def _needed(self, sub_id: str, now: datetime) -> tuple[bool, datetime | None]:
        """(boarding stop's departures needed, planned arrival if the exit stop's arrivals are needed)."""
        trip = self.trips[sub_id]
        last_estimated = self.last_estimated.get(sub_id)
        if not trip.has_exit:
            return in_window(trip, now, self.window_min, last_estimated=last_estimated), None
        if (day := self._run_day(sub_id, now)) is None:
            return False, None
        return departure_active(trip, day, now, self.window_min, last_estimated), arrival_at(trip, day)

    def _remember(self, sub_id: str, data: VrnData) -> None:
        """Keep what the next check needs: estimates (late extension) and whether the run was at the exit."""
        status = self._status(sub_id, data)
        if status["estimated"]:
            self.last_estimated[sub_id] = datetime.fromisoformat(status["estimated"])
        if status["arrival_estimated"]:
            self.last_arrival_estimated[sub_id] = datetime.fromisoformat(status["arrival_estimated"])
        trip = self.trips[sub_id]
        if not trip.has_exit or not status["planned"]:
            return
        planned = datetime.fromisoformat(status["planned"])
        if (dm := data.departures.get(trip.stop_id)) is not None:
            board = find_event(dm, line=trip.line, platform=trip.platform, planned=planned)
            if board is not None and (code := trip_code(board)) is not None:
                self.run_codes[sub_id] = (planned, code)
        arrivals = data.arrivals.get(trip.exit_stop_id or "")
        if arrivals is not None and status["arrival_planned"]:
            planned_arrival = datetime.fromisoformat(status["arrival_planned"])
            code = self._run_code(sub_id, planned)
            if find_arrival(arrivals, line=trip.line, planned=planned_arrival, code=code) is not None:
                self.seen_at_exit[sub_id] = planned_arrival

    def _run_code(self, sub_id: str, planned_departure: datetime) -> str | None:
        stored = self.run_codes.get(sub_id)
        return stored[1] if stored is not None and stored[0] == planned_departure else None

    def trip_status(self, subentry_id: str) -> dict[str, Any]:
        """Current status of one trip, from the last update."""
        return self._status(subentry_id, self.data)

    def _status(self, subentry_id: str, data: VrnData) -> dict[str, Any]:
        trip = self.trips[subentry_id]
        seen_at_exit = False
        run_code = None
        if trip.has_exit and (day := self._run_day(subentry_id, data.now)) is not None:
            seen_at_exit = self.seen_at_exit.get(subentry_id) == arrival_at(trip, day)
            run_code = self._run_code(subentry_id, planned_at(trip, day))
        exit_stop = trip.exit_stop_id or ""
        status = trip_status(
            trip,
            data.now,
            window_min=self.window_min,
            active=data.active,
            dm=data.departures.get(trip.stop_id),
            error=data.errors.get(trip.stop_id),
            last_estimated=self.last_estimated.get(subentry_id),
            arrivals=data.arrivals.get(exit_stop),
            arrival_error=data.arrival_errors.get(exit_stop),
            last_arrival_estimated=self.last_arrival_estimated.get(subentry_id),
            seen_at_exit=seen_at_exit,
            run_code=run_code,
        )
        return status | data.positions.get(subentry_id, {})


def _arrival_starts(planned_arrivals: list[datetime], now: datetime) -> list[datetime | None]:
    """Start times of the arrival requests for one exit stop (None = from now).

    Each watched arrival needs a list starting ARRIVAL_LEAD before it (or now, if that has passed);
    a list reaches ~20 min at a busy stop, so starts within ARRIVAL_LEAD of each other share one.
    """
    starts: list[datetime] = []
    for start in sorted(max(arrival - ARRIVAL_LEAD, now) for arrival in planned_arrivals):
        if not starts or start - starts[-1] > ARRIVAL_LEAD:
            starts.append(start)
    return [None if start <= now else start for start in starts]
