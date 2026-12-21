"""Home Assistant supplies the weather clock only when selected."""

from typing import Any

from homeassistant.core import HomeAssistant

from .conftest import BASE, setup_device
from .test_commands import last_request_json


async def test_weather_selection(
    hass: HomeAssistant, aioclient_mock: Any, device_info: Any, device_state: Any
) -> None:
    device_state["screensaver"]["options"].append("weather")
    hass.states.async_set(
        "weather.forecast_home", "snowy", {"temperature": 0, "temperature_unit": "°C"}
    )
    entry = await setup_device(hass, aioclient_mock, device_info, device_state)
    aioclient_mock.post(
        f"{BASE}/screensaver",
        json=device_state,
        headers={"Content-Type": "application/json"},
    )
    device_state["screensaver"]["current"] = "weather"
    entry.runtime_data.async_set_updated_data(device_state)
    await hass.async_block_till_done()
    assert last_request_json(aioclient_mock) == {
        "weather": {"condition": "snowy", "temperature": 0, "unit": "°C"}
    }
