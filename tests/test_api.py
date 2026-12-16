"""Async VRN client: request parameters and error mapping."""

from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.vrn_monitor.api import VrnApiError, VrnClient

from .conftest import ARR_FIXTURE, RIDE_STOP_B

BASE = "https://trias.vrn.de/vrn"
DM_URL = f"{BASE}/XML_DM_REQUEST"
SF_URL = f"{BASE}/XML_STOPFINDER_REQUEST"
TST_URL = f"{BASE}/XML_TRIPSTOPTIMES_REQUEST"


@pytest.fixture
async def client(hass: HomeAssistant, aioclient_mock) -> VrnClient:
    return VrnClient(async_get_clientsession(hass))


def query(aioclient_mock, i=-1) -> dict:
    return dict(aioclient_mock.mock_calls[i][1].query)


async def test_departures_request(client, aioclient_mock, fixture):
    aioclient_mock.get(DM_URL, json=fixture("dm_mannheim_paradeplatz_20261215T1046Z.json"))
    data = await client.departures("de:08222:2451")
    assert len(data["stopEvents"]) == 8
    assert query(aioclient_mock) == {
        "outputFormat": "rapidJSON",
        "name_dm": "de:08222:2451",
        "type_dm": "stop",
        "mode": "direct",
        "useRealtime": "1",
        "limit": "40",
    }


async def test_departures_at_time_uses_berlin_local(client, aioclient_mock, fixture):
    aioclient_mock.get(DM_URL, json=fixture("dm_mannheim_paradeplatz_20261215T1046Z.json"))
    at = datetime(2026, 12, 16, 6, 18, tzinfo=ZoneInfo("UTC"))  # 07:18 Berlin
    await client.departures("de:08222:2451", at=at, limit=100)
    q = query(aioclient_mock)
    assert (q["itdDate"], q["itdTime"], q["limit"]) == ("20261216", "0718", "100")


async def test_stopfinder_request(client, aioclient_mock, fixture):
    aioclient_mock.get(SF_URL, json=fixture("stopfinder_mannheim_hbf.json"))
    data = await client.stopfinder("Mannheim Hauptbahnhof")
    assert len(data["locations"]) == 2
    assert query(aioclient_mock) == {
        "outputFormat": "rapidJSON",
        "type_sf": "any",
        "name_sf": "Mannheim Hauptbahnhof",
    }


@pytest.mark.parametrize(
    ("mock", "message"),
    [
        ({"status": 503}, "HTTP 503"),
        ({"exc": TimeoutError()}, "Timeout"),
        ({"exc": aiohttp.ClientConnectionError("refused")}, "refused"),
        ({"text": "<html>kaputt</html>"}, "JSON"),
        ({"json": [1, 2]}, "JSON"),
    ],
)
async def test_errors_become_vrn_api_error(client, aioclient_mock, mock, message):
    aioclient_mock.get(DM_URL, **mock)
    with pytest.raises(VrnApiError, match=message):
        await client.departures("de:08222:2451")


async def test_departures_without_stop_events_is_error(client, aioclient_mock, fixture):
    # unknown stop id: HTTP 200, but no stopEvents key
    aioclient_mock.get(DM_URL, json=fixture("dm_invalid_stop.json"))
    with pytest.raises(VrnApiError, match="stopEvents"):
        await client.departures("de:08222:9999999")


async def test_arrivals_params(client, aioclient_mock, fixture):
    aioclient_mock.get(DM_URL, json=fixture(ARR_FIXTURE))
    at = datetime(2026, 12, 16, 6, 18, tzinfo=ZoneInfo("UTC"))  # 07:18 Berlin
    data = await client.arrivals(RIDE_STOP_B["id"], at=at)
    assert data["stopEvents"]
    assert query(aioclient_mock) == {
        "outputFormat": "rapidJSON",
        "name_dm": RIDE_STOP_B["id"],
        "type_dm": "stop",
        "mode": "direct",
        "useRealtime": "1",
        "limit": "40",
        "itdDateTimeDepArr": "arr",
        "itdDate": "20261216",
        "itdTime": "0718",
    }


async def test_arrivals_without_stop_events_raises(client, aioclient_mock, fixture):
    aioclient_mock.get(DM_URL, json=fixture("dm_invalid_stop.json"))
    with pytest.raises(VrnApiError, match="stopEvents"):
        await client.arrivals("de:08222:9999999")


async def test_trip_stop_times_params(client, aioclient_mock, fixture):
    aioclient_mock.get(TST_URL, json=fixture("tst_mannheim_rnv7_20261216T0628Z.json"))
    planned = datetime(2026, 12, 16, 6, 29, tzinfo=ZoneInfo("UTC"))  # 07:29 Berlin
    leg = await client.trip_stop_times("vrn:08007:s:R:j27", "169", "de:08222:2451", planned)
    assert leg["stopSequence"][0]["name"] == "Vogelstang"
    assert query(aioclient_mock) == {
        "outputFormat": "rapidJSON",
        "line": "vrn:08007:s:R:j27",
        "tripCode": "169",
        "stopID": "de:08222:2451",
        "date": "20261216",
        "time": "0729",
        "tStOTType": "ALL",
        "useRealtime": "1",
        "coordOutputFormat": "WGS84[dd.ddddd]",
    }


async def test_trip_stop_times_unknown_run_raises(client, aioclient_mock):
    # live: unknown tripCode -> leg with transportation only
    aioclient_mock.get(TST_URL, json={"version": "11.0.6.72", "leg": {"transportation": {}, "infos": []}})
    planned = datetime(2026, 12, 16, 6, 29, tzinfo=ZoneInfo("UTC"))
    with pytest.raises(VrnApiError, match="stop sequence"):
        await client.trip_stop_times("vrn:08007:s:R:j27", "99999", "de:08222:2451", planned)
