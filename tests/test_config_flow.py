"""Config flow, options flow and trip subentry flow."""

import pytest
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vrn_monitor.const import DOMAIN, SUBENTRY_TRIP
from custom_components.vrn_monitor.vrn import TZ

from .conftest import ARR_FIXTURE, DEP_FIXTURE, RIDE_LATE, RIDE_STOP_A, RIDE_STOP_B

BASE = "https://trias.vrn.de/vrn"
DM_URL = f"{BASE}/XML_DM_REQUEST"
SF_URL = f"{BASE}/XML_STOPFINDER_REQUEST"
DM = "dm_mannheim_paradeplatz_20261215T1046Z.json"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


@pytest.fixture(autouse=True)
def frozen(freezer):
    freezer.move_to("2026-12-15 09:00:00+01:00")  # Tuesday, before the recorded departures


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    e = MockConfigEntry(domain=DOMAIN, title="VRN Fahrtmonitor", options={"window_before_min": 45})
    e.add_to_hass(hass)
    return e


async def start_trip_flow(hass, entry):
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TRIP), context={"source": SOURCE_USER}
    )


async def step(hass, result, data):
    return await hass.config_entries.subentries.async_configure(result["flow_id"], data)


# --- main entry ------------------------------------------------------------------------------


async def test_user_flow_creates_single_entry(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "VRN Fahrtmonitor"
    assert result["options"] == {"window_before_min": 45}

    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT
    assert again["reason"] == "single_instance_allowed"


async def test_options_flow(hass: HomeAssistant, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"window_before_min": 30, "update_interval_s": 60, "active_entity": "input_boolean.schultag"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "window_before_min": 30,
        "update_interval_s": 60,
        "active_entity": "input_boolean.schultag",
    }


async def test_options_flow_active_entity_optional(hass: HomeAssistant, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"window_before_min": 45})
    assert entry.options == {"window_before_min": 45, "update_interval_s": 150}  # default interval


# --- trip subentry ---------------------------------------------------------------------------


