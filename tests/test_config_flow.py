"""Config flow, options flow and trip subentry flow."""

import pytest
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vrn_monitor.const import DOMAIN, SUBENTRY_TRIP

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
        result["flow_id"], {"window_before_min": 30, "active_entity": "input_boolean.schultag"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"window_before_min": 30, "active_entity": "input_boolean.schultag"}


async def test_options_flow_active_entity_optional(hass: HomeAssistant, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"window_before_min": 45})
    assert entry.options == {"window_before_min": 45}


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
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_trip_aborts(hass: HomeAssistant, entry, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_paradeplatz.json"))
    aioclient_mock.get(DM_URL, json=fixture(DM))
    trip = {"line": "RNV 7", "platform": "A", "departure": "11:48:00", "days": WEEKDAYS}
    for expected in (FlowResultType.CREATE_ENTRY, FlowResultType.ABORT):
        result = await step(hass, await start_trip_flow(hass, entry), {"query": "Paradeplatz"})
        result = await step(hass, result, trip)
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
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.subentries[rnv7].data["line"] == "RNV 7"
