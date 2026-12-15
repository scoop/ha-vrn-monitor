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

# hints[].type without meaning for the trip status
IGNORED_HINT_TYPES = {"VehicleType"}


@dataclass(frozen=True)
class Trip:
    """A scheduled departure to watch."""

    stop_id: str
    stop_name: str
    line: str
    platform: str
    departure: time
    days: tuple[str, ...]


def parse_departure(value: str) -> time:
    """'HH:MM' or 'HH:MM:SS' (time selector) -> time, seconds dropped."""
    return time.fromisoformat(value).replace(second=0, microsecond=0)


def planned_at(trip: Trip, day: date) -> datetime:
    return datetime.combine(day, trip.departure, tzinfo=TZ)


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


def _planned_matches(event: dict, planned: datetime) -> bool:
    times = (event.get("departureTimeBaseTimetable"), event.get("departureTimePlanned"))
    return any(t and _parse_utc(t) == planned for t in times)


def find_event(dm: dict, *, line: str, platform: str, planned: datetime) -> dict | None:
    for event in dm.get("stopEvents") or []:
        if (
            str((event.get("transportation") or {}).get("number")) == line
            and _platform_matches(event, platform)
            and _planned_matches(event, planned)
        ):
            return event
    return None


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
    keys = ("delay_min", "planned", "estimated", "line", "stop", "platform", "destination", "checked_at")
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
) -> dict:
    """Status of a trip at `now`. `dm` is the departure monitor response for the trip's stop.

    `last_estimated`: estimate from the previous check, see `in_window`.
    """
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

    actual_planned = _parse_utc(event.get("departureTimePlanned")) or planned
    delay_min = int((estimated - actual_planned).total_seconds() / 60)  # truncate toward 0
    status = DELAYED if delay_min >= 1 else ON_TIME
    return _result(status, delay_min=delay_min, estimated=_local_iso(estimated), **common)


# --- config flow helpers ---------------------------------------------------------------------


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