async def test_add_trip_single_stop_hit(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_paradeplatz.json"))
    aioclient_mock.get(DM_URL, json=fixture(DM))

    result = await start_trip_flow(hass, entry)
    assert result["step_id"] == "user"
    result = await step(hass, result, {"query": "Mannheim Paradeplatz"})
    # exactly one stop -> straight to the trip form, lines/platforms offered from live departures
    assert result["step_id"] == "trip"
    assert result["description_placeholders"]["stop"] == "Mannheim, Paradeplatz"

    result = await step(
        hass, result, {"line": "RNV 7", "platform": "A", "departure": "11:48:00", "days": WEEKDAYS}
    )
    assert result["step_id"] == "exit"
    result = await step(hass, result, {})  # no exit stop
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "RNV 7 11:48 Mannheim, Paradeplatz (A)"
    assert result["data"] == {
        "stop_id": "de:08222:2451",
        "stop_name": "Mannheim, Paradeplatz",
        "line": "RNV 7",
        "platform": "A",
        "departure": "11:48",
        "days": WEEKDAYS,
    }
    # validation asked the timetable for the next run of this trip
    q = dict(aioclient_mock.mock_calls[-1][1].query)
    assert (q["itdDate"], q["itdTime"]) == ("20261215", "1146")


async def test_custom_title(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_paradeplatz.json"))
    aioclient_mock.get(DM_URL, json=fixture(DM))
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
    result = await step(
        hass,
        result,
        {"line": "RNV 7", "platform": "A", "departure": "11:48:00", "days": ["tue"], "title": "Hinweg"},
    )
    result = await step(hass, result, {})
    assert result["title"] == "Hinweg"


async def test_ambiguous_stop_lets_user_pick(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_hbf.json"))
    aioclient_mock.get(DM_URL, json=fixture(DM))
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Mannheim Hauptbahnhof"})
    assert result["step_id"] == "stop"
    options = result["data_schema"].schema["stop_id"].config["options"]
    assert [o["value"] for o in options] == ["de:08222:2383", "de:08222:2417"]

    result = await step(hass, result, {"stop_id": "de:08222:2417"})
    assert result["step_id"] == "trip"
    assert result["description_placeholders"]["stop"] == "Mannheim, Hbf"


async def test_poi_only_result_shows_error(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_poi_only.json"))
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Pestalozzi-Grundschule"})
    assert result["step_id"] == "user"
    assert result["errors"] == {"query": "no_stops"}


async def test_stopfinder_down(hass: HomeAssistant, entry, aioclient_mock):
    aioclient_mock.get(SF_URL, status=503)
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_trip_not_in_timetable_needs_force(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_paradeplatz.json"))
    aioclient_mock.get(DM_URL, json=fixture(DM))
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
    trip = {"line": "RNV 7", "platform": "A", "departure": "11:49:00", "days": WEEKDAYS}

    result = await step(hass, result, trip)
    assert result["step_id"] == "trip"
    assert result["errors"] == {"base": "trip_not_found"}

    result = await step(hass, result, trip | {"force": True})
    result = await step(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_trip_aborts(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_paradeplatz.json"))
    aioclient_mock.get(DM_URL, json=fixture(DM))
    trip = {"line": "RNV 7", "platform": "A", "departure": "11:48:00", "days": WEEKDAYS}
    for expected in (FlowResultType.CREATE_ENTRY, FlowResultType.ABORT):
        result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
        result = await step(hass, await step(hass, result, trip), {})
        assert result["type"] is expected
    assert result["reason"] == "already_configured"


async def test_reconfigure_trip(hass: HomeAssistant, aioclient_mock, fixture):
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"window_before_min": 45},
        subentries_data=[
            ConfigSubentryData(
                subentry_type=SUBENTRY_TRIP,
                title="RNV 7 11:48 Mannheim, Paradeplatz (A)",
                unique_id="de:08222:2451_RNV 7_A_1148",
                data={
                    "stop_id": "de:08222:2451",
                    "stop_name": "Mannheim, Paradeplatz",
                    "line": "RNV 7",
                    "platform": "A",
                    "departure": "11:48",
                    "days": WEEKDAYS,
                },
            )
        ],
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(DM_URL, json=fixture(DM))
    subentry_id = next(iter(entry.subentries))

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TRIP), context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry_id}
    )
    assert result["step_id"] == "reconfigure"
    result = await step(
        hass, result, {"line": "RNV 3", "platform": "C", "departure": "11:46:00", "days": ["tue"]}
    )
    result = await step(hass, result, {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    sub = entry.subentries[subentry_id]
    assert sub.title == "RNV 3 11:46 Mannheim, Paradeplatz (C)"
    assert sub.data["departure"] == "11:46"
    assert sub.data["stop_id"] == "de:08222:2451"
    assert sub.unique_id == "de:08222:2451_RNV 3_C_1146"


async def test_reconfigure_onto_existing_trip_aborts(hass: HomeAssistant, aioclient_mock, fixture):
    def sub(line, platform, hhmm):
        return ConfigSubentryData(
            subentry_type=SUBENTRY_TRIP,
            title=f"{line} {hhmm}",
            unique_id=f"de:08222:2451_{line}_{platform}_{hhmm.replace(':', '')}",
            data={
                "stop_id": "de:08222:2451",
                "stop_name": "Mannheim, Paradeplatz",
                "line": line,
                "platform": platform,
                "departure": hhmm,
                "days": WEEKDAYS,
            },
        )

    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"window_before_min": 45},
        subentries_data=[sub("RNV 7", "A", "11:48"), sub("RNV 3", "C", "11:46")],
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(DM_URL, json=fixture(DM))
    rnv7 = next(s.subentry_id for s in entry.subentries.values() if s.title == "RNV 7 11:48")

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TRIP), context={"source": SOURCE_RECONFIGURE, "subentry_id": rnv7}
    )
    result = await step(
        hass, result, {"line": "RNV 3", "platform": "C", "departure": "11:46:00", "days": WEEKDAYS}
    )
    result = await step(hass, result, {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.subentries[rnv7].data["line"] == "RNV 7"


# --- exit stop -------------------------------------------------------------------------------

LATE_TRIP = {
    "line": RIDE_LATE["line"],
    "platform": RIDE_LATE["platform"],
    "departure": "13:45:00",
    "days": WEEKDAYS,
}
LATE_DATA = {
    "stop_id": RIDE_STOP_A["id"],
    "stop_name": RIDE_STOP_A["name"],
    "line": RIDE_LATE["line"],
    "platform": RIDE_LATE["platform"],
    "departure": RIDE_LATE["departure"],
    "days": WEEKDAYS,
}
EXIT_DATA = {
    "exit_stop_id": RIDE_STOP_B["id"],
    "exit_stop_name": RIDE_STOP_B["name"],
    "arrival": RIDE_LATE["arrival"],
}
BASE_UID = f"{RIDE_STOP_A['id']}_{RIDE_LATE['line']}_{RIDE_LATE['platform']}_1345"


def hbf_only(fixture) -> dict:
    sf = fixture("stopfinder_mannheim_hbf.json")
    return {**sf, "locations": [loc for loc in sf["locations"] if loc.get("id") == RIDE_STOP_B["id"]]}


def mock_ride(aioclient_mock, fixture, exit_sf: dict | None = None, arrivals: dict | None = None):
    aioclient_mock.get(f"{SF_URL}?name_sf=Paradeplatz", json=fixture("stopfinder_mannheim_paradeplatz.json"))
    aioclient_mock.get(f"{SF_URL}?name_sf=Hbf", json=exit_sf or hbf_only(fixture))
    aioclient_mock.get(f"{DM_URL}?itdDateTimeDepArr=arr", json=arrivals or fixture(ARR_FIXTURE))
    aioclient_mock.get(f"{DM_URL}?name_dm={RIDE_STOP_A['id']}", json=fixture(DEP_FIXTURE))


async def to_exit_step(hass, entry, trip=None):
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
    result = await step(hass, result, trip or LATE_TRIP)
    assert result["step_id"] == "exit"
    return result


def ride_entry(hass, data: dict, unique_id: str) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={"window_before_min": 45},
        subentries_data=[
            ConfigSubentryData(subentry_type=SUBENTRY_TRIP, title="ride", unique_id=unique_id, data=data)
        ],
    )
    entry.add_to_hass(hass)
    return entry


async def start_reconfigure(hass, entry):
    subentry_id = next(iter(entry.subentries))
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TRIP), context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry_id}
    )
    result = await step(hass, result, LATE_TRIP)
    assert result["step_id"] == "exit"
    return subentry_id, result


