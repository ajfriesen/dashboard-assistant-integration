"""The intercom: the device as the indoor station of a SIP door intercom.

The device registers with the home's registrar (a Fritz!Box, say) and takes
the door station's calls itself (the OS repo's docs/adr/0023). Home Assistant
sees it through the device API like every other app: a switch, the call's
status, an event for each ring and one for each call from anyone else,
buttons for the call, and the SIP account and the door station under
Configure → Intercom. It needs a license, like voice, and a
device whose OS has no intercom reports no ``intercom`` section and gets none
of this.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.dashboard_assistant.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import BASE, setup_device
from .test_license import LICENSED, with_license
from .test_options_flow import _setup

DEVICE_SLUG = "dashboard_assistant_d7bbb4"
SWITCH = f"switch.{DEVICE_SLUG}_intercom"
STATUS = f"sensor.{DEVICE_SLUG}_intercom_status"
RING = f"event.{DEVICE_SLUG}_ring"
CALL = f"event.{DEVICE_SLUG}_call"
ANSWER = f"button.{DEVICE_SLUG}_answer_call"
HANG_UP = f"button.{DEVICE_SLUG}_hang_up"
OPEN_DOOR = f"button.{DEVICE_SLUG}_open_door"


def with_intercom(snapshot: dict[str, Any], **intercom: Any) -> dict[str, Any]:
    """The snapshot of a licensed device with the intercom, switched off."""
    licensed = intercom.get("licensed", True)
    state = with_license(copy.deepcopy(snapshot), **(LICENSED if licensed else {}))
    state["intercom"] = {
        "on": False,
        "state": "off",
        "registrar": "",
        "username": "",
        "door_station": "",
        "caller": "",
        "number": "",
        "ring": False,
        "rings": 0,
        "calls": 0,
        "door_code_set": False,
        "licensed": True,
        **intercom,
    }
    return state


def _writes(aioclient_mock: Any, path: str) -> list[dict[str, Any]]:
    return [
        json.loads(data) if isinstance(data, (str, bytes)) else dict(data)
        for method, url, data, _ in aioclient_mock.mock_calls
        if method == "POST" and str(url).endswith(path)
    ]


def _answers(aioclient_mock: Any, path: str, state: dict[str, Any]) -> None:
    aioclient_mock.post(
        f"{BASE}{path}", json=state, headers={"Content-Type": "application/json"}
    )


# --- entities -----------------------------------------------------------------


async def test_a_device_with_the_intercom_has_its_entities(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    await setup_device(hass, aioclient_mock, device_info, with_intercom(device_state))

    assert hass.states.get(SWITCH).state == "off"
    status = hass.states.get(STATUS)
    assert status.state == "off"
    assert status.attributes["options"] == [
        "off",
        "unlicensed",
        "unconfigured",
        "unregistered",
        "idle",
        "ringing",
        "in_call",
        "error",
    ]
    ring = hass.states.get(RING)
    assert ring.attributes["device_class"] == "doorbell"
    assert ring.attributes["event_types"] == ["ring"]
    # Anyone else's call is no doorbell.
    call = hass.states.get(CALL)
    assert "device_class" not in call.attributes
    assert call.attributes["event_types"] == ["call"]
    for button in (ANSWER, HANG_UP, OPEN_DOOR):
        assert hass.states.get(button) is not None, button


async def test_no_intercom_entities_without_the_app(
    hass: HomeAssistant, init_integration: Any
) -> None:
    """The fixture device has no intercom section, so none of this exists."""
    for entity_id in (SWITCH, STATUS, RING, CALL, ANSWER, HANG_UP, OPEN_DOOR):
        assert hass.states.get(entity_id) is None, entity_id


async def test_the_switch_drives_the_device(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_intercom(device_state)
    await setup_device(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", with_intercom(device_state, on=True))

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    assert hass.states.get(SWITCH).state == "on"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )

    assert _writes(aioclient_mock, "/intercom") == [{"on": True}, {"on": False}]


async def test_switching_on_without_a_license_says_where_to_get_one(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_intercom(device_state, licensed=False)
    await setup_device(hass, aioclient_mock, device_info, state)

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )

    assert err.value.translation_key == "intercom_needs_license"
    assert _writes(aioclient_mock, "/intercom") == []


async def test_the_status_shows_who_rings(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_intercom(
        device_state,
        on=True,
        state="ringing",
        caller="Haustür",
        number="11",
        ring=True,
        rings=3,
    )
    await setup_device(hass, aioclient_mock, device_info, state)

    status = hass.states.get(STATUS)
    assert status.state == "ringing"
    assert status.attributes["caller"] == "Haustür"
    assert status.attributes["number"] == "11"
    assert status.attributes["ring"] is True


async def test_a_state_the_integration_does_not_know_is_not_an_error(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """A newer OS may add a state; until the integration knows it, unknown."""
    state = with_intercom(device_state, on=True, state="on_hold")
    await setup_device(hass, aioclient_mock, device_info, state)

    assert hass.states.get(STATUS).state == "unknown"


# --- the ring -------------------------------------------------------------------


async def test_each_new_ring_fires_an_event(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """The count, not the state: a ring that comes and goes between two
    snapshots still fires, and a snapshot repeated mid-ring does not fire
    twice. The rings before Home Assistant started fire nothing."""
    idle = with_intercom(device_state, on=True, state="idle", rings=5)
    entry = await setup_device(hass, aioclient_mock, device_info, idle)
    coordinator = entry.runtime_data
    assert hass.states.get(RING).state == "unknown"

    ringing = with_intercom(
        device_state,
        on=True,
        state="ringing",
        caller="Haustür",
        number="11",
        ring=True,
        rings=6,
    )
    coordinator.async_set_updated_data(ringing)
    await hass.async_block_till_done()
    first = hass.states.get(RING)
    assert first.state != "unknown"
    assert first.attributes["event_type"] == "ring"
    assert first.attributes["caller"] == "Haustür"
    assert first.attributes["number"] == "11"
    assert hass.states.get(CALL).state == "unknown"

    coordinator.async_set_updated_data(copy.deepcopy(ringing))
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == first.state

    # Rang and stopped before the next snapshot: still a ring.
    coordinator.async_set_updated_data(
        with_intercom(device_state, on=True, state="idle", rings=7)
    )
    await hass.async_block_till_done()
    assert hass.states.get(RING).state != first.state


async def test_a_call_from_anyone_else_fires_its_own_event(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Someone else calling is no ring: it fires the Call event, with who
    calls and from which number, and the Ring event stays quiet."""
    idle = with_intercom(device_state, on=True, state="idle", rings=5, calls=2)
    entry = await setup_device(hass, aioclient_mock, device_info, idle)
    coordinator = entry.runtime_data

    calling = with_intercom(
        device_state,
        on=True,
        state="ringing",
        caller="Handy",
        number="21",
        rings=5,
        calls=3,
    )
    coordinator.async_set_updated_data(calling)
    await hass.async_block_till_done()

    call = hass.states.get(CALL)
    assert call.state != "unknown"
    assert call.attributes["event_type"] == "call"
    assert call.attributes["caller"] == "Handy"
    assert call.attributes["number"] == "21"
    assert hass.states.get(RING).state == "unknown"
    assert hass.states.get(STATUS).attributes["ring"] is False


