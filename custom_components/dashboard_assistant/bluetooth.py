"""The Bluetooth proxy: while it is on, the device is one more of Home
Assistant's Bluetooth adapters.

The device scans with BlueZ and streams each advertisement it hears
(/api/ha/bluetooth/advertisements). Here they go to a remote scanner, the way
Shelly and ESPHome devices hand theirs over, so every Bluetooth integration in
Home Assistant sees the sensors near the device. Passive only for now: the
scanner cannot connect to a device.
"""

from __future__ import annotations

import asyncio
from typing import Any

from bluetooth_data_tools import monotonic_time_coarse
from homeassistant.components.bluetooth import (
    BaseHaRemoteScanner,
    async_register_scanner,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .api import DashboardAssistantAuthError
from .const import DOMAIN, LOGGER
from .coordinator import DashboardAssistantConfigEntry


class DashboardAssistantScanner(BaseHaRemoteScanner):
    """The advertisements the device's adapter hears."""

    @callback
    def async_on_advertisement(self, advert: dict[str, Any]) -> None:
        """Hand one advertisement from the stream to Home Assistant."""
        self._async_on_advertisement(
            advert["address"].upper(),
            advert["rssi"],
            advert.get("name") or None,
            advert.get("service_uuids") or [],
            {
                uuid: bytes.fromhex(data)
                for uuid, data in (advert.get("service_data") or {}).items()
            },
            {
                int(company): bytes.fromhex(data)
                for company, data in (advert.get("manufacturer_data") or {}).items()
            },
            advert.get("tx_power"),
            {},
            monotonic_time_coarse(),
        )


class BluetoothProxy:
    """Follows the proxy's switch: reads the stream while it is on, and keeps
    the scanner registered until it goes off or the entry unloads."""

    def __init__(
        self, hass: HomeAssistant, entry: DashboardAssistantConfigEntry
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._task: asyncio.Task[None] | None = None
        self._scanner: DashboardAssistantScanner | None = None
        self._unregister: list[CALLBACK_TYPE] = []

    @callback
    def async_update(self) -> None:
        """Start or stop with the proxy's state in the latest snapshot."""
        proxy = self._entry.runtime_data.data.get("bluetooth") or {}
        if proxy.get("on"):
            if self._task is None:
                self._task = self._entry.async_create_background_task(
                    self._hass, self._run(), f"{DOMAIN}_bluetooth"
                )
        else:
            self.async_stop()

    @callback
    def async_stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._remove_scanner()

    @callback
    def _remove_scanner(self) -> None:
        for unregister in self._unregister:
            unregister()
        self._unregister = []
        self._scanner = None

    @callback
    def _scanner_for(self, address: str) -> DashboardAssistantScanner:
        """The scanner for the adapter the device scans with: Home Assistant
        knows it by the adapter's address, like an ESPHome proxy."""
        source = address.upper()
        if self._scanner is not None and self._scanner.source == source:
            return self._scanner
        self._remove_scanner()
        scanner = DashboardAssistantScanner(source, self._entry.title, None, False)
        device = dr.async_get(self._hass).async_get_device(
            identifiers={(DOMAIN, self._entry.runtime_data.node_id)}
        )
        self._unregister = [
            async_register_scanner(
                self._hass,
                scanner,
                source_domain=DOMAIN,
                source_model="Dashboard Assistant",
                source_config_entry_id=self._entry.entry_id,
                source_device_id=device.id if device else None,
            ),
            scanner.async_setup(),
        ]
        self._scanner = scanner
        return scanner

    async def _run(self) -> None:
        """Read the stream for as long as the proxy is on, reconnecting with
        backoff. The scanner outlives a dropped stream: Home Assistant ages
        out what it heard if the stream stays away."""
        client = self._entry.runtime_data.client
        backoff = 1
        while True:
            try:
                scanner = None
                async for event, data in client.async_stream_advertisements():
                    if event == "adapter":
                        scanner = self._scanner_for(data["address"])
                    elif scanner is not None:
                        scanner.async_on_advertisement(data)
                        backoff = 1
            except DashboardAssistantAuthError:
                LOGGER.warning("The device refused the Bluetooth proxy's stream")
                return
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001
                LOGGER.debug(
                    "Bluetooth proxy stream ended (%s); again in %ss", err, backoff
                )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)
