"""The Bluetooth proxy: a switch, and the device as one more of Home
Assistant's Bluetooth adapters while it is on."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.dashboard_assistant.const import DOMAIN

from .conftest import BASE, setup_device
from .test_commands import DEVICE_SLUG, last_request_json

ADAPTER = "AA:BB:CC:DD:EE:01"
SENSOR = "11:22:33:44:55:66"
SWITCH = f"switch.{DEVICE_SLUG}_bluetooth_proxy"

# The stream as the device sends it: the adapter first, then advertisements.
STREAM = (
    f'event: adapter\ndata: {{"address": "{ADAPTER}"}}\n\n'
    ": keep-alive\n\n"
    "data: "
    + json.dumps(
        {
            "address": SENSOR,
            "rssi": -61,
            "name": "ATC_1234",
            "service_uuids": ["0000181a-0000-1000-8000-00805f9b34fb"],
            "manufacturer_data": {"76": "0215"},
            "service_data": {"0000181a-0000-1000-8000-00805f9b34fb": "01ff"},
            "tx_power": -4,
        }
    )
    + "\n\n"
)


def with_proxy(info: dict[str, Any], state: dict[str, Any], on: bool) -> None:
    info["has_bluetooth_proxy"] = True
    state["bluetooth"] = {"on": on, "adapter": ADAPTER, "scanning": False}


async def test_no_switch_on_a_device_without_the_proxy(
    hass: HomeAssistant, init_integration: Any
) -> None:
    assert hass.states.get(SWITCH) is None


async def test_the_switch_turns_the_proxy_on_and_off(
    hass: HomeAssistant, aioclient_mock: Any, device_info: Any, device_state: Any
) -> None:
    with_proxy(device_info, device_state, on=False)
    await setup_device(hass, aioclient_mock, device_info, device_state)
    assert hass.states.get(SWITCH).state == "off"
    aioclient_mock.post(
        f"{BASE}/bluetooth",
        json=device_state,
        headers={"Content-Type": "application/json"},
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    assert last_request_json(aioclient_mock) == {"on": True}
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    assert last_request_json(aioclient_mock) == {"on": False}


async def test_advertisements_reach_home_assistant_while_the_proxy_is_on(
    hass: HomeAssistant, aioclient_mock: Any, device_info: Any, device_state: Any
) -> None:
    with_proxy(device_info, device_state, on=True)
    aioclient_mock.get(
        f"{BASE}/bluetooth/advertisements",
        text=STREAM,
        headers={"Content-Type": "text/event-stream"},
    )
    entry = await setup_device(hass, aioclient_mock, device_info, device_state)
    await hass.async_block_till_done()

    scanner = bluetooth.async_scanner_by_source(hass, ADAPTER)
    assert scanner is not None and not scanner.connectable
    info = bluetooth.async_last_service_info(hass, SENSOR, connectable=False)
    assert info is not None
    assert info.source == ADAPTER
    assert info.rssi == -61
    assert info.name == "ATC_1234"
    assert info.manufacturer_data == {76: b"\x02\x15"}
    assert info.service_data == {"0000181a-0000-1000-8000-00805f9b34fb": b"\x01\xff"}
    assert info.service_uuids == ["0000181a-0000-1000-8000-00805f9b34fb"]
    assert info.tx_power == -4

    # Home Assistant lists it with its Bluetooth adapters, as this device.
    device = dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, device_info["node_id"])}
    )
    adapters = hass.config_entries.async_entries("bluetooth")
    assert [a.data for a in adapters if a.data.get("source") == ADAPTER] == [
        {
            "source": ADAPTER,
            "source_domain": DOMAIN,
            "source_model": "Dashboard Assistant",
            "source_config_entry_id": entry.entry_id,
            "source_device_id": device.id,
        }
    ]

    # Off: the scanner goes, with what it heard.
    device_state["bluetooth"]["on"] = False
    entry.runtime_data.async_set_updated_data(device_state)
    await hass.async_block_till_done()
    assert bluetooth.async_scanner_by_source(hass, ADAPTER) is None


async def test_unloading_takes_the_scanner_away(
    hass: HomeAssistant, aioclient_mock: Any, device_info: Any, device_state: Any
) -> None:
    with_proxy(device_info, device_state, on=True)
    aioclient_mock.get(
        f"{BASE}/bluetooth/advertisements",
        text=STREAM,
        headers={"Content-Type": "text/event-stream"},
    )
    entry = await setup_device(hass, aioclient_mock, device_info, device_state)
    await hass.async_block_till_done()
    assert bluetooth.async_scanner_by_source(hass, ADAPTER) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert bluetooth.async_scanner_by_source(hass, ADAPTER) is None
