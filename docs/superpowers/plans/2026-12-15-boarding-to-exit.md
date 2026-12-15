# Boarding to Exit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A trip can have an exit stop; the sensor then follows the vehicle until it arrives there and reports the arrival (status, `delay_min`, push).

**Architecture:** Departure monitor at the boarding stop (departure mode, as today) plus departure monitor at the exit stop in arrival mode (`itdDateTimeDepArr=arr`). The planned arrival is found once in the config flow via the run's `tripCode`; at runtime the exit event is matched by line + planned arrival. Pure status logic stays in `vrn.py`; the coordinator collects requests per (stop, mode) and remembers per-trip state between polls.

**Tech Stack:** Python 3.14, Home Assistant custom integration (config subentries, `probatio`), pytest-homeassistant-custom-component, aioclient_mock, uv, ruff.

**Spec:** `docs/superpowers/specs/2026-12-15-boarding-to-exit-design.md`

## Global Constraints

- HA >= 2026.9; schemas with `probatio`, never `voluptuous`.
- Public repo: no personal data (stops, lines, times, what the trips are for). Fixtures and examples use Mannheim stops.
- Missing realtime is never `on_time`: no `arrivalTimeEstimated` at the exit → `no_realtime`.
- Trips without an exit stop behave exactly as v0.1.1. Existing tests keep passing; the only allowed test change is that the add/reconfigure flows now pass through the `exit` step.
- Late-run extension reuses `AFTER_ESTIMATE = 3 min` and `MAX_OVERTIME = 30 min` from `vrn.py`, applied to the arrival.
- Config-time exit match: same line and `tripCode`, planned arrival after the planned departure and at most 3 h after it.
- Requests are deduplicated per (stop, mode) per poll.
- Subentry `unique_id` = `{stop_id}_{line}_{platform}_{HHMM}_{exit_stop_id or ""}`.
- New subentry keys: `exit_stop_id`, `exit_stop_name`, `arrival` (`HH:MM`). Missing keys = no exit stop. No config entry migration.
- New attributes (always present, `None` when not applicable): `exit_stop`, `arrival_planned`, `arrival_estimated`, `departure_delay_min`. With an exit stop `delay_min` is the arrival delay; `planned`/`estimated` stay the departure times.
- `uv run ruff check . && uv run ruff format --check .` clean (line length 110); en/de translations have the same keys.
- Version 0.2.0 in `manifest.json`. Release only after the live verification (Task 7).

## Review Focus

1. Arrival after midnight (planned arrival earlier than planned departure) → arrival belongs to the next day. Test in Task 3.
2. Exit stop equal to the boarding stop, or a stop the run serves only before boarding → no arrival after the departure → `exit_not_on_route`. Test in Task 5.
3. With an exit stop, before the departure: boarding request fails, arrival request works → `api_error`; after the departure a boarding failure does not matter (not requested). Test in Task 3.
4. Reconfigure clears the exit stop → exit keys removed, `unique_id` back to the empty-exit form, v0.1.1 behaviour. Test in Task 5.
5. The run skips the exit stop (stop-level `…CANCELLED` only at the exit) → `cancelled`. Test in Task 3.

---

### Task 1: Arrival fixtures

**Files:**
- Create: `tests/fixtures/dm_dep_<stopA>_<ts>.json`, `tests/fixtures/dm_arr_<stopB>_<ts>.json`
- Modify: `tests/conftest.py`

**Interfaces:**
- Produces in `tests/conftest.py` the constants `RIDE_STOP_A`, `RIDE_STOP_B` (`{"id", "name"}`), `DEP_FIXTURE`, `ARR_FIXTURE` (file names) and one dict per scenario: `RIDE_LATE`, `RIDE_ON_TIME`, `RIDE_NO_RT`, `RIDE_CANCELLED`, `RIDE_SKIPS_EXIT`. Each dict has `line`, `platform`, `departure` (`HH:MM`), `arrival` (`HH:MM`), `trip_code`, and for `RIDE_LATE` also `arrival_delay_min`. Also `FIXTURE_NOW`: the local recording time as an ISO string.

