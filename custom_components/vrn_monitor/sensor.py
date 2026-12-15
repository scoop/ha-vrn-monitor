"""One status sensor per trip."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, SUBENTRY_TRIP
from .coordinator import VrnConfigEntry, VrnCoordinator
from .vrn import STATUSES, trip_status


async def async_setup_entry(
    hass: HomeAssistant, entry: VrnConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    for subentry in entry.get_subentries_of_type(SUBENTRY_TRIP):
        async_add_entities([VrnTripSensor(coordinator, subentry)], config_subentry_id=subentry.subentry_id)


class VrnTripSensor(CoordinatorEntity[VrnCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUSES
    # change on every poll; keep them out of the recorder
    _unrecorded_attributes = frozenset({"checked_at", "hints"})

    def __init__(self, coordinator: VrnCoordinator, subentry: ConfigSubentry) -> None:
        super().__init__(coordinator)
        self._subentry_id = subentry.subentry_id
        trip = coordinator.trips[subentry.subentry_id]
        self._attr_unique_id = f"{subentry.subentry_id}_status"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="VRN",
            model=f"{trip.line} · {trip.stop_name} ({trip.platform})",
            entry_type=DeviceEntryType.SERVICE,
        )

    def _status(self) -> dict[str, Any]:
        data = self.coordinator.data
        trip = self.coordinator.trips[self._subentry_id]
        return trip_status(
            trip,
            data.now,
            window_min=self.coordinator.window_min,
            active=data.active,
            dm=data.departures.get(trip.stop_id),
            error=data.errors.get(trip.stop_id),
        )

    @property
    def native_value(self) -> str:
        return self._status()["status"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = self._status()
        attrs.pop("status")
        return attrs
