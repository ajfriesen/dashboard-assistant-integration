"""Diagnostic and telemetry sensors."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import INTERCOM_STATES
from .coordinator import DashboardAssistantConfigEntry, DashboardAssistantCoordinator
from .entity import DashboardAssistantEntity


@dataclass(frozen=True, kw_only=True)
class DashboardAssistantSensorDescription(SensorEntityDescription):
    """Describes a sensor and how to read it from the snapshot."""

    value_fn: Callable[[dict[str, Any]], StateType]
    # Optional: extra state attributes derived from the snapshot (e.g. a list the
    # scalar state can't hold, like the full generation history).
    attr_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None


SENSORS: tuple[DashboardAssistantSensorDescription, ...] = (
    DashboardAssistantSensorDescription(
        key="last_touch",
        translation_key="last_touch",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:gesture-tap",
        value_fn=lambda s: s["touch_seconds"],
    ),
    DashboardAssistantSensorDescription(
        key="mem_total",
        translation_key="memory_total",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        icon="mdi:memory",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["memory"]["total_mib"],
    ),
    DashboardAssistantSensorDescription(
        key="mem_used",
        translation_key="memory_used",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:memory",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["memory"]["used_mib"],
    ),
    # Swap: zram (compressed RAM) fills first, the swap file on flash only once
    # zram is full, so the swap file's use is how often the device ran out of
    # memory it could compress. Diagnostic, for working out whether a board has
    # enough RAM.
    DashboardAssistantSensorDescription(
        key="zram_used",
        translation_key="zram_used",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:memory",
        value_fn=lambda s: s["swap"]["zram_used_mib"],
    ),
    DashboardAssistantSensorDescription(
        key="swap_file_used",
        translation_key="swap_file_used",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:harddisk",
        value_fn=lambda s: s["swap"]["file_used_mib"],
    ),
    DashboardAssistantSensorDescription(
        key="swapped_out",
        translation_key="swapped_out",
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:swap-horizontal",
        value_fn=lambda s: s["swap"]["swapped_out_mib"],
    ),
    DashboardAssistantSensorDescription(
        key="oom_kills",
        translation_key="oom_kills",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:skull-crossbones",
        value_fn=lambda s: s["swap"]["oom_kills"],
    ),
    DashboardAssistantSensorDescription(
        key="disk_total",
        translation_key="storage_total",
        native_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        icon="mdi:harddisk",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["disk"]["total_gib"],
    ),
    DashboardAssistantSensorDescription(
        key="disk_used",
        translation_key="storage_used",
        native_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:harddisk",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["disk"]["used_gib"],
    ),
    DashboardAssistantSensorDescription(
        key="generations",
        translation_key="generations",
        native_unit_of_measurement="generations",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:layers-triple",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["generations"],
    ),
    DashboardAssistantSensorDescription(
        key="generation",
        translation_key="os_generation",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:tag-text",
        # State is the current generation's NixOS label (the tag it was built
        # from); attributes carry every bootable generation so you can see the
        # history — number, date, label, and which one is current.
        value_fn=lambda s: s.get("generation") or None,
        attr_fn=lambda s: {"generations": s.get("generation_list") or []},
    ),
    DashboardAssistantSensorDescription(
        key="ip",
        translation_key="ip_address",
        icon="mdi:ip-network",
        value_fn=lambda s: s["host"]["ip"] or None,
    ),
    DashboardAssistantSensorDescription(
        key="uptime",
        translation_key="uptime",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:clock-outline",
        value_fn=lambda s: s["host"]["uptime"],
    ),
    DashboardAssistantSensorDescription(
        key="cpu",
        translation_key="cpu_usage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:cpu-64-bit",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s["host"]["cpu"],
    ),
    DashboardAssistantSensorDescription(
        key="hostname",
        translation_key="hostname",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:server",
        value_fn=lambda s: s["device"]["hostname"] or None,
    ),
    DashboardAssistantSensorDescription(
        key="model",
        translation_key="model",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:chip",
        value_fn=lambda s: s["device"]["model"] or None,
    ),
    DashboardAssistantSensorDescription(
        key="serial",
        translation_key="serial_number",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:barcode",
        value_fn=lambda s: s["device"]["serial"] or None,
    ),
)

BATTERY_SENSOR = DashboardAssistantSensorDescription(
    key="battery",
    translation_key="battery",
    native_unit_of_measurement=PERCENTAGE,
    device_class=SensorDeviceClass.BATTERY,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda s: s["battery"]["level"],
)

TEMPERATURE_SENSOR = DashboardAssistantSensorDescription(
    key="temperature",
    translation_key="temperature",
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    value_fn=lambda s: s["temperature"]["celsius"],
)


def _license_state(s: dict[str, Any]) -> str:
    """none: no key; active: the device is licensed; inactive: a key the
    license server refused, or whose grant ran out."""
    license = s["license"]
    if not license.get("key_set"):
        return "none"
    return "active" if license.get("licensed") else "inactive"


LICENSE_SENSOR = DashboardAssistantSensorDescription(
    key="license",
    translation_key="license",
    device_class=SensorDeviceClass.ENUM,
    options=["none", "active", "inactive"],
    entity_category=EntityCategory.DIAGNOSTIC,
    icon="mdi:license",
    value_fn=_license_state,
    # The snapshot's license section as it is: only the key's last characters.
    attr_fn=lambda s: {
        k: v
        for k in ("key", "licensed", "valid_until", "checked_at", "last_error")
        if (v := s["license"].get(k)) not in (None, "")
    },
)


def _intercom_state(s: dict[str, Any]) -> str | None:
    """The intercom's status; a state a newer OS added is unknown here."""
    state = s["intercom"].get("state")
    return state if state in INTERCOM_STATES else None


