"""The voice tunnel: an HTTP upgrade to Wyoming over the pinned TLS connection."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from wyoming.event import async_read_event, async_write_event
from wyoming.satellite import RunSatellite
from wyoming.wake import Detection

from custom_components.dashboard_assistant.api import (
    DashboardAssistantAuthError,
    DashboardAssistantCertMismatchError,
    DashboardAssistantClient,
    DashboardAssistantConnectionError,
    DashboardAssistantError,
    DashboardAssistantNoVoiceError,
    DashboardAssistantTunnelBusyError,
    DashboardAssistantVoiceOffError,
)

from .conftest import TOKEN
from .fake_voice_device import FakeVoiceDevice


def client_for(device: FakeVoiceDevice, fingerprint: str) -> DashboardAssistantClient:
    return DashboardAssistantClient(
        MagicMock(), "127.0.0.1", device.port, TOKEN, fingerprint
    )


async def test_tunnel_upgrades_and_carries_wyoming(
    voice_device: tuple[FakeVoiceDevice, str],
) -> None:
    device, fingerprint = voice_device

    reader, writer = await client_for(device, fingerprint).async_open_voice_tunnel()
    conn = await device.next_connection()

    lines = conn.request.split("\r\n")
    assert lines[0] == "GET /api/ha/voice HTTP/1.1"
    assert f"Host: 127.0.0.1:{device.port}" in lines
    assert f"Authorization: Bearer {TOKEN}" in lines
    assert "Connection: Upgrade" in lines
    assert "Upgrade: wyoming" in lines

    # After the response headers the socket is Wyoming, both ways.
    await async_write_event(RunSatellite().event(), writer)
    await conn.expect("run-satellite")
    await conn.send(Detection(name="okay_nabu").event())
    event = await async_read_event(reader)
    assert event is not None
    assert Detection.from_event(event).name == "okay_nabu"

    writer.close()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, DashboardAssistantAuthError),
        (404, DashboardAssistantNoVoiceError),
        (409, DashboardAssistantTunnelBusyError),
        (503, DashboardAssistantVoiceOffError),
        (500, DashboardAssistantError),
    ],
)
async def test_tunnel_refusals_raise_distinct_errors(
    voice_device: tuple[FakeVoiceDevice, str],
    status: int,
    error: type[Exception],
) -> None:
    device, fingerprint = voice_device
    device.statuses = [status]

    with pytest.raises(error) as raised:
        await client_for(device, fingerprint).async_open_voice_tunnel()
    if status == 500:
        assert not isinstance(
            raised.value,
            (
                DashboardAssistantNoVoiceError,
                DashboardAssistantTunnelBusyError,
                DashboardAssistantVoiceOffError,
            ),
        )


async def test_tunnel_refuses_another_certificate_before_sending_the_token(
    voice_device: tuple[FakeVoiceDevice, str],
) -> None:
    device, _ = voice_device

    with pytest.raises(DashboardAssistantCertMismatchError):
        await client_for(device, "b" * 64).async_open_voice_tunnel()
    assert device.requests == []


async def test_tunnel_to_an_unreachable_device(
    voice_device: tuple[FakeVoiceDevice, str],
) -> None:
    device, fingerprint = voice_device
    client = client_for(device, fingerprint)
    await device.stop()

    with pytest.raises(DashboardAssistantConnectionError):
        await client.async_open_voice_tunnel()
