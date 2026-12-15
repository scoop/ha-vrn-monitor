# Boarding to exit: follow a trip until it arrives

Status: draft for approval, 2026-12-15. Target version 0.2.0.

## Intent

Today a trip is one departure at one stop. The sensor watches it from `window_before_min` before the
departure until the departure (v0.1.1: a little longer while the bus is late) and then goes `inactive`.

People who watch a regular ride, such as a daily commute out and back home, care about something
else: **by when does the rider arrive at the stop where they get off?** On the way out that is "when
are they there", on the way back "when are they home". The sensor should follow the same vehicle
from boarding until it arrives at the exit stop, and its headline information becomes the expected
arrival there.

## Goals

- A trip can have an **exit stop** (optional). With an exit stop, status, `delay_min` and the push are
  about the **arrival at the exit stop**.
- Watching runs from `window_before_min` before the departure until the arrival at the exit stop.
  While the vehicle is late it continues until 3 min after the last arrival estimate, at most 30 min
  after the planned arrival (same rule as the v0.1.1 departure extension, applied to the arrival).
- Departure information stays available as attributes; a cancellation seen at either stop counts.
- Missing realtime is never reported as on time (unchanged rule).
- Trips without an exit stop behave exactly as in v0.1.1.
- Existing trips get an exit stop through the reconfigure flow. Entity IDs, devices and automations
  stay as they are.

## Non-goals

- Transfers and multi-leg journeys. A trip is one vehicle run from boarding stop to exit stop. If the
  exit stop is not on that run, the config flow says so.
- A separate "arrived" state. After the arrival the sensor is `inactive`.
- The trip request endpoint (`XML_TRIP_REQUEST2`), see Approaches.

## Anti-goals

- Reporting `on_time` or a delay from data without realtime. (The trip request does exactly this: see
  findings.)
- Following the wrong vehicle at the exit stop, for example the next run of the same line.

## Constraints

- VRN EFA rapidJSON departure monitor (`XML_DM_REQUEST`) only; 2,500 requests/h; requests are shared
  per (stop, mode) across trips, as today per stop.
- HA >= 2026.9 (`probatio`), config subentries, current code structure (`vrn.py` pure logic,
  `api.py`, `coordinator.py`, `sensor.py`, `config_flow.py`).
- Public repository: no personal stops, lines or times. Fixtures and examples use neutral stops
  (Mannheim). Personal trips are configured only inside Home Assistant.

### Verified API behaviour (live, 2026-12-15)

- Every DM event carries `transportation.properties.tripCode`. The same vehicle run has the same line
  and `tripCode` at every stop it serves (seen at two stops 15 min apart).
- `XML_DM_REQUEST` with `itdDateTimeDepArr=arr` returns **arrivals**: `arrivalTimePlanned`,
  `arrivalTimeEstimated` (absent without realtime), `realtimeStatus` (`MONITORED`, ...), `tripCode`,
  origin and destination of the run. It also lists runs that **end** at the stop, which the departure
  mode does not.
- In the DM, a missing estimate means no realtime. The trip request instead fills
  `departureTimeEstimated` / `arrivalTimeEstimated` with the planned time when there is no realtime
  and carries no marker to tell the difference.
- Departed runs drop out of the departure list; late runs stay in it with their estimate.
- Realtime for a run appears once the vehicle logs on at the run's origin. A run whose origin is the
  boarding stop has no realtime before it departs.
- Not yet verified: that arrival estimates at the exit stop appear at the same time as the departure
  estimates at the boarding stop, and that a run stays in the arrival list until it has arrived. The
  builder verifies this live before release (see Testing).

## Approaches

| | Approach | Trade-off | Decision |
|---|---|---|---|
| A | DM at the boarding stop (departures) + DM at the exit stop (arrivals) | Up to two requests per poll instead of one, shared across trips. Keeps the verified rule "no estimate = no realtime". Needs the planned arrival once, at configuration time. | **Chosen** |
| B | One trip request per trip, boarding stop to exit stop | One request gives departure and arrival, but realtime cannot be told apart from timetable data, so the sensor would show `on_time` without realtime. | Rejected |
| C | Arrival = departure estimate + scheduled ride time | Cheap, but wrong as soon as the run loses time on the way, and no updates after the departure, which is exactly when the arrival matters. | Rejected |

## Design (decided)

### Trip data

Subentry data gets three optional keys:

| Key | Meaning |
|---|---|
| `exit_stop_id` | Stop ID of the exit stop |
| `exit_stop_name` | Its display name |
| `arrival` | Planned arrival at the exit stop, `HH:MM`, taken from the timetable when the trip is configured |

Missing keys mean "no exit stop" (v0.1.1 behaviour). No config entry migration is needed. `Trip` gets
the matching optional fields.

The subentry `unique_id` becomes boarding stop + line + platform + departure **+ exit stop ID** (empty
without one), so two riders on the same run with different exit stops can be watched as two trips.
*(Builder-check call.)* The subentry `unique_id` is only used for the duplicate check; entity unique IDs
are `{subentry_id}_status`, so changing it in the reconfigure flow does not touch entity IDs, devices
or automations.

### Config flow

