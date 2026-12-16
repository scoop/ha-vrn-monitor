"""Pure VRN logic: status of a scheduled departure from an EFA rapidJSON response.

No Home Assistant imports, so it can be tested and reasoned about on its own.
VRN timetables are Europe/Berlin local time; the API returns UTC (`Z`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")

ON_TIME = "on_time"
DELAYED = "delayed"
CANCELLED = "cancelled"
NO_REALTIME = "no_realtime"
NOT_FOUND = "not_found"
API_ERROR = "api_error"
INACTIVE = "inactive"
STATUSES = [ON_TIME, DELAYED, CANCELLED, NO_REALTIME, NOT_FOUND, API_ERROR, INACTIVE]

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]  # index = date.weekday()

# a late bus is watched until AFTER_ESTIMATE past its last estimate, at most MAX_OVERTIME past plan
AFTER_ESTIMATE = timedelta(minutes=3)
MAX_OVERTIME = timedelta(minutes=30)
# longest ride accepted between boarding and exit stop (config-time match)
MAX_RIDE = timedelta(hours=3)

# hints[].type without meaning for the trip status
IGNORED_HINT_TYPES = {"VehicleType"}
POSITION_KEYS = ("last_stop", "last_stop_time", "next_stop", "next_stop_time", "latitude", "longitude")


@dataclass(frozen=True)
class Trip:
    """A scheduled departure to watch."""

    stop_id: str
    stop_name: str
    line: str
    platform: str
    departure: time
    days: tuple[str, ...]
    exit_stop_id: str | None = None
    exit_stop_name: str | None = None
    arrival: time | None = None  # planned arrival at the exit stop

    @property
    def has_exit(self) -> bool:
        return self.exit_stop_id is not None and self.arrival is not None


def parse_departure(value: str) -> time:
    """'HH:MM' or 'HH:MM:SS' (time selector) -> time, seconds dropped."""
    return time.fromisoformat(value).replace(second=0, microsecond=0)


def planned_at(trip: Trip, day: date) -> datetime:
    return datetime.combine(day, trip.departure, tzinfo=TZ)


def arrival_at(trip: Trip, day: date) -> datetime | None:
    """Planned arrival of the run departing on `day` (next day if it crosses midnight)."""
    if trip.arrival is None:
        return None
    arrival_day = day + timedelta(days=1) if trip.arrival < trip.departure else day
    return datetime.combine(arrival_day, trip.arrival, tzinfo=TZ)


def is_check_day(trip: Trip, day: date) -> bool:
    return DAYS[day.weekday()] in trip.days


def window_end(planned: datetime, last_estimated: datetime | None) -> datetime:
    """The planned departure, or, while the bus was last seen late, the estimate plus a margin (capped)."""
    if last_estimated is None or last_estimated <= planned:
        return planned
    return min(last_estimated + AFTER_ESTIMATE, planned + MAX_OVERTIME)


def in_window(trip: Trip, now: datetime, window_min: int, *, last_estimated: datetime | None = None) -> bool:
    """True from window_min minutes before the planned departure until it, on trip days.

    `last_estimated` (the estimate seen at the last check) keeps the window open past the planned
    time while the bus is late.
    """
    now = now.astimezone(TZ)
    if not is_check_day(trip, now.date()):
        return False
    planned = planned_at(trip, now.date())
    return planned - timedelta(minutes=window_min) <= now <= window_end(planned, last_estimated)


def _expected_arrival(
    trip: Trip, day: date, last_estimated: datetime | None, last_arrival_estimated: datetime | None
) -> datetime | None:
    """Latest known arrival: the arrival estimate, or the planned arrival shifted by the departure delay."""
    planned_arrival = arrival_at(trip, day)
    assert planned_arrival is not None
    candidates = [last_arrival_estimated] if last_arrival_estimated else []
    if last_estimated is not None and last_estimated > (planned := planned_at(trip, day)):
        candidates.append(planned_arrival + (last_estimated - planned))
    return max(candidates, default=None)


def run_day(
    trip: Trip,
    now: datetime,
    window_min: int,
    *,
    last_estimated: datetime | None = None,
    last_arrival_estimated: datetime | None = None,
) -> date | None:
    """Departure day of the run watched at `now` (trip with exit stop), or None outside its window.

    The window runs from window_min before the departure until the arrival, extended while late.
    Yesterday counts too, for a run arriving after midnight.
    """
    if not trip.has_exit:
        return None
    now = now.astimezone(TZ)
    for day in (now.date(), now.date() - timedelta(days=1)):
        if not is_check_day(trip, day):
            continue
        start = planned_at(trip, day) - timedelta(minutes=window_min)
        planned_arrival = arrival_at(trip, day)
        assert planned_arrival is not None
        end = window_end(
            planned_arrival, _expected_arrival(trip, day, last_estimated, last_arrival_estimated)
        )
        if start <= now <= end:
            return day
    return None


def arrival_active(
    trip: Trip,
    now: datetime,
    window_min: int,
    *,
    last_estimated: datetime | None = None,
    last_arrival_estimated: datetime | None = None,
) -> bool:
    """True while the run of a trip with exit stop is watched (see `run_day`)."""
    day = run_day(
        trip, now, window_min, last_estimated=last_estimated, last_arrival_estimated=last_arrival_estimated
    )
    return day is not None


def departure_active(
    trip: Trip, day: date, now: datetime, window_min: int, last_estimated: datetime | None
) -> bool:
    """Boarding stop still relevant for the run departing on `day`: window start until departure."""
    planned = planned_at(trip, day)
    return planned - timedelta(minutes=window_min) <= now <= window_end(planned, last_estimated)


# --- response parsing ------------------------------------------------------------------------


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _local_iso(dt: datetime | None) -> str | None:
    return dt.astimezone(TZ).isoformat() if dt else None


def _platform_of(event: dict) -> str | None:
    loc = event.get("location") or {}
    return (loc.get("properties") or {}).get("platform")


def _platform_matches(event: dict, platform: str) -> bool:
    loc = event.get("location") or {}
    return _platform_of(event) == platform or str(loc.get("id", "")).split(":")[-1] == platform


def _planned_matches(event: dict, planned: datetime, kind: str = "departure") -> bool:
    times = (event.get(f"{kind}TimeBaseTimetable"), event.get(f"{kind}TimePlanned"))
    return any(t and _parse_utc(t) == planned for t in times)


def _line_of(event: dict) -> str:
    return str((event.get("transportation") or {}).get("number"))


def transport_id(event: dict) -> str | None:
    """Line id of the run (e.g. 'vrn:08007:s:R:j27'), needed with the tripCode for its stop list."""
    return (event.get("transportation") or {}).get("id") or None


def trip_code(event: dict) -> str | None:
    """Identifies the same run at every stop of its route (together with the line)."""
    code = ((event.get("transportation") or {}).get("properties") or {}).get("tripCode")
    return None if code is None else str(code)


def find_event(dm: dict, *, line: str, platform: str, planned: datetime) -> dict | None:
    for event in dm.get("stopEvents") or []:
        if (
            _line_of(event) == line
            and _platform_matches(event, platform)
            and _planned_matches(event, planned)
        ):
            return event
    return None


def find_arrival(dm: dict, *, line: str, planned: datetime, code: str | None = None) -> dict | None:
    """The run of `line` arriving at `planned` in an arrival monitor response.

    `code`: the run's tripCode, if known; tells it apart from another run of the line arriving in the
    same minute (e.g. the opposite direction).
    """
    for event in dm.get("stopEvents") or []:
        if (
            _line_of(event) == line
            and _planned_matches(event, planned, "arrival")
            and (code is None or trip_code(event) == code)
        ):
            return event
    return None


def find_arrival_by_trip_code(dm: dict, *, line: str, code: str, after: datetime) -> dict | None:
    """Arrival of the run (line + tripCode) departing at `after`: earliest planned arrival within MAX_RIDE."""
    matches = []
    for event in dm.get("stopEvents") or []:
        arrival = _parse_utc(event.get("arrivalTimePlanned"))
        if (
            _line_of(event) == line
            and trip_code(event) == code
            and arrival is not None
            and after < arrival <= after + MAX_RIDE
        ):
            matches.append((arrival, event))
    return min(matches, key=lambda m: m[0])[1] if matches else None


def is_cancelled(event: dict) -> bool:
    """Trip cancelled (isCancelled / TRIP_CANCELLED) or this stop skipped (stop status *CANCELLED*)."""
    if event.get("isCancelled") is True:
        return True
    if "TRIP_CANCELLED" in (event.get("realtimeStatus") or []):
        return True
    stop_status = ((event.get("location") or {}).get("properties") or {}).get("realtimeStatus") or []
    return any("CANCELLED" in s for s in stop_status)


def event_hints(event: dict) -> list[str]:
    hints = [
        h["content"]
        for h in event.get("hints") or []
        if h.get("content") and h.get("type") not in IGNORED_HINT_TYPES
    ]
    for info in event.get("infos") or []:
        links = info.get("infoLinks") or []
        title = info.get("subtitle") or (links[0].get("urlText") if links else None)
        if title:
            hints.append(title)
    return hints


# --- status ----------------------------------------------------------------------------------


def _result(status: str, **fields) -> dict:
    keys = (
        "delay_min",
        "planned",
        "estimated",
        "line",
        "stop",
        "platform",
        "destination",
        "checked_at",
        "exit_stop",
        "arrival_planned",
        "arrival_estimated",
        "departure_delay_min",
        *POSITION_KEYS,
    )
    base: dict = dict.fromkeys(keys)
    base.update(error=None, hints=[])
    base.update(fields)
    return {"status": status, **base}


def trip_status(
    trip: Trip,
    now: datetime,
    *,
    window_min: int,
    active: bool,
    dm: dict | None = None,
    error: str | None = None,
    last_estimated: datetime | None = None,
    arrivals: dict | None = None,
    arrival_error: str | None = None,
    last_arrival_estimated: datetime | None = None,
    seen_at_exit: bool = False,
    run_code: str | None = None,
) -> dict:
    """Status of a trip at `now`. `dm` is the departure monitor response for the trip's stop.

    `last_estimated`: estimate from the previous check, see `in_window`.
    With an exit stop the run is followed until it arrives there, see `_exit_status`.
    """
    if trip.has_exit:
        return _exit_status(
            trip,
            now,
            window_min=window_min,
            active=active,
            dm=dm,
            error=error,
            last_estimated=last_estimated,
            arrivals=arrivals,
            arrival_error=arrival_error,
            last_arrival_estimated=last_arrival_estimated,
            seen_at_exit=seen_at_exit,
            run_code=run_code,
        )
    now = now.astimezone(TZ).replace(microsecond=0)
    planned = planned_at(trip, now.date())
    common = dict(
        line=trip.line,
        platform=trip.platform,
        stop=trip.stop_name,
        checked_at=_local_iso(now),
        planned=_local_iso(planned) if is_check_day(trip, now.date()) else None,
    )
    if not active or not in_window(trip, now, window_min, last_estimated=last_estimated):
        return _result(INACTIVE, **common)
    if error is not None or dm is None:
        return _result(API_ERROR, error=error or "no data", **common)

    event = find_event(dm, line=trip.line, platform=trip.platform, planned=planned)
    if event is None:
        # after the planned time a missing trip has departed
        return _result(INACTIVE if now > planned else NOT_FOUND, **common)

    common["destination"] = ((event.get("transportation") or {}).get("destination") or {}).get("name")
    common["hints"] = event_hints(event)
    if is_cancelled(event):
        return _result(CANCELLED, **common)

    estimated = _parse_utc(event.get("departureTimeEstimated"))
    if estimated is None:
        return _result(NO_REALTIME, **common)

    delay_min = _delay_min(estimated, _parse_utc(event.get("departureTimePlanned")) or planned)
    status = DELAYED if delay_min >= 1 else ON_TIME
    return _result(status, delay_min=delay_min, estimated=_local_iso(estimated), **common)


def _delay_min(estimated: datetime, planned: datetime) -> int:
    return int((estimated - planned).total_seconds() / 60)  # truncate toward 0


def _exit_status(
    trip: Trip,
    now: datetime,
    *,
    window_min: int,
    active: bool,
    dm: dict | None,
    error: str | None,
    last_estimated: datetime | None,
    arrivals: dict | None,
    arrival_error: str | None,
    last_arrival_estimated: datetime | None,
    seen_at_exit: bool,
    run_code: str | None,
) -> dict:
    """Status of a trip with exit stop: boarding DM until the departure, arrival DM until the arrival.

    `seen_at_exit`: the run was in the arrival list at an earlier check today; gone now means arrived.
    `run_code`: tripCode of the run, remembered from the boarding stop (used once that is not polled).
    """
    now = now.astimezone(TZ).replace(microsecond=0)
    day = run_day(
        trip, now, window_min, last_estimated=last_estimated, last_arrival_estimated=last_arrival_estimated
    )
    ref_day = day or now.date()
    planned = planned_at(trip, ref_day)
    planned_arrival = arrival_at(trip, ref_day)
    assert planned_arrival is not None
    check_day = is_check_day(trip, ref_day)
    common = dict(
        line=trip.line,
        platform=trip.platform,
        stop=trip.stop_name,
        exit_stop=trip.exit_stop_name,
        checked_at=_local_iso(now),
        planned=_local_iso(planned) if check_day else None,
        arrival_planned=_local_iso(planned_arrival) if check_day else None,
    )
    if not active or day is None:
        return _result(INACTIVE, **common)

    boarding_needed = departure_active(trip, day, now, window_min, last_estimated)
    if boarding_needed and (error is not None or dm is None):
        return _result(API_ERROR, error=error or "no data", **common)
    if arrival_error is not None or arrivals is None:
        return _result(API_ERROR, error=arrival_error or "no data", **common)

    board = (
        find_event(dm, line=trip.line, platform=trip.platform, planned=planned)
        if boarding_needed and dm is not None
        else None
    )
    code = trip_code(board) if board is not None else run_code
    exit_event = find_arrival(arrivals, line=trip.line, planned=planned_arrival, code=code)

    if source := board or exit_event:
        common["destination"] = ((source.get("transportation") or {}).get("destination") or {}).get("name")
        common["hints"] = event_hints(source)
    if board is not None and (departure_est := _parse_utc(board.get("departureTimeEstimated"))):
        common["estimated"] = _local_iso(departure_est)
        board_planned = _parse_utc(board.get("departureTimePlanned")) or planned
        common["departure_delay_min"] = _delay_min(departure_est, board_planned)

    if any(e is not None and is_cancelled(e) for e in (board, exit_event)):
        return _result(CANCELLED, **common)
    if boarding_needed and board is None and now <= planned:
        return _result(NOT_FOUND, **common)
    if exit_event is None:
        # departed, then gone after it was seen or after the planned arrival: arrived
        departed = not boarding_needed or (board is None and now > planned)
        arrived = departed and (seen_at_exit or now > planned_arrival)
        return _result(INACTIVE if arrived else NOT_FOUND, **common)

    arrival_est = _parse_utc(exit_event.get("arrivalTimeEstimated"))
    if arrival_est is None:
        return _result(NO_REALTIME, **common)
    delay_min = _delay_min(arrival_est, _parse_utc(exit_event.get("arrivalTimePlanned")) or planned_arrival)
    status = DELAYED if delay_min >= 1 else ON_TIME
    return _result(status, delay_min=delay_min, arrival_estimated=_local_iso(arrival_est), **common)


# --- config flow helpers ---------------------------------------------------------------------


def vehicle_position(leg: dict, now: datetime) -> dict | None:
    """Where the vehicle is, from its run's stop list: last stop reached, next stop, and a position
    interpolated between their coordinates by time (an estimate, not GPS). None without realtime."""
    if "MONITORED" not in (leg.get("realtimeStatus") or []):
        return None
    stops = []  # (name, reached at, leaves at, (lat, lon))
    for stop in leg.get("stopSequence") or []:
        arr = _parse_utc(stop.get("arrivalTimeEstimated") or stop.get("arrivalTimePlanned"))
        dep = _parse_utc(stop.get("departureTimeEstimated") or stop.get("departureTimePlanned"))
        coord = stop.get("coord")
        if (arr or dep) is None or not isinstance(coord, list) or len(coord) != 2:
            continue
        stops.append((stop.get("name"), arr or dep, dep or arr, (float(coord[0]), float(coord[1]))))
    if not stops:
        return None
    reached = [i for i, s in enumerate(stops) if s[1] <= now]
    if not reached:
        nxt = stops[0]
        return _position(None, nxt, nxt[3])
    last = stops[reached[-1]]
    if reached[-1] + 1 == len(stops):
        return _position(last, None, last[3])
    nxt = stops[reached[-1] + 1]
    leg_s = (nxt[1] - last[2]).total_seconds()
    share = min(max((now - last[2]).total_seconds() / leg_s, 0.0), 1.0) if leg_s > 0 else 1.0
    (lat0, lon0), (lat1, lon1) = last[3], nxt[3]
    return _position(last, nxt, (lat0 + (lat1 - lat0) * share, lon0 + (lon1 - lon0) * share))


def _position(last: tuple | None, nxt: tuple | None, coord: tuple[float, float]) -> dict:
    return {
        "last_stop": last[0] if last else None,
        "last_stop_time": _local_iso(last[2]) if last else None,
        "next_stop": nxt[0] if nxt else None,
        "next_stop_time": _local_iso(nxt[1]) if nxt else None,
        "latitude": round(coord[0], 6),
        "longitude": round(coord[1], 6),
    }


def stop_candidates(stopfinder: dict) -> list[dict]:
    """All stopfinder hits of type 'stop' (POIs, streets etc. dropped). The user picks; no guessing."""
    return [
        {"id": loc["id"], "name": loc["name"]}
        for loc in stopfinder.get("locations") or []
        if loc.get("type") == "stop" and loc.get("id")
    ]


def lines_and_platforms(dm: dict) -> tuple[list[str], list[str]]:
    lines: set[str] = set()
    platforms: set[str] = set()
    for event in dm.get("stopEvents") or []:
        if number := (event.get("transportation") or {}).get("number"):
            lines.add(str(number))
        if platform := _platform_of(event):
            platforms.add(platform)
    return sorted(lines), sorted(platforms)