async def test_a_count_that_goes_down_fires_nothing(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """A reflashed device counts from 0 again: that is no ring, but the next
    one is."""
    entry = await setup_device(
        hass,
        aioclient_mock,
        device_info,
        with_intercom(device_state, on=True, state="idle", rings=9),
    )
    coordinator = entry.runtime_data

    coordinator.async_set_updated_data(
        with_intercom(device_state, on=True, state="idle", rings=0)
    )
    await hass.async_block_till_done()
    assert hass.states.get(RING).state == "unknown"

    coordinator.async_set_updated_data(
        with_intercom(device_state, on=True, state="ringing", rings=1)
    )
    await hass.async_block_till_done()
    assert hass.states.get(RING).state != "unknown"


# --- the call -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("button", "action"),
    [(ANSWER, "answer"), (HANG_UP, "hangup"), (OPEN_DOOR, "door")],
)
async def test_the_buttons_act_on_the_call(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
    button: str,
    action: str,
) -> None:
    state = with_intercom(device_state, on=True, state="ringing", caller="Haustür")
    await setup_device(hass, aioclient_mock, device_info, state)
    _answers(
        aioclient_mock,
        "/intercom/call",
        with_intercom(device_state, on=True, state="in_call", caller="Haustür"),
    )

    await hass.services.async_call(
        "button", "press", {"entity_id": button}, blocking=True
    )

    assert _writes(aioclient_mock, "/intercom/call") == [{"action": action}]
    assert hass.states.get(STATUS).state == "in_call"


async def test_a_button_with_no_call_to_act_on_says_so(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """The device answers 409 when nothing rings, or the door is opened
    outside a call."""
    state = with_intercom(device_state, on=True, state="idle")
    await setup_device(hass, aioclient_mock, device_info, state)
    aioclient_mock.post(
        f"{BASE}/intercom/call", status=409, text="not now: no call rings\n"
    )

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "button", "press", {"entity_id": ANSWER}, blocking=True
        )

    assert err.value.translation_key == "intercom_not_now"


