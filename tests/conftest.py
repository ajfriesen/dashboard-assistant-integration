"""Shared fixtures: a fake daemon behind aioclient_mock, fed by real payloads.

The JSON in fixtures/ was captured from a live device (`/api/ha/state` and
`/api/ha/info` of a btrfs-root Pi 5 with Sendspin), so entity tests exercise
the exact shapes the daemon serves rather than hand-rolled approximations.
Refresh them by re-capturing from a device when the daemon's payload grows.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dashboard_assistant.const import (
    CONF_CERT_FINGERPRINT,
    CONF_KIOSK_PROVISIONED,
    CONF_KIOSK_URL,
    DOMAIN,
)

from .fake_voice_device import FakeVoiceDevice, make_certificate

FIXTURES = Path(__file__).parent / "fixtures"

HOST = "192.0.2.10"
TOKEN = "test-token"
#: The authenticated API: TLS, pinned to the device's certificate.
PORT = 8443
FINGERPRINT = "a" * 64
# The URL Home Assistant sends the kiosk in these tests; the entry already
# holds a login for it, so setup does not push one.
KIOSK_HA_URL = "http://ha.example:8123"
BASE = f"https://{HOST}:{PORT}/api/ha"
#: The port the device advertises over mDNS, where only the unauthenticated
#: identify call is made, to learn the node id and the TLS port.
DISCOVERY_PORT = 8081
DISCOVERY_BASE = f"http://{HOST}:{DISCOVERY_PORT}/api/ha"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading the custom integration from custom_components/."""
    return


@pytest.fixture(autouse=True)
def auto_mock_bluetooth(mock_bluetooth: None) -> None:
    """Home Assistant's Bluetooth integration, which the Bluetooth proxy needs,
    without the host's Bluetooth: it would look for adapters over D-Bus."""
    return


@pytest.fixture(autouse=True)
async def homeassistant_core(hass: HomeAssistant) -> None:
    """Home Assistant's core integration, always there in a running Home
    Assistant; the voice assistant's dependencies (conversation, through
    assist_pipeline) need it."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture(autouse=True)
def tts_cache_dir(tmp_path: Path) -> Any:
    """Text-to-speech, which the voice assistant sets up, keeps a cache in Home
    Assistant's config directory; the test one may be read-only (the Nix dev
    shell's is in the store). Home Assistant core's own tests move it the same
    way (tests/components/tts/conftest.py)."""
    cache_dir = tmp_path / "tts_cache"
    cache_dir.mkdir()
    with patch(
        "homeassistant.components.tts._init_tts_cache_dir", return_value=cache_dir
    ):
        yield cache_dir


def load_fixture_json(name: str) -> dict[str, Any]:
    """Parse a JSON payload from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def device_info() -> dict[str, Any]:
    """The /api/ha/info payload (capability flags)."""
    return load_fixture_json("info.json")


@pytest.fixture
def device_state() -> dict[str, Any]:
    """The /api/ha/state payload (full snapshot)."""
    return load_fixture_json("state.json")


def mock_daemon(
    aioclient_mock: Any, info: dict[str, Any], state: dict[str, Any]
) -> None:
    """Wire the fake daemon endpoints the integration touches during setup.

    The SSE endpoint answers 401 so the coordinator's stream loop exits
    cleanly (auth errors end the loop; anything else would retry forever and
    leave a lingering background task in the test).
    """
    aioclient_mock.get(
        f"{BASE}/info", json=info, headers={"Content-Type": "application/json"}
    )
    aioclient_mock.get(
        f"{BASE}/state", json=state, headers={"Content-Type": "application/json"}
    )
    aioclient_mock.get(f"{BASE}/events", status=401)


async def setup_device(
    hass: HomeAssistant,
    aioclient_mock: Any,
    info: dict[str, Any],
    state: dict[str, Any],
) -> MockConfigEntry:
    """Set up a config entry against the fake daemon and settle HA."""
    mock_daemon(aioclient_mock, info, state)
    await hass.config.async_update(internal_url=KIOSK_HA_URL)
    entry = MockConfigEntry(
        domain=DOMAIN,
        minor_version=3,
        title=info.get("name") or "Dashboard Assistant",
        unique_id=info["node_id"],
        data={
            CONF_HOST: HOST,
            CONF_PORT: PORT,
            CONF_TOKEN: TOKEN,
            CONF_CERT_FINGERPRINT: FINGERPRINT,
            # Skip the kiosk-login provisioning path — it talks to HA's auth
            # internals and is out of scope for entity/command tests.
            CONF_KIOSK_PROVISIONED: True,
            CONF_KIOSK_URL: KIOSK_HA_URL,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    aioclient_mock: Any,
    device_info: dict[str, Any],
    device_state: dict[str, Any],
) -> MockConfigEntry:
    """A fully set up integration against the captured device payloads."""
    return await setup_device(hass, aioclient_mock, device_info, device_state)


@pytest.fixture
async def voice_device(
    tmp_path: Path, socket_enabled: None
) -> AsyncIterator[tuple[FakeVoiceDevice, str]]:
    """A fake device serving the voice tunnel on 127.0.0.1, and the
    fingerprint of its certificate."""
    cert, key, fingerprint = make_certificate(tmp_path)
    device = FakeVoiceDevice(cert, key, TOKEN)
    await device.start()
    yield device, fingerprint
    await device.stop()
