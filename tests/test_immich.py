"""The Immich screen saver: set up under Configure → Immich.

The device talks to Immich itself (the OS repo's docs/adr/0022), so the form
sends the server and API key to the device, which lists the albums the key can
read; the second form picks one, or the whole library. The device checks the
settings with Immich before it keeps them and never reports the key. Like
voice, it needs a license, and a device whose OS has no Immich saver reports
no ``immich`` section and gets no menu entry.
"""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import BASE
from .test_license import LICENSED, with_license
from .test_options_flow import _setup

IMMICH_URL = "http://immich.local:2283"
ALBUMS = {
    "albums": [
        {"id": "fam", "name": "Family", "photos": 120},
        {"id": "hol", "name": "Holidays", "photos": 0},
    ]
}


def with_immich(snapshot: dict[str, Any], **immich: Any) -> dict[str, Any]:
    licensed = immich.pop("licensed", True)
    state = with_license(snapshot, **(LICENSED if licensed else {}))
    return {
        **state,
        "immich": {"licensed": licensed, "configured": False, **immich},
    }


def _writes(aioclient_mock: Any, path: str) -> list[dict[str, Any]]:
    return [
        json.loads(data) if isinstance(data, (str, bytes)) else dict(data)
        for method, url, data, _ in aioclient_mock.mock_calls
        if method == "POST" and str(url).endswith(path)
    ]


async def _open(hass: HomeAssistant, entry: Any) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "immich"}
    )


async def test_a_device_with_the_immich_saver_offers_it_in_the_menu(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_immich(device_state))

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["menu_options"] == ["pages", "license", "immich"]


async def test_without_a_license_it_says_where_to_get_one(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(
        hass, aioclient_mock, device_info, with_immich(device_state, licensed=False)
    )

    result = await _open(hass, entry)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "immich_needs_license"


async def test_setting_it_up_picks_an_album_from_immich(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_immich(device_state))
    aioclient_mock.post(
        f"{BASE}/immich/albums",
        json=ALBUMS,
        headers={"Content-Type": "application/json"},
    )
    aioclient_mock.post(
        f"{BASE}/immich",
        json=with_immich(
            device_state,
            configured=True,
            url=IMMICH_URL,
            album="fam",
            album_name="Family",
        ),
        headers={"Content-Type": "application/json"},
    )

    result = await _open(hass, entry)
    assert result["step_id"] == "immich"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"url": f" {IMMICH_URL}/ ", "api_key": " the-key\n"}
    )
    assert _writes(aioclient_mock, "/immich/albums") == [
        {"url": IMMICH_URL, "api_key": "the-key"}
    ]
    assert result["step_id"] == "immich_album"
    options = result["data_schema"].schema["album"].config["options"]
    assert [o["value"] for o in options] == ["all_photos", "fam", "hol"]
    assert options[1]["label"] == "Family (120)"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"album": "fam"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _writes(aioclient_mock, "/immich") == [
        {"url": IMMICH_URL, "api_key": "the-key", "album": "fam"}
    ]
    assert entry.runtime_data.data["immich"]["album_name"] == "Family"


async def test_a_key_immich_refuses_shows_why(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_immich(device_state))
    aioclient_mock.post(
        f"{BASE}/immich/albums",
        status=400,
        text="Immich does not take this API key\n",
    )

    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"url": IMMICH_URL, "api_key": "wrong"}
    )

    assert result["step_id"] == "immich"
    assert result["errors"] == {"api_key": "immich_rejected"}
    assert result["description_placeholders"]["reason"] == (
        "Immich does not take this API key"
    )


async def test_the_form_starts_from_what_the_device_has(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_immich(
        device_state, configured=True, url=IMMICH_URL, album="fam", album_name="Family"
    )
    entry = await _setup(hass, aioclient_mock, device_info, state)

    result = await _open(hass, entry)

    assert result["description_placeholders"]["current"] == (
        f"{IMMICH_URL}, album Family"
    )
    url_field = next(k for k in result["data_schema"].schema if k == "url")
    assert url_field.default() == IMMICH_URL


async def test_removing_it_clears_the_device(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_immich(device_state, configured=True, url=IMMICH_URL)
    entry = await _setup(hass, aioclient_mock, device_info, state)
    aioclient_mock.post(
        f"{BASE}/immich",
        json=with_immich(device_state),
        headers={"Content-Type": "application/json"},
    )

    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"url": IMMICH_URL, "api_key": "", "remove_immich": True}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _writes(aioclient_mock, "/immich") == [
        {"url": "", "api_key": "", "album": ""}
    ]


async def test_all_photos_is_the_whole_library(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    entry = await _setup(hass, aioclient_mock, device_info, with_immich(device_state))
    aioclient_mock.post(
        f"{BASE}/immich/albums",
        json=ALBUMS,
        headers={"Content-Type": "application/json"},
    )
    aioclient_mock.post(
        f"{BASE}/immich",
        json=with_immich(device_state, configured=True, url=IMMICH_URL),
        headers={"Content-Type": "application/json"},
    )

    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"url": IMMICH_URL, "api_key": "the-key"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"album": "all_photos"}
    )

    assert _writes(aioclient_mock, "/immich") == [
        {"url": IMMICH_URL, "api_key": "the-key", "album": ""}
    ]
