"""Page, display-rotation, audio output and input, voice assistant, screen saver,
and OS version selectors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.assist_pipeline import (
    AssistPipelineSelect,
    VadSensitivitySelect,
)
from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import DashboardAssistantConfigEntry
from .entity import DashboardAssistantEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DashboardAssistantConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the page, rotation, and version selectors."""
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = [
        PageSelect(coordinator),
        RotationSelect(coordinator),
    ]
    if "screensaver" in coordinator.data:
        entities.append(ScreensaverSelect(coordinator))
    # No audio stack, or an OS build from before the selects: create nothing.
    if "audio" in coordinator.data:
        entities += [
            AudioSelect(coordinator, "output", "mdi:speaker"),
            AudioSelect(coordinator, "input", "mdi:microphone"),
        ]
    if "voice" in coordinator.data:
        entities += [
            VoicePipelineSelect(hass, coordinator),
            VoiceVadSensitivitySelect(hass, coordinator),
            WakeWordSensitivitySelect(coordinator),
        ]
    # The version picker only makes sense where the image can apply switches,
    # matching how the update entity gates its Install button. .get chain: a
    # daemon that reports no "update" block must not abort the platform.
    if coordinator.data.get("update", {}).get("installable"):
        entities.append(TargetVersionSelect(coordinator))
    async_add_entities(entities)


class PageSelect(DashboardAssistantEntity, SelectEntity):
    """Jump the kiosk to one of the configured pages."""

    _attr_translation_key = "page"
    _attr_icon = "mdi:web"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "page")

    @property
    def options(self) -> list[str]:
        return list(self.data["page"]["options"])

    @property
    def current_option(self) -> str | None:
        return self.data["page"]["current"] or None

    async def async_select_option(self, option: str) -> None:
        snapshot = await self.coordinator.client.async_set_page(select=option)
        await self._run_command(snapshot)


class RotationSelect(DashboardAssistantEntity, SelectEntity):
    """Rotate the kiosk display to one of 0/90/180/270°.

    The daemon reports the current angle and the supported angles as integer
    degrees (see daemon/rotation.go); we render them with a degree sign for the
    dropdown and strip it back to an int when a choice is picked.
    """

    _attr_translation_key = "rotation"
    _attr_icon = "mdi:screen-rotation"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "rotation")

    @property
    def options(self) -> list[str]:
        return [f"{deg}°" for deg in self.data["rotation"]["options"]]

    @property
    def current_option(self) -> str | None:
        return f"{self.data['rotation']['current']}°"

    async def async_select_option(self, option: str) -> None:
        degrees = int(option.rstrip("°"))
        snapshot = await self.coordinator.client.async_set_rotation(degrees)
        await self._run_command(snapshot)


class AudioSelect(DashboardAssistantEntity, SelectEntity):
    """One side of the device's sound: the output (PipeWire's default sink,
    which the Sendspin player and sound from the dashboard play to) or the
    input (its default source, which a voice assistant records from).

    The device lists each sink or source as a node name (what it takes back)
    and a description (what a person reads). The dropdown shows descriptions;
    two with the same one get their node name added, so they stay apart.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, side: str, icon: str) -> None:
        super().__init__(coordinator, f"audio_{side}")
        self._side = side
        self._attr_translation_key = f"audio_{side}"
        self._attr_icon = icon

    def _labels(self) -> dict[str, str]:
        """Label shown in the dropdown, by node name."""
        devices = self.data["audio"][self._side]["options"]
        counts: dict[str, int] = {}
        for device in devices:
            counts[device["description"]] = counts.get(device["description"], 0) + 1
        return {
            device["name"]: device["description"]
            if counts[device["description"]] == 1
            else f"{device['description']} ({device['name']})"
            for device in devices
        }

    @property
    def available(self) -> bool:
        # Nothing to pick from, e.g. no microphone plugged in.
        return super().available and bool(self.data["audio"][self._side]["options"])

    @property
    def options(self) -> list[str]:
        return list(self._labels().values())

    @property
    def current_option(self) -> str | None:
        return self._labels().get(self.data["audio"][self._side]["current"])

    async def async_select_option(self, option: str) -> None:
        name = next(n for n, label in self._labels().items() if label == option)
        snapshot = await self.coordinator.client.async_set_audio(**{self._side: name})
        await self._run_command(snapshot)


class VoicePipelineSelect(DashboardAssistantEntity, AssistPipelineSelect):
    """Which Assist pipeline the voice assistant uses, as on Home Assistant's
    own Wyoming and ESPHome satellites. Kept by Home Assistant, not the device;
    the satellite finds it by its unique id (assist_satellite.py)."""

    def __init__(self, hass: HomeAssistant, coordinator) -> None:
        DashboardAssistantEntity.__init__(self, coordinator, "pipeline")
        AssistPipelineSelect.__init__(self, hass, DOMAIN, coordinator.node_id)


class VoiceVadSensitivitySelect(DashboardAssistantEntity, VadSensitivitySelect):
    """How long a pause ends the request, as on Home Assistant's own satellites."""

    def __init__(self, hass: HomeAssistant, coordinator) -> None:
        DashboardAssistantEntity.__init__(self, coordinator, "vad_sensitivity")
        VadSensitivitySelect.__init__(self, hass, coordinator.node_id)


