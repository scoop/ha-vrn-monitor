"""Pure status logic against recorded live responses (Mannheim Paradeplatz, Tue 2026-12-15 10:46Z)."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from custom_components.vrn_monitor.vrn import (
    Trip,
    arrival_active,
    arrival_at,
    find_arrival_by_trip_code,
    in_window,
    lines_and_platforms,
    parse_departure,
    run_day,
    stop_candidates,
    trip_code,
    trip_status,
    vehicle_position,
)

from .conftest import (
    ARR_FIXTURE,
    DEP_FIXTURE,
    FIXTURE_NOW,
    RIDE_CANCELLED,
    RIDE_LATE,
    RIDE_NO_RT,
    RIDE_ON_TIME,
    RIDE_SKIPS_EXIT,
    RIDE_STOP_A,
    RIDE_STOP_B,
    with_twin,
)

BERLIN = ZoneInfo("Europe/Berlin")
DM = "dm_mannheim_paradeplatz_20261215T1046Z.json"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")


def at(day: int, hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=BERLIN)


def trip(line: str, platform: str, hh: int, mm: int, days=WEEKDAYS) -> Trip:
    return Trip(
        stop_id="de:08222:2451",
        stop_name="Mannheim, Paradeplatz",
        line=line,
        platform=platform,
        departure=time(hh, mm),
        days=days,
    )


def status(fixture, t: Trip, now=None, **kw):
    now = now or at(15, 11, 40)
    kw.setdefault("dm", fixture(DM))
    return trip_status(t, now, window_min=kw.pop("window_min", 120), active=kw.pop("active", True), **kw)


# --- status from a departure monitor response ----------------------------------------------


def test_on_time(fixture):
    r = status(fixture, trip("RNV 3", "C", 11, 46))
    assert r["status"] == "on_time"
    assert r["delay_min"] == 0
    assert r["planned"] == "2026-12-15T11:46:00+01:00"
    assert r["estimated"] == "2026-12-15T11:46:00+01:00"
    assert r["line"] == "RNV 3"
    assert r["platform"] == "C"
    assert r["stop"] == "Mannheim, Paradeplatz"
    assert r["checked_at"] == "2026-12-15T11:40:00+01:00"


@pytest.mark.parametrize(
    ("line", "platform", "hh", "mm", "delay"),
    [
        ("RNV 3", "D", 11, 45, 1),  # +72 s
        ("RNV 7", "A", 11, 48, 2),  # +150 s
        ("RNV 5", "B", 12, 41, 2),  # +120 s, realtimeStatus EXTRA_STOPS + MONITORED
    ],
)
def test_delayed(fixture, line, platform, hh, mm, delay):
    r = status(fixture, trip(line, platform, hh, mm))
    assert r["status"] == "delayed"
    assert r["delay_min"] == delay


def test_sub_minute_delay_is_on_time(fixture):
    r = status(fixture, trip("RNV 2", "D", 11, 46))  # +30 s
    assert r["status"] == "on_time"
    assert r["delay_min"] == 0


def test_early_departure_is_on_time_with_negative_delay(fixture):
    r = status(fixture, trip("RNV 5", "B", 12, 31))  # -60 s
    assert r["status"] == "on_time"
    assert r["delay_min"] == -1


def test_cancelled(fixture):
    r = status(fixture, trip("RNV 2", "C", 12, 24))
    assert r["status"] == "cancelled"
    assert r["delay_min"] is None
    assert r["estimated"] is None
    assert r["destination"] == "Neckarstadt West"


def test_cancelled_by_realtime_status_only(fixture):
    dm = fixture(DM)
    for e in dm["stopEvents"]:
        e.pop("isCancelled", None)
    assert status(fixture, trip("RNV 2", "C", 12, 24), dm=dm)["status"] == "cancelled"


def test_cancelled_by_stop_level_status(fixture):
    dm = fixture(DM)
    ev = next(e for e in dm["stopEvents"] if e["departureTimePlanned"] == "2026-12-15T10:46:00Z")
    ev["location"]["properties"]["realtimeStatus"] = ["STOP_CANCELLED"]
    assert status(fixture, trip("RNV 3", "C", 11, 46), dm=dm)["status"] == "cancelled"


def test_missing_estimate_is_no_realtime_not_on_time(fixture):
    r = status(fixture, trip("RNV 5", "A", 12, 34))
    assert r["status"] == "no_realtime"
    assert r["delay_min"] is None
    assert r["planned"] == "2026-12-15T12:34:00+01:00"


@pytest.mark.parametrize(
    ("line", "platform", "hh", "mm"),
    [("RNV 3", "D", 11, 46), ("RNV 3", "C", 11, 47), ("RNV 4", "C", 11, 46)],  # platform / time / line
)
def test_not_found(fixture, line, platform, hh, mm):
    r = status(fixture, trip(line, platform, hh, mm))
    assert r["status"] == "not_found"
    assert r["planned"] == at(15, hh, mm).isoformat()


def test_hints_skip_vehicle_type_noise(fixture):
    dm = fixture(DM)
    ev = next(e for e in dm["stopEvents"] if e["departureTimePlanned"] == "2026-12-15T10:46:00Z")
    ev["hints"] = [
        {"content": "Fahrzeug behindertengerecht", "type": "VehicleType"},
        {"content": "Technische Störung", "type": "RTIncidentCall"},
    ]
    assert status(fixture, trip("RNV 3", "C", 11, 46), dm=dm)["hints"] == ["Technische Störung"]


def test_api_error(fixture):
    r = status(fixture, trip("RNV 3", "C", 11, 46), dm=None, error="HTTP 503")
    assert r["status"] == "api_error"
    assert r["error"] == "HTTP 503"
    assert r["planned"] == "2026-12-15T11:46:00+01:00"


def test_checked_at_whole_seconds(fixture):
    r = status(fixture, trip("RNV 3", "C", 11, 46), now=at(15, 11, 40, 5).replace(microsecond=591451))
    assert r["checked_at"] == "2026-12-15T11:40:05+01:00"


# --- window, weekdays, holiday switch --------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (at(15, 7, 33, 59), False),  # 45 min + 1 s before
        (at(15, 7, 34), True),  # window opens
        (at(15, 8, 19), True),  # planned departure
        (at(15, 8, 19, 1), False),  # after
        (at(19, 8, 0), False),  # Saturday
    ],
)
def test_in_window(now, expected):
    assert in_window(trip("RNV 4", "B", 8, 19), now, 45) is expected


def test_trip_only_on_its_weekdays():
    assert in_window(trip("RNV 4", "B", 13, 37, days=("mon",)), at(14, 13, 0), 45) is True
    assert in_window(trip("RNV 4", "B", 13, 37, days=("mon",)), at(15, 13, 0), 45) is False


# a delayed bus keeps the window open past the planned time
EST_0832 = at(15, 8, 32)  # last known estimate for the 08:19 trip (+13)


@pytest.mark.parametrize(
    ("now", "last_estimated", "expected"),
    [
        (at(15, 8, 25), EST_0832, True),  # planned passed, bus still expected
        (at(15, 8, 35), EST_0832, True),  # up to 3 min after the estimate
        (at(15, 8, 35, 1), EST_0832, False),
        (at(15, 8, 20), at(15, 8, 19), False),  # on time: window ends at planned
        (at(15, 8, 20), at(14, 8, 40), False),  # estimate from yesterday's run
        (at(15, 8, 49), at(15, 9, 30), True),  # capped at planned + 30 min
        (at(15, 8, 49, 1), at(15, 9, 30), False),
    ],
)
def test_window_extends_while_delayed(now, last_estimated, expected):
    assert in_window(trip("RNV 4", "B", 8, 19), now, 45, last_estimated=last_estimated) is expected


def test_delayed_trip_after_planned_time(fixture):
    # RNV 7 planned 11:48, estimate 11:50:30
    t = trip("RNV 7", "A", 11, 48)
    r = status(fixture, t, now=at(15, 11, 49), last_estimated=at(15, 11, 50, 30))
    assert (r["status"], r["delay_min"]) == ("delayed", 2)
    r = status(fixture, t, now=at(15, 11, 49))  # without a known delay the window closed at 11:48
    assert r["status"] == "inactive"


def test_departed_trip_after_planned_time_is_inactive(fixture):
    # bus left: it is no longer in the departure list
    r = status(fixture, trip("RNV 7", "A", 11, 47), now=at(15, 11, 49), last_estimated=at(15, 11, 50))
    assert r["status"] == "inactive"


def test_outside_window_is_inactive(fixture):
    r = status(fixture, trip("RNV 3", "C", 11, 46), now=at(15, 9, 0), window_min=45, dm=None)
    assert r["status"] == "inactive"
    assert r["planned"] == "2026-12-15T11:46:00+01:00"


def test_inactive_on_non_check_day_has_no_planned(fixture):
    r = status(fixture, trip("RNV 3", "C", 11, 46), now=at(19, 11, 40), dm=None)
    assert r["status"] == "inactive"
    assert r["planned"] is None


def test_holiday_switch_off_makes_inactive(fixture):
    r = status(fixture, trip("RNV 3", "C", 11, 46), active=False)
    assert r["status"] == "inactive"


# --- config flow helpers -------------------------------------------------------------------


def test_stop_candidates_only_stops(fixture):
    assert stop_candidates(fixture("stopfinder_mannheim_hbf.json")) == [
        {"id": "de:08222:2383", "name": "Mannheim, Lindenhof, MA Hauptbahnhof Süd"},
        {"id": "de:08222:2417", "name": "Mannheim, Hbf"},
    ]


def test_stop_candidates_poi_only_is_empty(fixture):
    assert stop_candidates(fixture("stopfinder_poi_only.json")) == []


def test_lines_and_platforms(fixture):
    lines, platforms = lines_and_platforms(fixture(DM))
    assert lines == ["RNV 2", "RNV 3", "RNV 5", "RNV 7"]
    assert platforms == ["A", "B", "C", "D"]


# --- with exit stop: departure DM at A + arrival DM at B (Tue 2026-12-15 13:39 local) --------

EXIT_KEYS = ("exit_stop", "arrival_planned", "arrival_estimated", "departure_delay_min")


def ride(r: dict, days=WEEKDAYS) -> Trip:
    return Trip(
        stop_id=RIDE_STOP_A["id"],
        stop_name=RIDE_STOP_A["name"],
        line=r["line"],
        platform=r["platform"],
        departure=parse_departure(r["departure"]),
        days=days,
        exit_stop_id=RIDE_STOP_B["id"],
        exit_stop_name=RIDE_STOP_B["name"],
        arrival=parse_departure(r["arrival"]),
    )


def ride_status(fixture, r: dict, now=None, **kw):
    now = now or datetime.fromisoformat(FIXTURE_NOW)
    kw.setdefault("dm", fixture(DEP_FIXTURE))
    kw.setdefault("arrivals", fixture(ARR_FIXTURE))
    return trip_status(ride(r), now, window_min=kw.pop("window_min", 45), active=True, **kw)


def test_exit_late_arrival(fixture):
    r = ride_status(fixture, RIDE_LATE)
    assert r["status"] == "delayed"
    assert r["delay_min"] == RIDE_LATE["arrival_delay_min"]
    assert r["arrival_planned"] == "2026-12-15T13:52:00+01:00"
    assert r["arrival_estimated"] == "2026-12-15T13:53:48+01:00"
    assert r["exit_stop"] == RIDE_STOP_B["name"]
    assert r["planned"] == "2026-12-15T13:45:00+01:00"  # planned/estimated stay the departure
    assert r["departure_delay_min"] == 1


def test_exit_on_time(fixture):
    r = ride_status(fixture, RIDE_ON_TIME)
    assert (r["status"], r["delay_min"]) == ("on_time", 0)


def test_exit_no_realtime_even_with_departure_estimate(fixture):
    r = ride_status(fixture, RIDE_NO_RT)
    assert r["status"] == "no_realtime"
    assert r["estimated"] is not None  # the departure has an estimate, the arrival not
    assert r["delay_min"] is None


def test_exit_cancelled(fixture):
    assert ride_status(fixture, RIDE_CANCELLED)["status"] == "cancelled"


def test_exit_stop_skipped_is_cancelled(fixture):
    assert ride_status(fixture, RIDE_SKIPS_EXIT)["status"] == "cancelled"


def test_exit_missing_before_seen_is_not_found(fixture):
    r = ride_status(fixture, RIDE_LATE, arrivals={"stopEvents": []}, seen_at_exit=False)
    assert r["status"] == "not_found"


def test_exit_missing_after_seen_is_inactive(fixture):
    # seen at the exit earlier, departed, now gone before the planned arrival: arrived early
    r = ride_status(
        fixture, RIDE_LATE, now=at(15, 13, 47), dm=None, arrivals={"stopEvents": []}, seen_at_exit=True
    )
    assert r["status"] == "inactive"


def test_exit_missing_after_seen_before_departure_is_not_found(fixture):
    # still listed at the boarding stop: it cannot have arrived yet
    r = ride_status(fixture, RIDE_LATE, arrivals={"stopEvents": []}, seen_at_exit=True)
    assert r["status"] == "not_found"


def test_exit_missing_after_planned_arrival_is_inactive(fixture):
    r = ride_status(
        fixture,
        RIDE_LATE,
        now=at(15, 13, 53),
        dm=None,
        arrivals={"stopEvents": []},
        last_arrival_estimated=at(15, 13, 55),
    )
    assert r["status"] == "inactive"


def test_boarding_error_before_departure_is_api_error(fixture):
    r = ride_status(fixture, RIDE_LATE, dm=None, error="boom")
    assert (r["status"], r["error"]) == ("api_error", "boom")


def test_boarding_error_after_departure_ignored(fixture):
    r = ride_status(fixture, RIDE_LATE, now=at(15, 13, 47), dm=None, error="boom", last_estimated=None)
    assert (r["status"], r["delay_min"]) == ("delayed", RIDE_LATE["arrival_delay_min"])


def test_arrival_error_is_api_error(fixture):
    r = ride_status(fixture, RIDE_LATE, arrivals=None, arrival_error="boom")
    assert (r["status"], r["error"]) == ("api_error", "boom")


@pytest.mark.parametrize(
    ("now", "last_estimated", "last_arrival_estimated", "expected"),
    [
        (at(15, 12, 59), None, None, False),  # window starts 45 min before the departure
        (at(15, 13, 0), None, None, True),
        (at(15, 13, 52), None, None, True),  # until the planned arrival
        (at(15, 13, 52, 1), None, None, False),
        (at(15, 13, 57), None, at(15, 13, 54), True),  # up to 3 min after the arrival estimate
        (at(15, 13, 57, 1), None, at(15, 13, 54), False),
        (at(15, 14, 22), None, at(15, 14, 40), True),  # capped at planned arrival + 30 min
        (at(15, 14, 22, 1), None, at(15, 14, 40), False),
        (at(15, 13, 55), at(15, 13, 50), None, True),  # left 5 min late: arrival expected 13:57
        (at(15, 13, 53), at(14, 13, 50), at(14, 13, 58), False),  # estimates from yesterday's run
    ],
)
def test_arrival_window_extends_while_late(now, last_estimated, last_arrival_estimated, expected):
    active = arrival_active(
        ride(RIDE_LATE),
        now,
        45,
        last_estimated=last_estimated,
        last_arrival_estimated=last_arrival_estimated,
    )
    assert active is expected


def test_arrival_after_midnight():
    t = Trip(
        stop_id=RIDE_STOP_A["id"],
        stop_name=RIDE_STOP_A["name"],
        line="RNV 5",
        platform="B",
        departure=time(23, 50),
        days=("tue",),
        exit_stop_id=RIDE_STOP_B["id"],
        exit_stop_name=RIDE_STOP_B["name"],
        arrival=time(0, 10),
    )
    assert arrival_at(t, date(2026, 12, 15)) == at(16, 0, 10)
    assert run_day(t, at(16, 0, 5), 45) == date(2026, 12, 15)  # Wed 00:05 belongs to Tue's run
    assert arrival_active(t, at(16, 0, 5), 45) is True
    assert arrival_active(t, at(16, 0, 11), 45) is False


def test_trip_code_match(fixture):
    arr = fixture(ARR_FIXTURE)
    departure = at(15, 13, 45)
    event = find_arrival_by_trip_code(arr, line="RNV 3", code=RIDE_LATE["trip_code"], after=departure)
    assert event is not None
    assert trip_code(event) == RIDE_LATE["trip_code"]
    assert event["arrivalTimePlanned"] == "2026-12-15T12:52:00Z"
    arrival = at(15, 13, 52)
    assert find_arrival_by_trip_code(arr, line="RNV 3", code=RIDE_LATE["trip_code"], after=arrival) is None


def test_no_exit_unchanged(fixture):
    t = trip("RNV 3", "C", 11, 46)
    plain = status(fixture, t)
    with_arrivals = status(fixture, t, arrivals=fixture(ARR_FIXTURE), seen_at_exit=True)
    assert with_arrivals == plain
    assert plain["status"] == "on_time"
    assert all(plain[k] is None for k in EXIT_KEYS)


def test_exit_match_uses_boarding_trip_code(fixture):
    r = ride_status(fixture, RIDE_LATE, arrivals=with_twin(fixture(ARR_FIXTURE), RIDE_LATE))
    assert (r["status"], r["delay_min"]) == ("delayed", RIDE_LATE["arrival_delay_min"])


def test_exit_match_uses_remembered_trip_code_after_departure(fixture):
    r = ride_status(
        fixture,
        RIDE_LATE,
        now=at(15, 13, 47),
        dm=None,
        arrivals=with_twin(fixture(ARR_FIXTURE), RIDE_LATE),
        run_code=RIDE_LATE["trip_code"],
    )
    assert (r["status"], r["delay_min"]) == ("delayed", RIDE_LATE["arrival_delay_min"])


# --- vehicle position --------------------------------------------------------------------------
# Stop list of RNV 7 (tripCode 169) recorded Wed 2026-12-16 07:28 Berlin, realtime MONITORED:
# Marktplatz dep 07:27:00, Paradeplatz arr 07:28:12 / dep 07:29:00, Schloss arr 07:30:06
TST = "tst_mannheim_rnv7_20261216T0628Z.json"
MARKTPLATZ = (49.489266, 8.467511)
PARADEPLATZ = (49.487106, 8.465535)


def berlin(hh: int, mm: int, ss: int = 0) -> datetime:
    return datetime(2026, 12, 16, hh, mm, ss, tzinfo=BERLIN)


def test_position_between_stops_is_interpolated(fixture):
    pos = vehicle_position(fixture(TST)["leg"], berlin(7, 27, 36))  # halfway Marktplatz -> Paradeplatz
    assert pos["last_stop"] == "Mannheim, Marktplatz"
    assert pos["last_stop_time"] == "2026-12-16T07:27:00+01:00"
    assert pos["next_stop"] == "Mannheim, Paradeplatz"
    assert pos["next_stop_time"] == "2026-12-16T07:28:12+01:00"
    mid = [(a + b) / 2 for a, b in zip(MARKTPLATZ, PARADEPLATZ, strict=True)]
    assert (pos["latitude"], pos["longitude"]) == pytest.approx(mid, abs=1e-6)


def test_position_while_at_stop(fixture):
    pos = vehicle_position(fixture(TST)["leg"], berlin(7, 28, 30))  # arrived 07:28:12, leaves 07:29
    assert (pos["last_stop"], pos["last_stop_time"]) == ("Mannheim, Paradeplatz", "2026-12-16T07:29:00+01:00")
    assert pos["next_stop"] == "Mannheim, Schloss"
    assert (pos["latitude"], pos["longitude"]) == PARADEPLATZ


def test_position_before_first_stop(fixture):
    pos = vehicle_position(fixture(TST)["leg"], berlin(6, 50))
    assert pos["last_stop"] is None and pos["last_stop_time"] is None
    assert (pos["next_stop"], pos["next_stop_time"]) == ("Vogelstang", "2026-12-16T07:03:00+01:00")
    assert (pos["latitude"], pos["longitude"]) == (49.511785, 8.543742)


def test_position_after_last_stop(fixture):
    pos = vehicle_position(fixture(TST)["leg"], berlin(8, 0))
    assert pos["last_stop"] == "Rheingönheim, Neubruch"
    assert pos["next_stop"] is None and pos["next_stop_time"] is None
    assert (pos["latitude"], pos["longitude"]) == (49.443664, 8.41937)


def test_no_position_without_realtime(fixture):
    leg = fixture(TST)["leg"] | {"realtimeStatus": []}  # timetable only: a guess, not a position
    assert vehicle_position(leg, berlin(7, 27, 36)) is None
