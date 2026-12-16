"""Trip status sensors and polling behaviour."""

from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.vrn_monitor.const import DOMAIN, SUBENTRY_TRIP

from .conftest import (
    ARR_FIXTURE,
    DEP_FIXTURE,
    RIDE_LATE,
    RIDE_NO_RT,
    RIDE_ON_TIME,
    RIDE_STOP_A,
    RIDE_STOP_B,
    with_twin,
)

DM_URL = "https://trias.vrn.de/vrn/XML_DM_REQUEST"
TST_URL = "https://trias.vrn.de/vrn/XML_TRIPSTOPTIMES_REQUEST"
DM = "dm_mannheim_paradeplatz_20261215T1046Z.json"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


def trip(line, platform, departure, stop_id="de:08222:2451", title=None):
    return ConfigSubentryData(
        subentry_type=SUBENTRY_TRIP,
        title=title or f"{line} {departure}",
        unique_id=f"{stop_id}_{line}_{platform}_{departure.replace(':', '')}",
        data={
            "stop_id": stop_id,
            "stop_name": "Mannheim, Paradeplatz",
            "line": line,
            "platform": platform,
            "departure": departure,
            "days": WEEKDAYS,
        },
    )


async def setup(hass, *trips, **options):
    entry = MockConfigEntry(
        domain=DOMAIN, options={"window_before_min": 45, **options}, subentries_data=list(trips)
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def state_of(hass, entry, title):
    sub_id = next(s.subentry_id for s in entry.subentries.values() if s.title == title)
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{sub_id}_status")
    return hass.states.get(entity_id)


async def next_poll(hass, freezer):
    """Advance wall clock and fire the coordinator timer (due one interval ahead in loop time)."""
    freezer.tick(timedelta(seconds=150))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=150))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture(autouse=True)
def no_stop_times(aioclient_mock):
    """Vehicle position unavailable unless a test registers stop times (after clear_requests(): first
    matching mock wins)."""
    aioclient_mock.get(TST_URL, status=404)


def dm_calls(aioclient_mock) -> int:
    return sum(1 for call in aioclient_mock.mock_calls if str(call[1]).startswith(DM_URL))


def tst_queries(aioclient_mock) -> list[dict]:
    return [dict(call[1].query) for call in aioclient_mock.mock_calls if str(call[1]).startswith(TST_URL)]


@pytest.fixture
def at(freezer):
    def move(hhmm: str):
        freezer.move_to(f"2026-12-15 {hhmm}:00+01:00")  # Tuesday

    return move