- [ ] **Step 1: Record** a departure DM at a Mannheim stop A and an arrival DM (`itdDateTimeDepArr=arr`, `useRealtime=1`, `limit=40`) at a stop B served by several tram lines from A, in the same minute. Pick A/B so that at least one run from A has an arrival estimate ≥ 1 min late at B and one run has no estimate. Save the raw JSON responses.
- [ ] **Step 2: Derive scenarios** by editing events in the arrival fixture only where the live data lacks them: set `isCancelled: true` and `realtimeStatus: ["TRIP_CANCELLED"]` (and remove `arrivalTimeEstimated`) on one run for `RIDE_CANCELLED`; set `location.properties.realtimeStatus: ["STOP_CANCELLED"]` on another for `RIDE_SKIPS_EXIT`. Note each edit in a comment next to the constant.
- [ ] **Step 3: Add the constants** to `tests/conftest.py` with values read from the files.
- [ ] **Step 4: Verify** `uv run pytest -q` still passes (no test uses them yet) and the privacy scan over the repo finds nothing personal.
- [ ] **Step 5: Commit** `test: arrival-mode fixtures`.

### Task 2: API client arrivals

**Files:**
- Modify: `custom_components/vrn_monitor/api.py`
- Test: `tests/test_api.py`

**Interfaces:**
- Produces: `VrnClient.arrivals(stop_id: str, *, at: datetime | None = None, limit: int = 40) -> dict`. It is the same request as `departures` plus `itdDateTimeDepArr=arr`, with the same error behaviour. Share one private helper; `departures` stays unchanged.

- [ ] **Step 1: Write failing tests** `test_arrivals_params` (the query has `itdDateTimeDepArr == "arr"`, `name_dm`, `useRealtime == "1"`, `limit == "40"`, and with `at` set also `itdDate`/`itdTime` in Berlin local time) and `test_arrivals_without_stop_events_raises` (raises `VrnApiError`).
- [ ] **Step 2: Run** `uv run pytest tests/test_api.py -q`. Expected: the two new tests FAIL (`AttributeError`).
- [ ] **Step 3: Implement** `arrivals`.
- [ ] **Step 4: Run** `uv run pytest tests/test_api.py -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(api): arrival-mode departure monitor`.

### Task 3: Pure status logic with exit stop

**Files:**
- Modify: `custom_components/vrn_monitor/vrn.py`
- Test: `tests/test_vrn.py`

**Interfaces:**
- Produces in `vrn.py`:
  - `Trip` gains `exit_stop_id: str | None = None`, `exit_stop_name: str | None = None`, `arrival: time | None = None`; property `has_exit -> bool`.
  - `arrival_at(trip: Trip, day: date) -> datetime | None`: planned arrival for the run departing on `day`; the next day if `trip.arrival < trip.departure`.
  - `trip_code(event: dict) -> str | None`: `transportation.properties.tripCode` as a string.
  - `find_arrival(dm: dict, *, line: str, planned: datetime) -> dict | None`: same line, and `arrivalTimeBaseTimetable` or `arrivalTimePlanned` equal to `planned`.
  - `find_arrival_by_trip_code(dm: dict, *, line: str, code: str, after: datetime) -> dict | None`: same line and `tripCode`, planned arrival in `(after, after + 3 h]`; the earliest match wins.
  - `arrival_active(trip, now, window_min, *, last_arrival_estimated=None) -> bool`: trip day, window start (departure − `window_min`) ≤ now ≤ `window_end(arrival_at(...), last_arrival_estimated)`.
  - `trip_status(...)` gains keyword args `arrivals: dict | None = None`, `arrival_error: str | None = None`, `last_arrival_estimated: datetime | None = None`, `seen_at_exit: bool = False`. Without an exit stop the existing path runs unchanged. With one, it follows the spec's status order 1–6. The result always contains `exit_stop`, `arrival_planned`, `arrival_estimated` and `departure_delay_min`.
  - Rules the tests pin, with an exit stop: the departure part is active when `in_window(..., last_estimated=...)`, and only then is a boarding `error`/`dm` relevant. A missing boarding event matters only while now ≤ planned departure. A missing exit event gives `inactive` if `seen_at_exit` or now > planned arrival, otherwise `not_found`. `destination` and `hints` come from the boarding event if found, else from the exit event.

