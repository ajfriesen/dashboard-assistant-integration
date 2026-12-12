"""The intercom's events: one for each ring, one for each call from anyone else."""

from __future__ import annotations

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import DashboardAssistantConfigEntry, DashboardAssistantCoordinator
from .entity import DashboardAssistantEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DashboardAssistantConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the ring and the call on a device with the intercom."""
    coordinator = entry.runtime_data
    if isinstance(coordinator.data.get("intercom"), dict):
        async_add_entities([RingEvent(coordinator), CallEvent(coordinator)])


class _CountedEvent(DashboardAssistantEntity, EventEntity):
    """Fires its one event type when the device's count of it goes up.

    The count rather than the state (the OS repo's docs/adr/0023): one that
    comes and goes between two snapshots is not lost, and a snapshot repeated
    mid-call does not fire twice. It counts from where the device was when
    Home Assistant set it up, so the ones before that fire nothing. A count
    that goes down is a device that starts again from 0, reflashed: nothing
    fires, and counting goes on from there.
    """

    # The snapshot's count, and the one event type fired.
    _count_key: str
    _event: str

    def __init__(self, coordinator: DashboardAssistantCoordinator) -> None:
        super().__init__(coordinator, self._event)
        self._attr_translation_key = self._event
        self._attr_event_types = [self._event]
        self._seen = self._count()

    def _count(self) -> int:
        intercom = (self.coordinator.data or {}).get("intercom") or {}
        return int(intercom.get(self._count_key) or 0)

    @callback
    def _handle_coordinator_update(self) -> None:
        count = self._count()
        if count > self._seen:
            intercom = self.coordinator.data.get("intercom") or {}
            # Who called, while the snapshot still shows the call.
            who = {k: intercom[k] for k in ("caller", "number") if intercom.get(k)}
            self._trigger_event(self._event, who or None)
        self._seen = count
        super()._handle_coordinator_update()


class RingEvent(_CountedEvent):
    """Fires ``ring`` when the door station rings."""

    _count_key = "rings"
    _event = "ring"
    # Home Assistant's class for a doorbell, which is how dashboards and
    # automations recognise one.
    _attr_device_class = EventDeviceClass.DOORBELL


class CallEvent(_CountedEvent):
    """Fires ``call`` when anyone but the door station calls: another indoor
    station or a phone on the same registrar. No doorbell, so nothing that
    announces the door goes off for it."""

    _count_key = "calls"
    _event = "call"