async def test_delayed_trip(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("11:40")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 7", "A", "11:48"))
    st = state_of(hass, entry, "RNV 7 11:48")
    assert st.state == "delayed"
    assert st.attributes["delay_min"] == 2
    assert st.attributes["estimated"] == "2026-12-15T11:50:30+01:00"
    assert st.attributes["planned"] == "2026-12-15T11:48:00+01:00"
    assert st.attributes["line"] == "RNV 7"
    assert st.attributes["destination"]


async def test_cancelled_trip(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("11:40")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 2", "C", "12:24"))
    assert state_of(hass, entry, "RNV 2 12:24").state == "cancelled"


async def test_outside_window_no_request(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("09:00")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 7", "A", "11:48"))
    assert state_of(hass, entry, "RNV 7 11:48").state == "inactive"
    assert aioclient_mock.call_count == 0


async def test_window_opening_starts_polling(hass: HomeAssistant, aioclient_mock, fixture, freezer, at):
    at("11:01")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 7", "A", "11:48"))
    assert state_of(hass, entry, "RNV 7 11:48").state == "inactive"

    await next_poll(hass, freezer)  # 11:03:30, window opened at 11:03
    assert state_of(hass, entry, "RNV 7 11:48").state == "delayed"
    assert dm_calls(aioclient_mock) == 1


async def test_delayed_trip_watched_past_planned_time(
    hass: HomeAssistant, aioclient_mock, fixture, freezer, at
):
    at("11:47")  # RNV 7 planned 11:48, estimate 11:50:30
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 7", "A", "11:48"))
    assert state_of(hass, entry, "RNV 7 11:48").state == "delayed"

    for expected_state, expected_calls in (("delayed", 2), ("delayed", 3), ("inactive", 3)):
        await next_poll(hass, freezer)  # 11:49:30, 11:52:00, 11:54:30 (estimate + 3 min = 11:53:30)
        assert state_of(hass, entry, "RNV 7 11:48").state == expected_state
        assert dm_calls(aioclient_mock) == expected_calls


async def test_one_request_per_stop(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("11:40")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 7", "A", "11:48"), trip("RNV 3", "C", "11:46"))
    assert state_of(hass, entry, "RNV 3 11:46").state == "on_time"
    assert state_of(hass, entry, "RNV 7 11:48").state == "delayed"
    assert dm_calls(aioclient_mock) == 1


async def test_api_error_state(hass: HomeAssistant, aioclient_mock, at):
    at("11:40")
    aioclient_mock.get(DM_URL, status=503)
    entry = await setup(hass, trip("RNV 7", "A", "11:48"))
    st = state_of(hass, entry, "RNV 7 11:48")
    assert st.state == "api_error"
    assert "503" in st.attributes["error"]


async def test_holiday_switch_off_skips_api(hass: HomeAssistant, aioclient_mock, fixture, freezer, at):
    at("11:40")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    hass.states.async_set("input_boolean.schultag", "off")
    entry = await setup(hass, trip("RNV 7", "A", "11:48"), active_entity="input_boolean.schultag")
    assert state_of(hass, entry, "RNV 7 11:48").state == "inactive"
    assert aioclient_mock.call_count == 0

    hass.states.async_set("input_boolean.schultag", "on")
    await next_poll(hass, freezer)
    assert state_of(hass, entry, "RNV 7 11:48").state == "delayed"


async def test_trip_has_own_device(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("09:00")
    entry = await setup(hass, trip("RNV 7", "A", "11:48", title="Hinweg"))
    sub_id = next(iter(entry.subentries))
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [(d.name, d.identifiers) for d in devices] == [("Hinweg", {(DOMAIN, sub_id)})]


# --- trips with exit stop -------------------------------------------------------------------


def exit_trip(r: dict) -> ConfigSubentryData:
    hhmm = r["departure"].replace(":", "")
    return ConfigSubentryData(
        subentry_type=SUBENTRY_TRIP,
        title=f"{r['line']} {r['departure']} exit",
        unique_id=f"{RIDE_STOP_A['id']}_{r['line']}_{r['platform']}_{hhmm}_{RIDE_STOP_B['id']}",
        data={
            "stop_id": RIDE_STOP_A["id"],
            "stop_name": RIDE_STOP_A["name"],
            "line": r["line"],
            "platform": r["platform"],
            "departure": r["departure"],
            "days": WEEKDAYS,
            "exit_stop_id": RIDE_STOP_B["id"],
            "exit_stop_name": RIDE_STOP_B["name"],
            "arrival": r["arrival"],
        },
    )


def mock_ride(aioclient_mock, fixture, arrivals: dict | None = None) -> None:
    aioclient_mock.get(
        f"{DM_URL}?name_dm={RIDE_STOP_B['id']}&itdDateTimeDepArr=arr", json=arrivals or fixture(ARR_FIXTURE)
    )
    aioclient_mock.get(f"{DM_URL}?name_dm={RIDE_STOP_A['id']}", json=fixture(DEP_FIXTURE))


def requests(aioclient_mock, stop_id: str, mode: str) -> list[dict]:
    """Queries of the departure ('dep') or arrival ('arr') monitor requests made for a stop."""
    queries = [dict(call[1].query) for call in aioclient_mock.mock_calls]
    return [
        q
        for q in queries
        if q.get("name_dm") == stop_id and (q.get("itdDateTimeDepArr") == "arr") == (mode == "arr")
    ]


def without_run(arrivals: dict, r: dict) -> dict:
    """Arrival response with the run of ride `r` removed (it has arrived)."""
    events = [
        e
        for e in arrivals["stopEvents"]
        if not (
            e["transportation"].get("number") == r["line"]
            and str((e["transportation"].get("properties") or {}).get("tripCode")) == r["trip_code"]
        )
    ]
    return {**arrivals, "stopEvents": events}


async def test_exit_trip_reports_arrival(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("13:39")
    mock_ride(aioclient_mock, fixture)
    entry = await setup(hass, exit_trip(RIDE_LATE))
    st = state_of(hass, entry, "RNV 3 13:45 exit")
    assert st.state == "delayed"
    assert st.attributes["delay_min"] == RIDE_LATE["arrival_delay_min"]
    assert st.attributes["exit_stop"] == RIDE_STOP_B["name"]
    assert st.attributes["arrival_planned"] == "2026-12-15T13:52:00+01:00"
    assert st.attributes["arrival_estimated"] == "2026-12-15T13:53:48+01:00"


async def test_requests_deduplicated_per_stop_and_mode(
    hass: HomeAssistant, aioclient_mock, fixture, freezer, at
):
    at("13:39")
    mock_ride(aioclient_mock, fixture)
    await setup(hass, exit_trip(RIDE_LATE), exit_trip(RIDE_ON_TIME))
    assert len(requests(aioclient_mock, RIDE_STOP_A["id"], "dep")) == 1
    assert len(requests(aioclient_mock, RIDE_STOP_B["id"], "arr")) == 1
    assert dm_calls(aioclient_mock) == 2
    await next_poll(hass, freezer)
    assert dm_calls(aioclient_mock) == 4


async def test_no_departure_request_after_departure(
    hass: HomeAssistant, aioclient_mock, fixture, freezer, at
):
    at("13:50")  # RNV 5 departs 13:51 on time, arrives 13:56
    mock_ride(aioclient_mock, fixture)
    entry = await setup(hass, exit_trip(RIDE_ON_TIME))
    await next_poll(hass, freezer)  # 13:52:30
    assert len(requests(aioclient_mock, RIDE_STOP_A["id"], "dep")) == 1
    assert len(requests(aioclient_mock, RIDE_STOP_B["id"], "arr")) == 2
    assert state_of(hass, entry, "RNV 5 13:51 exit").state == "on_time"


async def test_early_arrival_shows_inactive(hass: HomeAssistant, aioclient_mock, fixture, freezer, at):
    at("13:47")  # RNV 3 left 13:45, planned arrival 13:52
    mock_ride(aioclient_mock, fixture)
    entry = await setup(hass, exit_trip(RIDE_LATE))
    assert state_of(hass, entry, "RNV 3 13:45 exit").state == "delayed"

    aioclient_mock.clear_requests()
    mock_ride(aioclient_mock, fixture, arrivals=without_run(fixture(ARR_FIXTURE), RIDE_LATE))
    await next_poll(hass, freezer)  # 13:49:30, gone from the arrival list
    assert state_of(hass, entry, "RNV 3 13:45 exit").state == "inactive"


async def test_arrival_request_starts_before_planned_arrival(
    hass: HomeAssistant, aioclient_mock, fixture, at
):
    # far ahead of the arrival, a busy exit stop's list from now would not reach the run
    at("13:05")
    mock_ride(aioclient_mock, fixture)
    await setup(hass, exit_trip(RIDE_LATE))
    (q,) = requests(aioclient_mock, RIDE_STOP_B["id"], "arr")
    assert (q["itdDate"], q["itdTime"]) == ("20261215", "1342")  # planned arrival 13:52 - 10 min
    (q,) = requests(aioclient_mock, RIDE_STOP_A["id"], "dep")
    assert "itdTime" not in q


async def test_exit_match_remembers_run_after_departure(
    hass: HomeAssistant, aioclient_mock, fixture, freezer, at
):
    # an opposite-direction run of the line arrives in the same minute, listed first
    at("13:43")
    mock_ride(aioclient_mock, fixture, arrivals=with_twin(fixture(ARR_FIXTURE), RIDE_LATE))
    entry = await setup(hass, exit_trip(RIDE_LATE))
    for _ in range(3):  # 13:50:30: boarding stop no longer polled (left 13:46:48)
        await next_poll(hass, freezer)
    assert len(requests(aioclient_mock, RIDE_STOP_A["id"], "dep")) == 3
    st = state_of(hass, entry, "RNV 3 13:45 exit")
    assert (st.state, st.attributes["delay_min"]) == ("delayed", RIDE_LATE["arrival_delay_min"])


async def test_arrival_requests_cover_far_apart_trips(hass: HomeAssistant, aioclient_mock, fixture, at):
    # a busy exit stop's list covers ~20 min: a trip arriving 40 min later needs its own request
    at("13:05")
    mock_ride(aioclient_mock, fixture)
    later = RIDE_ON_TIME | {"departure": "14:20", "arrival": "14:32"}
    await setup(hass, exit_trip(RIDE_LATE), exit_trip(later), window_before_min=90)
    starts = sorted(q.get("itdTime") for q in requests(aioclient_mock, RIDE_STOP_B["id"], "arr"))
    assert starts == ["1342", "1422"]
    assert len(requests(aioclient_mock, RIDE_STOP_A["id"], "dep")) == 1


@pytest.mark.parametrize(("interval", "polls_after_60s"), [(60, 2), (None, 1)])
async def test_update_interval_option(
    hass: HomeAssistant, aioclient_mock, fixture, freezer, at, interval, polls_after_60s
):
    at("11:40")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    options = {"update_interval_s": interval} if interval else {}
    await setup(hass, trip("RNV 7", "A", "11:48"), **options)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert dm_calls(aioclient_mock) == polls_after_60s  # default stays 150 s


# --- vehicle position --------------------------------------------------------------------------
# Paradeplatz departures and the stop list of RNV 7 (tripCode 169), recorded Wed 2026-12-16 07:28
POS_DM = "dm_dep_mannheim_paradeplatz_20261216T0628Z.json"
POS_TST = "tst_mannheim_rnv7_20261216T0628Z.json"


async def test_position_of_run_with_realtime(hass: HomeAssistant, aioclient_mock, fixture, freezer):
    freezer.move_to("2026-12-16 07:27:36+01:00")  # halfway Marktplatz -> Paradeplatz
    aioclient_mock.clear_requests()
    aioclient_mock.get(TST_URL, json=fixture(POS_TST))
    aioclient_mock.get(DM_URL, json=fixture(POS_DM))
    entry = await setup(hass, trip("RNV 7", "B", "07:29"))
    st = state_of(hass, entry, "RNV 7 07:29")
    assert st.state == "on_time"
    assert (st.attributes["last_stop"], st.attributes["next_stop"]) == (
        "Mannheim, Marktplatz",
        "Mannheim, Paradeplatz",
    )
    assert st.attributes["next_stop_time"] == "2026-12-16T07:28:12+01:00"
    assert st.attributes["latitude"] == pytest.approx(49.488186, abs=1e-6)
    assert st.attributes["longitude"] == pytest.approx(8.466523, abs=1e-6)
    (q,) = tst_queries(aioclient_mock)
    assert (q["line"], q["tripCode"], q["stopID"], q["date"], q["time"]) == (
        "vrn:08007:s:R:j27",
        "169",
        "de:08222:2451",
        "20261216",
        "0729",
    )


async def test_position_error_keeps_status(hass: HomeAssistant, aioclient_mock, fixture, freezer):
    freezer.move_to("2026-12-16 07:27:36+01:00")
    aioclient_mock.get(DM_URL, json=fixture(POS_DM))  # stop times: 404 (autouse)
    entry = await setup(hass, trip("RNV 7", "B", "07:29"))
    st = state_of(hass, entry, "RNV 7 07:29")
    assert st.state == "on_time"
    assert st.attributes["latitude"] is None and st.attributes["last_stop"] is None
    assert len(tst_queries(aioclient_mock)) == 1


async def test_no_position_request_without_realtime(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("13:39")
    mock_ride(aioclient_mock, fixture)
    entry = await setup(hass, exit_trip(RIDE_NO_RT))
    assert state_of(hass, entry, "RNV 1 13:48 exit").state == "no_realtime"
    assert tst_queries(aioclient_mock) == []


async def test_position_after_departure_uses_exit_run(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("13:47")  # RNV 3 left 13:45, boarding stop no longer polled
    mock_ride(aioclient_mock, fixture)
    await setup(hass, exit_trip(RIDE_LATE))
    assert requests(aioclient_mock, RIDE_STOP_A["id"], "dep") == []
    (q,) = tst_queries(aioclient_mock)
    assert (q["tripCode"], q["stopID"], q["time"]) == (RIDE_LATE["trip_code"], RIDE_STOP_A["id"], "1345")
    assert q["line"].startswith("vrn:")
