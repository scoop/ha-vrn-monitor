"""Polls the departure monitor of every stop that has a trip inside its check window."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import VrnApiError, VrnClient
from .const import (
    CONF_ACTIVE_ENTITY,
    CONF_DAYS,
    CONF_DEPARTURE,
    CONF_LINE,
    CONF_PLATFORM,
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_WINDOW,
    DEFAULT_WINDOW,
    DOMAIN,
    LOGGER,
    SUBENTRY_TRIP,
    UPDATE_INTERVAL,
)
from .vrn import Trip, in_window, parse_departure

type VrnConfigEntry = ConfigEntry[VrnCoordinator]


@dataclass
class VrnData:
    now: datetime
    active: bool
    departures: dict[str, dict] = field(default_factory=dict)  # stop_id -> DM response
    errors: dict[str, str] = field(default_factory=dict)  # stop_id -> error message


def trip_from_subentry(data: dict) -> Trip:
    return Trip(
        stop_id=data[CONF_STOP_ID],
        stop_name=data[CONF_STOP_NAME],
        line=data[CONF_LINE],
        platform=data[CONF_PLATFORM],
        departure=parse_departure(data[CONF_DEPARTURE]),
        days=tuple(data[CONF_DAYS]),
    )


class VrnCoordinator(DataUpdateCoordinator[VrnData]):
    config_entry: VrnConfigEntry

    def __init__(self, hass: HomeAssistant, entry: VrnConfigEntry, client: VrnClient) -> None:
        super().__init__(hass, LOGGER, name=DOMAIN, config_entry=entry, update_interval=UPDATE_INTERVAL)
        self.client = client
        self.trips: dict[str, Trip] = {
            sub.subentry_id: trip_from_subentry(dict(sub.data))
            for sub in entry.get_subentries_of_type(SUBENTRY_TRIP)
        }

    @property
    def window_min(self) -> int:
        return int(self.config_entry.options.get(CONF_WINDOW, DEFAULT_WINDOW))

    def _active(self) -> bool:
        """Holiday hook: if an entity is configured and it is 'off', nothing is checked."""
        entity_id = self.config_entry.options.get(CONF_ACTIVE_ENTITY)
        if not entity_id:
            return True
        state = self.hass.states.get(entity_id)
        return state is None or state.state != STATE_OFF

    async def _async_update_data(self) -> VrnData:
        data = VrnData(now=dt_util.now(), active=self._active())
        if not data.active:
            return data
        stops = sorted({t.stop_id for t in self.trips.values() if in_window(t, data.now, self.window_min)})
        results = await asyncio.gather(*(self.client.departures(s) for s in stops), return_exceptions=True)
        for stop_id, res in zip(stops, results, strict=True):
            if isinstance(res, VrnApiError):
                data.errors[stop_id] = str(res)
            elif isinstance(res, BaseException):
                raise res
            else:
                data.departures[stop_id] = res
        return data