async def test_a_button_while_the_agent_is_down_fails(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_intercom(device_state, on=True, state="error")
    await setup_device(hass, aioclient_mock, device_info, state)
    aioclient_mock.post(
        f"{BASE}/intercom/call",
        status=503,
        text="the intercom agent is not reachable\n",
    )

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "button", "press", {"entity_id": HANG_UP}, blocking=True
        )


# --- Configure → Intercom -----------------------------------------------------


async def _open(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "intercom"}
    )


async def test_a_device_with_the_intercom_offers_it_in_the_menu(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_intercom(device_state))

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["menu_options"] == ["pages", "license", "intercom"]


async def test_the_account_form_without_a_license_says_where_to_get_one(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(
        hass, aioclient_mock, device_info, with_intercom(device_state, licensed=False)
    )

    result = await _open(hass, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "intercom_needs_license"


async def test_setting_the_account(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_intercom(device_state))
    configured = with_intercom(
        device_state,
        registrar="fritz.box",
        username="dashboard-kitchen",
        door_station="11",
        door_code_set=True,
    )
    _answers(aioclient_mock, "/intercom", configured)

    result = await _open(hass, entry)
    assert result["step_id"] == "intercom"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "registrar": " fritz.box ",
            "username": " dashboard-kitchen ",
            "password": "secret",
            "door_station": " 11 ",
            "door_code": " 1 2 3 4 ",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _writes(aioclient_mock, "/intercom") == [
        {
            "registrar": "fritz.box",
            "username": "dashboard-kitchen",
            "password": "secret",
            "door_station": "11",
            "door_code": "1234",
        }
    ]
    assert entry.runtime_data.data["intercom"]["registrar"] == "fritz.box"


async def test_the_form_starts_from_the_device_and_keeps_its_secrets(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """The device never reports the password or the door code, so those
    fields start empty, and left empty they stay as they are."""
    state = with_intercom(
        device_state,
        registrar="fritz.box",
        username="dashboard-kitchen",
        door_station="11",
        door_code_set=True,
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)

    result = await _open(hass, entry)
    schema = {str(k): k for k in result["data_schema"].schema}
    assert schema["registrar"].default() == "fritz.box"
    assert schema["username"].default() == "dashboard-kitchen"
    assert schema["door_station"].default() == "11"
    assert schema["password"].default() == ""
    assert schema["door_code"].default() == ""
    assert result["description_placeholders"]["current"] == (
        "dashboard-kitchen at fritz.box, door station 11, door code set"
    )

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "registrar": "fritz.box",
            "username": "dashboard-kitchen",
            "door_station": "11",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _writes(aioclient_mock, "/intercom") == [
        {
            "registrar": "fritz.box",
            "username": "dashboard-kitchen",
            "door_station": "11",
        }
    ]


async def test_without_a_door_station_the_form_says_so(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    """Without one, every call is just a call and the door never opens, so
    the form says so, and an empty field clears it on the device."""
    state = with_intercom(
        device_state, registrar="fritz.box", username="dashboard-kitchen"
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)

    result = await _open(hass, entry)
    assert result["description_placeholders"]["current"] == (
        "dashboard-kitchen at fritz.box, no door station, no door code"
    )
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"registrar": "fritz.box", "username": "dashboard-kitchen", "door_station": ""},
    )
    assert _writes(aioclient_mock, "/intercom") == [
        {"registrar": "fritz.box", "username": "dashboard-kitchen", "door_station": ""}
    ]


async def test_removing_the_door_code(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_intercom(
        device_state,
        registrar="fritz.box",
        username="dashboard-kitchen",
        door_code_set=True,
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)

    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "registrar": "fritz.box",
            "username": "dashboard-kitchen",
            "remove_door_code": True,
        },
    )

    assert _writes(aioclient_mock, "/intercom") == [
        {
            "registrar": "fritz.box",
            "username": "dashboard-kitchen",
            "door_station": "",
            "door_code": "",
        }
    ]


async def test_settings_the_device_refuses_show_why(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_intercom(device_state))
    aioclient_mock.post(
        f"{BASE}/intercom",
        status=400,
        text="bad request: a door code is digits, *, # and A–D only\n",
    )

    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"registrar": "fritz.box", "username": "kitchen", "door_code": "12x"},
    )

    assert result["step_id"] == "intercom"
    assert result["errors"] == {"base": "intercom_rejected"}
    assert result["description_placeholders"]["reason"] == (
        "bad request: a door code is digits, *, # and A–D only"
    )