# Added to the wake word model's own probability cutoff: below zero it triggers
# more easily, and more often by mistake. "Slightly" is the model as trained.
WAKE_WORD_SENSITIVITIES = {
    "slightly_sensitive": 0.0,
    "moderately_sensitive": -0.05,
    "very_sensitive": -0.10,
}


class WakeWordSensitivitySelect(DashboardAssistantEntity, SelectEntity):
    """How readily the wake word triggers on the device."""

    _attr_translation_key = "wake_word_sensitivity"
    _attr_icon = "mdi:account-voice"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(WAKE_WORD_SENSITIVITIES)

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "wake_word_sensitivity")

    @property
    def current_option(self) -> str | None:
        # The device takes any value in its range; show the nearest option.
        value = float(self.data["voice"].get("sensitivity") or 0)
        return min(
            WAKE_WORD_SENSITIVITIES,
            key=lambda option: abs(WAKE_WORD_SENSITIVITIES[option] - value),
        )

    async def async_select_option(self, option: str) -> None:
        snapshot = await self.coordinator.client.async_set_voice(
            sensitivity=WAKE_WORD_SENSITIVITIES[option]
        )
        await self._run_command(snapshot)


class ScreensaverSelect(DashboardAssistantEntity, SelectEntity):
    """Which screen saver to show. The options are whatever the OS ships
    (daemon/web/screensavers/), so new ones appear without an integration change.
    Picking one while a saver is showing swaps it in straight away."""

    _attr_translation_key = "screen_saver_style"
    _attr_icon = "mdi:monitor-star"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "screensaver_style")

    @property
    def options(self) -> list[str]:
        return list(self.data["screensaver"]["options"])

    @property
    def current_option(self) -> str | None:
        return self.data["screensaver"]["current"] or None

    async def async_select_option(self, option: str) -> None:
        snapshot = await self.coordinator.client.async_set_screensaver(name=option)
        await self._run_command(snapshot)


def _strip_v(tag: str) -> str:
    """Drop a single leading v/V so a tag compares against the plain installed
    version the daemon reports (mirrors normalizeVersion in daemon/update.go)."""
    if len(tag) > 1 and tag[0] in ("v", "V"):
        return tag[1:]
    return tag


class TargetVersionSelect(DashboardAssistantEntity, SelectEntity):
    """Install any released OS version, newer or older, from a single dropdown.

    The daemon reports the recent releases (stable and prerelease) as
    ``update.available`` — each an ``{tag, name, prerelease}`` entry, newest
    first (see daemon/update.go). We render one option per release, marking
    prereleases, and install the picked tag immediately. Downgrades are allowed:
    the list is not filtered by the installed version, and NixOS switches to the
    chosen tag either way (a bad image is caught by boot-assessment rollback).
    """

    _attr_translation_key = "target_version"
    _attr_icon = "mdi:package-variant"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "target_version")

    @property
    def _available(self) -> list[dict[str, Any]]:
        return self.data["update"].get("available") or []

    def _label(self, entry: dict[str, Any]) -> str:
        """A unique, stable dropdown label for a release (tags are unique)."""
        tag = entry.get("tag", "")
        return f"{tag} (pre-release)" if entry.get("prerelease") else tag

    @property
    def options(self) -> list[str]:
        return [self._label(entry) for entry in self._available]

    @property
    def current_option(self) -> str | None:
        installed = self.data["update"].get("installed_version")
        for entry in self._available:
            if _strip_v(entry.get("tag", "")) == installed:
                return self._label(entry)
        return None

    async def async_select_option(self, option: str) -> None:
        # Map the chosen label back to its exact tag; ignore an unknown label
        # rather than guessing a ref to build.
        tag = next(
            (e.get("tag") for e in self._available if self._label(e) == option),
            None,
        )
        if tag is None:
            return
        await self.coordinator.client.async_install_version(tag)
        await self.coordinator.async_request_refresh()
