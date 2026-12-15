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

DM_URL = "https://trias.vrn.de/vrn/XML_DM_REQUEST"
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
    assert aioclient_mock.call_count == 1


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
        assert aioclient_mock.call_count == expected_calls


async def test_one_request_per_stop(hass: HomeAssistant, aioclient_mock, fixture, at):
    at("11:40")
    aioclient_mock.get(DM_URL, json=fixture(DM))
    entry = await setup(hass, trip("RNV 7", "A", "11:48"), trip("RNV 3", "C", "11:46"))
    assert state_of(hass, entry, "RNV 3 11:46").state == "on_time"
    assert state_of(hass, entry, "RNV 7 11:48").state == "delayed"
    assert aioclient_mock.call_count == 1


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