- [ ] **Step 1: Write failing tests**, using the Task 1 constants with `now = FIXTURE_NOW`:
  - `test_exit_late_arrival`: `RIDE_LATE` → `delayed`, `delay_min == RIDE_LATE["arrival_delay_min"]`, `arrival_planned`/`arrival_estimated` set, `exit_stop == RIDE_STOP_B["name"]`.
  - `test_exit_on_time`: `RIDE_ON_TIME` → `on_time`.
  - `test_exit_no_realtime_even_with_departure_estimate`: `RIDE_NO_RT` → `no_realtime`.
  - `test_exit_cancelled` (`RIDE_CANCELLED`) and `test_exit_stop_skipped_is_cancelled` (`RIDE_SKIPS_EXIT`) → `cancelled`.
  - `test_exit_missing_before_seen_is_not_found` and `test_exit_missing_after_seen_is_inactive` (same trip with `arrivals={"stopEvents": []}`, `seen_at_exit` False/True).
  - `test_exit_missing_after_planned_arrival_is_inactive`.
  - `test_boarding_error_before_departure_is_api_error` and `test_boarding_error_after_departure_ignored`: the second has `now` after the departure, `last_estimated=None`, and the boarding `error` set → status from the arrival.
  - `test_arrival_window_extends_while_late` (parametrized like `test_window_extends_while_delayed`, but around the planned arrival).
  - `test_arrival_after_midnight`: departure 23:50, arrival 00:10 → `arrival_at` is the next day.
  - `test_trip_code_match`: `find_arrival_by_trip_code` finds the `RIDE_LATE` arrival, and returns `None` with `after` set to the planned arrival.
  - `test_no_exit_unchanged`: a v0.1.1 trip passed `arrivals=` gives the same dict as before, apart from the four new keys being `None`.
- [ ] **Step 2: Run** `uv run pytest tests/test_vrn.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the interfaces above in `vrn.py`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: status with exit stop`.

### Task 4: Coordinator and sensor

**Files:**
- Modify: `custom_components/vrn_monitor/coordinator.py`, `custom_components/vrn_monitor/const.py`
- Test: `tests/test_sensor.py`

