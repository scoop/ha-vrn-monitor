"""Shared fixtures."""

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def fixture():
    return load_fixture


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/ in every test."""
    return


# --- boarding-to-exit fixtures --------------------------------------------------------------
# Departure monitor at A and arrival monitor (itdDateTimeDepArr=arr) at B, recorded in the same
# minute (Tue 2026-12-15 12:39Z). Local times below are Europe/Berlin.
RIDE_STOP_A = {"id": "de:08222:2451", "name": "Mannheim, Paradeplatz"}
RIDE_STOP_B = {"id": "de:08222:2417", "name": "Mannheim, Hbf"}
DEP_FIXTURE = "dm_dep_mannheim_paradeplatz_20261215T1239Z.json"
ARR_FIXTURE = "dm_arr_mannheim_hbf_20261215T1239Z.json"
FIXTURE_NOW = "2026-12-15T13:39:00+01:00"

# live: departure +1, arrival estimate 13:53:48 (+1)
RIDE_LATE = {
    "line": "RNV 3",
    "platform": "D",
    "departure": "13:45",
    "arrival": "13:52",
    "trip_code": "52",
    "arrival_delay_min": 1,
}
# live: departure and arrival on time
RIDE_ON_TIME = {
    "line": "RNV 5",
    "platform": "B",
    "departure": "13:51",
    "arrival": "13:56",
    "trip_code": "689",
}
# edited: arrivalTimeEstimated and realtimeStatus removed at B (departure estimate at A kept)
RIDE_NO_RT = {"line": "RNV 1", "platform": "B", "departure": "13:48", "arrival": "13:53", "trip_code": "77"}
# edited: isCancelled true, realtimeStatus TRIP_CANCELLED, no estimate at B (A unchanged)
RIDE_CANCELLED = {
    "line": "RNV 4",
    "platform": "D",
    "departure": "13:51",
    "arrival": "13:58",
    "trip_code": "644",
}
# edited: location.properties.realtimeStatus STOP_CANCELLED at B (run skips the exit stop)
RIDE_SKIPS_EXIT = {
    "line": "RNV 4A",
    "platform": "D",
    "departure": "13:41",
    "arrival": "13:48",
    "trip_code": "118",
}


def with_twin(arrivals: dict, r: dict) -> dict:
    """Arrival list with an opposite-direction twin of the run (same line and minute), listed first."""
    run = next(
        e
        for e in arrivals["stopEvents"]
        if e["transportation"].get("number") == r["line"]
        and str((e["transportation"].get("properties") or {}).get("tripCode")) == r["trip_code"]
    )
    twin = json.loads(json.dumps(run))
    twin["transportation"]["properties"]["tripCode"] = 999
    twin["transportation"]["destination"] = {"name": "Mannheim, Gegenrichtung"}
    twin["arrivalTimeEstimated"] = "2026-12-15T13:05:00Z"  # +13
    return {**arrivals, "stopEvents": [twin, *arrivals["stopEvents"]]}