@pytest.mark.parametrize("remove", [False, True])
async def test_door_camera(hass, aioclient_mock, device_info, device_state, remove):
    state = with_intercom(device_state, camera_set=remove)
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)
    result = await _open(hass, entry)
    camera = "rtsp://door:8554/front"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "registrar": "fritz.box",
            "username": "dashboard",
            "door_station": "11",
            **({"remove_camera": True} if remove else {"camera": camera}),
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _writes(aioclient_mock, "/intercom")[-1]["camera"] == (
        "" if remove else camera
    )


# --- quick dial ---------------------------------------------------------------

_BASE_FORM = {"registrar": "fritz.box", "username": "dashboard", "door_station": "11"}


def _field(result: dict[str, Any], name: str) -> Any:
    return next((k for k in result["data_schema"].schema if k == name), None)


@pytest.mark.parametrize("has_it", [False, True])
async def test_quick_dial_field_only_when_the_device_has_it(
    hass, aioclient_mock, device_info, device_state, has_it
):
    state = with_intercom(device_state, **({"quick_dial": []} if has_it else {}))
    entry = await _setup(hass, aioclient_mock, device_info, state)
    assert (_field(await _open(hass, entry), "quick_dial") is not None) is has_it


async def test_quick_dial_is_shown_one_per_line(
    hass, aioclient_mock, device_info, device_state
):
    state = with_intercom(
        device_state,
        quick_dial=[
            {"name": "Kitchen", "number": "21"},
            {"name": "Garage", "number": "22"},
        ],
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)
    result = await _open(hass, entry)
    # A suggested value, not a default: the form leaves an emptied optional
    # field out, and a default would then bring the list back.
    field = _field(result, "quick_dial")
    assert field.description == {"suggested_value": "Kitchen = 21\nGarage = 22"}
    assert field.default is vol.UNDEFINED


async def test_quick_dial_is_sent_as_a_list(
    hass, aioclient_mock, device_info, device_state
):
    state = with_intercom(device_state, quick_dial=[])
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)
    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**_BASE_FORM, "quick_dial": "Kitchen = 21\n\n  Garage=+4930 \n"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _writes(aioclient_mock, "/intercom")[-1]["quick_dial"] == [
        {"name": "Kitchen", "number": "21"},
        {"name": "Garage", "number": "+4930"},
    ]


async def test_quick_dial_bad_line(hass, aioclient_mock, device_info, device_state):
    state = with_intercom(device_state, quick_dial=[])
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)
    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**_BASE_FORM, "quick_dial": "Kitchen = 21\nKitchen 21"}
    )
    assert result["step_id"] == "intercom"
    assert result["errors"] == {"quick_dial": "quick_dial_invalid"}
    assert result["description_placeholders"]["line"] == "2"
    assert _writes(aioclient_mock, "/intercom") == []


async def test_quick_dial_unchanged_is_not_sent(
    hass, aioclient_mock, device_info, device_state
):
    state = with_intercom(
        device_state, quick_dial=[{"name": "Kitchen", "number": "21"}]
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)
    result = await _open(hass, entry)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {**_BASE_FORM, "quick_dial": "Kitchen=21"}
    )
    assert "quick_dial" not in _writes(aioclient_mock, "/intercom")[-1]


async def test_quick_dial_cleared(hass, aioclient_mock, device_info, device_state):
    state = with_intercom(
        device_state, quick_dial=[{"name": "Kitchen", "number": "21"}]
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)
    result = await _open(hass, entry)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {**_BASE_FORM, "quick_dial": ""}
    )
    assert _writes(aioclient_mock, "/intercom")[-1]["quick_dial"] == []


# Home Assistant's form leaves an emptied optional text field out of what it
# submits, so a missing quick_dial is an emptied one.
@pytest.mark.parametrize(
    ("had", "sent"),
    [([{"name": "Kitchen", "number": "21"}], []), ([], None)],
)
async def test_quick_dial_left_out_clears_it(
    hass, aioclient_mock, device_info, device_state, had, sent
):
    state = with_intercom(device_state, quick_dial=had)
    entry = await _setup(hass, aioclient_mock, device_info, state)
    _answers(aioclient_mock, "/intercom", state)
    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], dict(_BASE_FORM)
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    write = _writes(aioclient_mock, "/intercom")[-1]
    assert write.get("quick_dial") == sent
    assert ("quick_dial" in write) is (sent is not None)


async def test_diagnostics_leave_the_quick_dial_list_out(
    hass, aioclient_mock, device_info, device_state
):
    # Names and numbers of a household: diagnostics get pasted into issues.
    state = with_intercom(
        device_state, quick_dial=[{"name": "Kitchen", "number": "21"}]
    )
    entry = await setup_device(hass, aioclient_mock, device_info, state)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["state"]["intercom"]["quick_dial"] == "**REDACTED**"