def suggested(result, key: str):
    marker = next(k for k in result["data_schema"].schema if k == key)
    return (marker.description or {}).get("suggested_value")


async def test_add_trip_with_exit_stop(hass: HomeAssistant, entry, aioclient_mock, fixture):
    mock_ride(aioclient_mock, fixture)
    result = await step(hass, await to_exit_step(hass, entry), {"exit_query": "Hbf"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "RNV 3 13:45 Mannheim, Paradeplatz → Mannheim, Hbf"
    assert result["data"] == LATE_DATA | EXIT_DATA
    (sub,) = entry.subentries.values()
    assert sub.unique_id == f"{BASE_UID}_{RIDE_STOP_B['id']}"
    # the exit stop's arrivals were asked for the next run, just before its departure
    q = dict(aioclient_mock.mock_calls[-1][1].query)
    assert (q["itdDateTimeDepArr"], q["name_dm"], q["itdTime"]) == ("arr", RIDE_STOP_B["id"], "1343")


async def test_exit_stop_ambiguous_pick(hass: HomeAssistant, entry, aioclient_mock, fixture):
    mock_ride(aioclient_mock, fixture, exit_sf=fixture("stopfinder_mannheim_hbf.json"))
    result = await step(hass, await to_exit_step(hass, entry), {"exit_query": "Hbf"})
    assert result["step_id"] == "exit_stop"
    options = result["data_schema"].schema["exit_stop_id"].config["options"]
    assert [o["value"] for o in options] == ["de:08222:2383", RIDE_STOP_B["id"]]
    result = await step(hass, result, {"exit_stop_id": RIDE_STOP_B["id"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == LATE_DATA | EXIT_DATA


async def test_exit_not_on_route(hass: HomeAssistant, entry, aioclient_mock, fixture):
    # exit = boarding stop: the run's arrival there is not after its departure
    board = next(
        e
        for e in fixture(DEP_FIXTURE)["stopEvents"]
        if e["transportation"]["number"] == "RNV 3" and e["departureTimePlanned"] == "2026-12-15T12:45:00Z"
    )
    arrivals = {"stopEvents": [board | {"arrivalTimePlanned": board["departureTimePlanned"]}]}
    mock_ride(aioclient_mock, fixture, arrivals=arrivals)
    result = await step(hass, await to_exit_step(hass, entry), {"exit_query": "Paradeplatz"})
    assert result["step_id"] == "exit"
    assert result["errors"] == {"base": "exit_not_on_route"}


async def test_exit_no_stops(hass: HomeAssistant, entry, aioclient_mock, fixture):
    mock_ride(aioclient_mock, fixture, exit_sf=fixture("stopfinder_poi_only.json"))
    result = await step(hass, await to_exit_step(hass, entry), {"exit_query": "Hbf"})
    assert result["errors"] == {"exit_query": "no_stops"}


async def test_forced_trip_with_exit_needs_timetable(hass: HomeAssistant, entry, aioclient_mock, fixture):
    mock_ride(aioclient_mock, fixture)
    result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
    result = await step(hass, result, LATE_TRIP | {"departure": "13:46:00", "force": True})
    assert result["step_id"] == "exit"
    result = await step(hass, result, {"exit_query": "Hbf"})
    assert result["errors"] == {"base": "exit_needs_timetable"}
    result = await step(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "exit_stop_id" not in result["data"]


async def test_reconfigure_adds_exit(hass: HomeAssistant, aioclient_mock, fixture):
    entry = ride_entry(hass, LATE_DATA, BASE_UID)
    mock_ride(aioclient_mock, fixture)
    subentry_id, result = await start_reconfigure(hass, entry)
    assert suggested(result, "exit_query") is None
    result = await step(hass, result, {"exit_query": "Hbf"})
    assert result["reason"] == "reconfigure_successful"
    sub = entry.subentries[subentry_id]
    assert sub.data == LATE_DATA | EXIT_DATA
    assert sub.unique_id == f"{BASE_UID}_{RIDE_STOP_B['id']}"
    assert sub.title == "RNV 3 13:45 Mannheim, Paradeplatz → Mannheim, Hbf"


async def test_reconfigure_clears_exit(hass: HomeAssistant, aioclient_mock, fixture):
    entry = ride_entry(hass, LATE_DATA | EXIT_DATA, f"{BASE_UID}_{RIDE_STOP_B['id']}")
    mock_ride(aioclient_mock, fixture)
    subentry_id, result = await start_reconfigure(hass, entry)
    assert suggested(result, "exit_query") == RIDE_STOP_B["name"]
    result = await step(hass, result, {})
    assert result["reason"] == "reconfigure_successful"
    sub = entry.subentries[subentry_id]
    assert sub.data == LATE_DATA
    assert sub.unique_id == BASE_UID  # same as a trip that never had an exit stop


async def test_reconfigure_keeps_unchanged_exit(hass: HomeAssistant, aioclient_mock, fixture):
    entry = ride_entry(hass, LATE_DATA | EXIT_DATA, f"{BASE_UID}_{RIDE_STOP_B['id']}")
    mock_ride(aioclient_mock, fixture)
    subentry_id, result = await start_reconfigure(hass, entry)
    result = await step(hass, result, {"exit_query": RIDE_STOP_B["name"]})  # prefilled value kept
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[subentry_id].data == LATE_DATA | EXIT_DATA
    assert not any("STOPFINDER" in str(call[1]) for call in aioclient_mock.mock_calls)


async def test_same_run_two_exits_allowed(hass: HomeAssistant, entry, aioclient_mock, fixture):
    mock_ride(aioclient_mock, fixture, exit_sf=fixture("stopfinder_mannheim_hbf.json"))
    for exit_stop in ("de:08222:2383", RIDE_STOP_B["id"]):
        result = await step(hass, await to_exit_step(hass, entry), {"exit_query": "Hbf"})
        result = await step(hass, result, {"exit_stop_id": exit_stop})
        assert result["type"] is FlowResultType.CREATE_ENTRY
    assert {s.data["exit_stop_id"] for s in entry.subentries.values()} == {"de:08222:2383", RIDE_STOP_B["id"]}


async def test_exit_lookup_pages_forward(hass: HomeAssistant, entry, aioclient_mock, fixture):
    # long ride into a busy stop: the run is not in the first page of arrivals
    full = fixture(ARR_FIXTURE)
    first_page = {
        **full,
        "stopEvents": [
            e
            for e in full["stopEvents"]
            if not (
                e["transportation"].get("number") == RIDE_LATE["line"]
                and str((e["transportation"].get("properties") or {}).get("tripCode"))
                == RIDE_LATE["trip_code"]
            )
        ],
    }
    last = max(dt_util.parse_datetime(e["arrivalTimePlanned"]) for e in first_page["stopEvents"])
    aioclient_mock.get(f"{DM_URL}?itdDateTimeDepArr=arr&itdTime=1343", json=first_page)
    mock_ride(aioclient_mock, fixture)  # later pages: full list
    result = await step(hass, await to_exit_step(hass, entry), {"exit_query": "Hbf"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["arrival"] == RIDE_LATE["arrival"]
    pages = [dict(c[1].query) for c in aioclient_mock.mock_calls if c[1].query.get("itdDateTimeDepArr")]
    assert [q["itdTime"] for q in pages] == ["1343", last.astimezone(TZ).strftime("%H%M")]


async def test_reconfigure_suggests_custom_title(hass: HomeAssistant, aioclient_mock, fixture):
    entry = ride_entry(hass, LATE_DATA, BASE_UID)  # title "ride"
    mock_ride(aioclient_mock, fixture)
    subentry_id = next(iter(entry.subentries))
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TRIP), context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry_id}
    )
    assert suggested(result, "title") == "ride"


async def test_reconfigure_does_not_suggest_default_title(hass: HomeAssistant, aioclient_mock, fixture):
    entry = ride_entry(hass, LATE_DATA, BASE_UID)
    hass.config_entries.async_update_subentry(
        entry, next(iter(entry.subentries.values())), title="RNV 3 13:45 Mannheim, Paradeplatz (D)"
    )
    mock_ride(aioclient_mock, fixture)
    subentry_id = next(iter(entry.subentries))
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TRIP), context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry_id}
    )
    assert suggested(result, "title") is None  # a changed trip gets a fresh default name
