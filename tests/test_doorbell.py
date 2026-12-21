"""The doorbell action works on a device with no SIP account."""

from unittest.mock import patch

from homeassistant.components.camera import Image

from .conftest import BASE


async def test_doorbell_action(hass, init_integration, aioclient_mock):
    camera = "camera.front"
    hass.states.async_set(camera, "idle")
    headers = {"Content-Type": "application/json"}
    aioclient_mock.post(f"{BASE}/doorbell", json={"session": "abc"}, headers=headers)
    aioclient_mock.post(
        f"{BASE}/doorbell?session=abc", json={"session": ""}, headers=headers
    )
    with patch(
        "custom_components.dashboard_assistant.doorbell.async_get_image",
        return_value=Image("image/jpeg", b"frame"),
    ) as get_image:
        await hass.services.async_call(
            "dashboard_assistant",
            "show_doorbell",
            {"config_entry_id": init_integration.entry_id, "camera_entity_id": camera},
            blocking=True,
        )
        await hass.async_block_till_done()
        get_image.assert_awaited_once()
        assert get_image.await_args.args[1] == camera
        assert aioclient_mock.mock_calls[-1][2] == b"frame"