**Interfaces:**
- Consumes: Task 2 `arrivals`, Task 3 functions.
- Produces:
  - `const.py`: `CONF_EXIT_QUERY = "exit_query"`, `CONF_EXIT_STOP_ID = "exit_stop_id"`, `CONF_EXIT_STOP_NAME = "exit_stop_name"`, `CONF_ARRIVAL = "arrival"`.
  - `VrnData` gains `arrivals: dict[str, dict]` and `arrival_errors: dict[str, str]`.
  - `trip_from_subentry` reads the optional keys.
  - The coordinator keeps `last_arrival_estimated: dict[str, datetime]` and `seen_at_exit: dict[str, date]` (the day the run was seen at the exit). It passes them to `trip_status` (`seen_at_exit=` is true when the stored day is the trip's run day).
  - It fetches departures for stops with an active departure part and arrivals for exit stops with an active arrival part, one request per (stop, mode). The sensor keeps calling `coordinator.trip_status(subentry_id)`.

- [ ] **Step 1: Write failing tests** (aioclient_mock answers departure and arrival requests at the two fixture stops; time frozen at `FIXTURE_NOW`):
  - `test_exit_trip_reports_arrival`: `RIDE_LATE` with an exit stop → state `delayed`, attribute `delay_min == RIDE_LATE["arrival_delay_min"]`.
  - `test_requests_deduplicated_per_stop_and_mode`: two exit trips from A to B → exactly one departure request at A and one arrival request at B per poll.
  - `test_no_departure_request_after_departure`: after the planned departure (no departure delay) → arrival requests continue, departure requests stop.
  - `test_early_arrival_shows_inactive`: the run is seen at B in one poll; in the next poll the arrival response lacks it, still before the planned arrival → `inactive`.
- [ ] **Step 2: Run** `uv run pytest tests/test_sensor.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: follow the run to the exit stop`.

### Task 5: Config flow exit step

**Files:**
- Modify: `custom_components/vrn_monitor/config_flow.py`, `translations/en.json`, `translations/de.json`
- Test: `tests/test_config_flow.py`

**Interfaces:**
- Consumes: Task 2 `arrivals`; Task 3 `trip_code`, `find_arrival_by_trip_code`; Task 4 constants.
- Produces:
  - Steps `exit` (field `exit_query`, optional) and `exit_stop` (field `exit_stop_id`, a select of candidates). `trip` and `reconfigure` now continue to `exit` instead of finishing.
  - `exit` is prefilled with the current `exit_stop_name` when reconfiguring; an empty value removes the exit stop.
  - Errors: `no_stops`, `cannot_connect`, `exit_not_on_route`, `exit_needs_timetable` (an exit stop requested after a forced trip).
  - The duplicate check against `unique_id` happens at the end of the add flow (abort `already_configured`).
  - Default title with an exit stop: `{line} {departure} {stop_name} → {exit_stop_name}`.
  - The validation from the `trip` step keeps the boarding event and its planned departure for the `exit` step. `exit` queries `arrivals(exit_stop_id, at=planned − 2 min, limit=100)` and stores `arrival` as local `HH:MM`.

- [ ] **Step 1: Update existing tests** that end at the `trip` step so they submit `{}` at `exit` (no exit stop), and **write failing tests**:
  - `test_add_trip_with_exit_stop` (single stop finder hit for B) → data contains `exit_stop_id`, `exit_stop_name` and `arrival == RIDE_LATE["arrival"]`; title with `→`.
  - `test_exit_stop_ambiguous_pick` (stop finder fixture with two stops → `exit_stop` step).
  - `test_exit_not_on_route` (exit = boarding stop A) → error `exit_not_on_route`.
  - `test_forced_trip_with_exit_needs_timetable`.
  - `test_reconfigure_adds_exit` and `test_reconfigure_clears_exit` (exit keys removed, `unique_id` ends with `_`).
  - `test_same_run_two_exits_allowed` (same boarding run, different exit stops → two subentries).
- [ ] **Step 2: Run** `uv run pytest tests/test_config_flow.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement the flow** and the en/de strings (steps `exit` and `exit_stop` with descriptions, the two new errors, the new attribute names).
- [ ] **Step 4: Run** `uv run pytest -q`, plus the en/de key parity check and ruff. Expected: all pass.
- [ ] **Step 5: Commit** `feat(config): exit stop step`.

### Task 6: Blueprint message, docs, version

**Files:**
- Modify: `blueprints/automation/vrn_monitor/delay_notification.yaml`, `README.md`, `custom_components/vrn_monitor/manifest.json`
- Test: `tests/test_blueprint.py`

- [ ] **Step 1: Write failing test** `test_message_with_exit`: state `delayed`, `delay_min` 4, `exit_stop` "Mannheim, Hbf", `arrival_estimated` "…T10:59:00+01:00" → message `"Ankunft Mannheim, Hbf ca. 10:59 (+4 min)"`; the title is unchanged. The existing `test_message_renders` stays as it is (no exit stop).
- [ ] **Step 2: Run** `uv run pytest tests/test_blueprint.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the message template, the README changes listed in the spec's Docs section, and `"version": "0.2.0"`.
- [ ] **Step 4: Run** the full suite, ruff and the privacy scan. Expected: clean.
- [ ] **Step 5: Commit** `feat: arrival push message, docs, 0.2.0`.

### Task 7: Live verification and release

- [ ] **Step 1:** Follow one real run with realtime from the window start until its arrival. Record the departure DM at the boarding stop and the arrival DM at the exit stop every 2.5 min (scratch script, not committed). Confirm three things: arrival estimates appear at the exit stop when departure estimates appear, the run stays in the arrival list until it arrives, and it then drops out. Write any deviation back into the spec and fix the code test-first before continuing.
- [ ] **Step 2:** Add the confirmed behaviour to the README's API findings.
- [ ] **Step 3:** Push, wait for CI to pass (hassfest, HACS, tests), then `gh release create v0.2.0`.
