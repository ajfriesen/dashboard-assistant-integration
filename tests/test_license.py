"""The license key: entered under Configure, shown as a sensor, needed for voice.

The device keeps the key and checks it with the license server before it
answers (the OS repo's docs/adr/0021), so the form sends what the user typed
and shows the license server's reason when it refuses. The snapshot's
``license`` section never holds the whole key, only its last characters. A
device whose OS has no license check reports no ``license`` section, and gets
neither the menu entry nor the sensor.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError

from .conftest import BASE, setup_device
from .test_options_flow import _setup
from .test_voice import VOICE_SWITCH, with_voice

LICENSE_SENSOR = "sensor.dashboard_assistant_d7bbb4_license"
KEY = "N5MHD-GCHLA-FHETO-TFD8I-II8YZ"
LICENSED = {
    "key_set": True,
    "key": "II8YZ",
    "features": ["voice"],
    "valid_until": "2027-01-07T15:41:04Z",
    "checked_at": "2026-12-08T15:41:04Z",
}


def with_license(snapshot: dict[str, Any], **license: Any) -> dict[str, Any]:
    return {**snapshot, "license": {"key_set": False, "features": [], **license}}


def _license_writes(aioclient_mock: Any) -> list[dict[str, Any]]:
    return [
        json.loads(data) if isinstance(data, (str, bytes)) else dict(data)
        for method, url, data, _ in aioclient_mock.mock_calls
        if method == "POST" and str(url).endswith("/license")
    ]


async def _open_license(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "license"}
    )


async def test_a_device_with_a_license_check_offers_it_in_the_menu(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Even without a region: an OS with a license check but no region gets a
    menu rather than going straight to its pages."""
    entry = await _setup(hass, aioclient_mock, device_info, with_license(device_state))

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pages", "license"]


async def test_the_menu_lists_license_after_region(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_license(
        {**device_state, "region": {"timezone": "UTC", "locale": "en-US"}}
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["menu_options"] == ["pages", "region", "license"]


async def test_the_form_shows_the_license_the_device_has(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_license(device_state, **LICENSED)
    entry = await _setup(hass, aioclient_mock, device_info, state)

    result = await _open_license(hass, entry)

    assert result["step_id"] == "license"
    assert result["description_placeholders"]["current"] == (
        "key ending in II8YZ, valid until 2027-01-07"
    )


async def test_the_form_says_when_there_is_no_key(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_license(device_state))

    result = await _open_license(hass, entry)

    assert result["description_placeholders"]["current"] == "none"
    # hassfest refuses URLs in strings.json: the link is a placeholder.
    assert result["description_placeholders"]["sponsor_url"] == (
        "https://dashboardassistant.org/sponsor/"
    )


async def test_entering_a_key_sends_it_to_the_device(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Pasted keys often carry spaces; the device gets the key alone. Its
    answer is the new snapshot, so the sensor shows the license at once."""
    state = with_license(device_state)
    entry = await _setup(hass, aioclient_mock, device_info, state)
    aioclient_mock.post(
        f"{BASE}/license",
        json=with_license(device_state, **LICENSED),
        headers={"Content-Type": "application/json"},
    )

    result = await _open_license(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"license_key": f"  {KEY}\n"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _license_writes(aioclient_mock) == [{"key": KEY}]
    await hass.async_block_till_done()
    assert hass.states.get(LICENSE_SENSOR).state == "active"


async def test_a_refused_key_shows_the_license_servers_reason(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_license(device_state))
    aioclient_mock.post(
        f"{BASE}/license", status=400, text="license: Activation limit reached\n"
    )

    result = await _open_license(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"license_key": KEY}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"license_key": "license_rejected"}
    assert result["description_placeholders"]["reason"] == (
        "license: Activation limit reached"
    )


async def test_an_unreachable_license_server_is_its_own_error(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_license(device_state))
    aioclient_mock.post(f"{BASE}/license", status=502, text="no answer")

    result = await _open_license(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"license_key": KEY}
    )

    assert result["errors"] == {"base": "license_server_unreachable"}


async def test_an_empty_field_leaves_the_key_alone(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """The field never shows the key the device has, so an empty field is
    "no change", not "remove it"."""
    entry = await _setup(
        hass, aioclient_mock, device_info, with_license(device_state, **LICENSED)
    )

    result = await _open_license(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"license_key": "  "}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _license_writes(aioclient_mock) == []


async def test_removing_the_key(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(
        hass, aioclient_mock, device_info, with_license(device_state, **LICENSED)
    )
    aioclient_mock.post(
        f"{BASE}/license",
        json=with_license(device_state),
        headers={"Content-Type": "application/json"},
    )

    result = await _open_license(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"license_key": "", "remove_license": True}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _license_writes(aioclient_mock) == [{"key": ""}]


@pytest.mark.parametrize(
    ("license", "state"),
    [
        ({}, "none"),
        (LICENSED, "active"),
        # The key is set, but the license server refused it or the grant ran
        # out: the device has no features.
        (
            {
                "key_set": True,
                "key": "II8YZ",
                "last_error": "the license key is expired",
            },
            "inactive",
        ),
    ],
)
async def test_the_license_sensor(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
    license: dict[str, Any],
    state: str,
) -> None:
    await setup_device(
        hass, aioclient_mock, device_info, with_license(device_state, **license)
    )

    sensor = hass.states.get(LICENSE_SENSOR)

    assert sensor.state == state
    assert "key" not in sensor.attributes or sensor.attributes["key"] == "II8YZ"
    if state == "active":
        assert sensor.attributes["features"] == ["voice"]
        assert sensor.attributes["valid_until"] == "2027-01-07T15:41:04Z"
    if state == "inactive":
        assert sensor.attributes["last_error"] == "the license key is expired"


async def test_an_older_device_has_no_license_sensor(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    await setup_device(hass, aioclient_mock, device_info, device_state)

    assert hass.states.get(LICENSE_SENSOR) is None


async def test_voice_without_a_license_says_where_to_enter_one(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """The device would answer 403; the switch says what to do instead and
    doesn't ask it."""
    state = with_license(with_voice(device_state, licensed=False))
    await setup_device(hass, aioclient_mock, {**device_info, "has_voice": True}, state)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": VOICE_SWITCH}, blocking=True
        )

    assert err.value.translation_key == "voice_needs_license"
    assert not [c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/voice")]