Add trip: `user` (boarding stop search) → `stop` (pick, if ambiguous) → `trip` (line, platform,
departure, days, title, force) → **`exit`** (new) → done.

- `exit` asks for an optional search text for the exit stop. Empty: no exit stop, the trip is created
  as today.
- Otherwise stop finder → one stop: use it; several: a pick step `exit_stop`; none: error `no_stops`.
- Validation: at the trip's next run, find the boarding event as today and read its line and
  `tripCode`. Query the exit stop in arrival mode at (planned departure − 2 min), find the event with
  the same line and `tripCode` whose planned arrival lies after the departure (within 3 h), and store
  its `arrivalTimePlanned` (local `HH:MM`) as `arrival`.
- Not found: error `exit_not_on_route` ("This trip does not stop at the exit stop."). There is no
  force for the exit stop, because the planned arrival is required. If the trip itself was only saved
  with force (not found in the timetable), an exit stop cannot be validated: error
  `exit_needs_timetable`.
- Default title with an exit stop: `{line} {departure} {stop} → {exit_stop}`.

Reconfigure: the same trip form followed by the same `exit` step, prefilled with the current exit
stop name. Clearing the field removes the exit stop. The boarding stop stays fixed, as today.

### Polling

Per update the coordinator collects the requests it needs and deduplicates them per (stop, mode):

- **Boarding stop, departures**: while the departure part is active, i.e. v0.1.1 `in_window`
  (window start until the departure, extended while the departure is late).
- **Exit stop, arrivals** (trips with an exit stop): from the window start until the arrival window
  end = planned arrival, or while the last arrival estimate is later than planned: that estimate +
  3 min, at most planned arrival + 30 min.
- The coordinator remembers, per trip, the last departure estimate and the last arrival estimate (as
  `last_estimated` does today).
- After the departure the boarding stop is no longer queried for that trip.

### Status, trips with an exit stop

Matching at the exit stop: same line and `arrivalTimePlanned` equal to the stored planned arrival on
the trip's day. (The `tripCode` is only needed to find the planned arrival during configuration.)

In order:

1. `inactive`: holiday switch off, not a trip day, before the window start, or after the arrival
   window end.
2. `api_error`: a request the trip needs at this moment failed.
3. `cancelled`: the boarding event or the exit event is cancelled (`isCancelled`, `TRIP_CANCELLED`, or
   the stop itself cancelled at either stop).
4. `not_found`: before the departure, the boarding event is missing; or the exit event is missing,
   the run has not been seen at the exit stop in an earlier poll of this day, and the planned arrival
   is still ahead. A run that **was** seen at the exit stop and has now dropped out of the arrival list
   has arrived (early arrivals included): `inactive`. After the planned arrival a missing exit event
   also means `inactive`. *(Builder-check call: early arrivals must not show `not_found`.)* The
   coordinator therefore remembers per trip whether the run was seen at the exit stop today.
5. Exit event has `arrivalTimeEstimated`: `delay_min` = (arrival estimate − planned arrival) in whole
   minutes, truncated; `delayed` if >= 1, otherwise `on_time`.
6. Otherwise `no_realtime`, also when the departure already has an estimate.

Attributes: everything from v0.1.1 (`planned` and `estimated` stay the **departure** times), plus
`exit_stop`, `arrival_planned`, `arrival_estimated`, `departure_delay_min`. `delay_min` is the
arrival delay. Without an exit stop the new attributes are `None` and `delay_min` stays the
departure delay.

### Push blueprint

Condition unchanged (it reads state and `delay_min`). Message with an exit stop:

- Title: `{line} {departure HH:MM} ab {stop}`
- Delayed: `Ankunft {exit_stop} ca. {arrival_estimated HH:MM} (+{delay_min} min)`
- Cancelled: `Fällt aus!`

Without an exit stop the message stays as in v0.1.1.

### Docs

README: exit stop in the setup steps, status table and attributes, polling section, blueprint
section, API findings (arrival mode, `tripCode`, trip request has no realtime marker). Translations
en/de for the new steps, errors and attributes.

## Testing

- Record neutral fixtures (Mannheim): a departure DM at a stop A and an arrival DM at a stop B taken
  at the same moment, covering runs that are on time, late, cancelled and without realtime, plus one
  run that ends at B. Record them live with `itdDateTimeDepArr=arr`.
- Unit tests for the status phases in `vrn.py`, the config flow (exit step, ambiguous exit stop, exit
  not on route, forced trip with exit, reconfigure adding and removing the exit stop), and the
  coordinator (one request per (stop, mode), no boarding request after the departure, arrival window
  extension).
- **Live verification before release**, like the first realtime check: follow at least one real run
  from window start to arrival, recording both DMs every 2.5 min, and confirm that arrival estimates
  appear at the exit stop and that the run stays in the arrival list until it arrives.

## Left to the builder

- Module layout and function names; whether the boarding and exit evaluations share code.
- The `limit` for arrival requests and whether to pass `itdTime` for busy exit stops.
- Using `tripCode` at runtime as an extra safety check.
- How an arrival after midnight is handled (arrival earlier than departure means next day).
- Wording of the de/en translations.