INTERCOM_SENSOR = DashboardAssistantSensorDescription(
    key="intercom_status",
    translation_key="intercom_status",
    device_class=SensorDeviceClass.ENUM,
    options=INTERCOM_STATES,
    icon="mdi:phone-ring",
    value_fn=_intercom_state,
    # Who calls, while a call rings or is under way: by name and number, and
    # whether it is the door station ringing (ring) or anyone else.
    attr_fn=lambda s: (
        {
            "caller": caller,
            "number": s["intercom"].get("number") or "",
            "ring": s["intercom"].get("ring") is True,
        }
        if (caller := s["intercom"].get("caller"))
        else {}
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DashboardAssistantConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors, adding battery/temperature only where the hardware has them."""
    coordinator = entry.runtime_data
    descriptions = list(SENSORS)
    # .get chains rather than indexing: an older daemon's snapshot may not carry
    # these keys at all, and a KeyError here aborts the whole platform.
    if coordinator.info.get("has_battery") or coordinator.data.get("battery", {}).get(
        "present"
    ):
        descriptions.append(BATTERY_SENSOR)
    if coordinator.info.get("has_temperature") or coordinator.data.get(
        "temperature", {}
    ).get("present"):
        descriptions.append(TEMPERATURE_SENSOR)
    # An OS without the license check reports no license section.
    if isinstance(coordinator.data.get("license"), dict):
        descriptions.append(LICENSE_SENSOR)
    if isinstance(coordinator.data.get("intercom"), dict):
        descriptions.append(INTERCOM_SENSOR)
    async_add_entities(
        DashboardAssistantSensor(coordinator, description)
        for description in descriptions
    )


class DashboardAssistantSensor(DashboardAssistantEntity, SensorEntity):
    """A read-only value from the snapshot."""

    entity_description: DashboardAssistantSensorDescription

    def __init__(
        self,
        coordinator: DashboardAssistantCoordinator,
        description: DashboardAssistantSensorDescription,
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.attr_fn is None:
            return None
        return self.entity_description.attr_fn(self.data)
