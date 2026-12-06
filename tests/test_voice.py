"""The voice assistant: its entities, the Assist satellite and the echo repair.

The satellite talks to a fake device over a real TLS socket (tests/fake_voice_device.py),
and the Assist pipeline is replaced the way Home Assistant core's own Wyoming
satellite tests replace it (tests/components/wyoming/test_satellite.py, Apache-2.0):
the test drives the pipeline's events by hand and checks what reaches the device.
"""

from __future__ import annotations

import asyncio
import copy
import io
import wave
from collections.abc import AsyncIterator, Callable
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.components import assist_pipeline
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from wyoming.asr import Transcript
from wyoming.audio import AudioChunk, AudioStart
from wyoming.info import Info
from wyoming.pipeline import PipelineStage, RunPipeline
from wyoming.snd import Played
from wyoming.wake import Detection

from custom_components.dashboard_assistant.api import DashboardAssistantClient
from custom_components.dashboard_assistant.const import DOMAIN

from .conftest import BASE, TOKEN, setup_device
from .fake_voice_device import FakeVoiceDevice, TunnelConnection, satellite_info
from .test_commands import last_request_json

DEVICE_SLUG = "dashboard_assistant_d7bbb4"
SATELLITE = f"assist_satellite.{DEVICE_SLUG}"
VOICE_SWITCH = f"switch.{DEVICE_SLUG}_voice_assistant"
WAKE_WORD_SENSITIVITY = f"select.{DEVICE_SLUG}_wake_word_sensitivity"
PIPELINE = f"select.{DEVICE_SLUG}_assistant"
VAD_SENSITIVITY = f"select.{DEVICE_SLUG}_finished_speaking_detection"

WAKE_WORDS = [
    {"id": "okay_nabu", "phrase": "Okay Nabu", "languages": ["en"]},
    {"id": "hey_jarvis", "phrase": "Hey Jarvis", "languages": ["en"]},
]
# The fixture's microphone is a USB sound card, its output HDMI: two cards.
USB_OUTPUT = "alsa_output.usb-Generic_USB_Audio-00.analog-stereo"


def with_voice(snapshot: dict[str, Any], **voice: Any) -> dict[str, Any]:
    """The snapshot of a device with the voice assistant app."""
    snapshot = copy.deepcopy(snapshot)
    snapshot["voice"] = {
        "on": False,
        "state": "off",
        "wake_word": "okay_nabu",
        "wake_words": WAKE_WORDS,
        "sensitivity": 0.0,
        **voice,
    }
    return snapshot


@pytest.fixture
def voice_info(device_info: dict[str, Any]) -> dict[str, Any]:
    return {**device_info, "has_voice": True}


def tunnel_to(device: FakeVoiceDevice, fingerprint: str) -> Any:
    """Point every client's voice tunnel at the fake device on 127.0.0.1.

    The rest of the device API stays on aioclient_mock; only the tunnel, which
    is a raw socket rather than an aiohttp request, needs a real listener.
    """
    original = DashboardAssistantClient.async_open_voice_tunnel

    async def _open(_client: DashboardAssistantClient) -> Any:
        return await original(
            DashboardAssistantClient(
                MagicMock(), "127.0.0.1", device.port, TOKEN, fingerprint
            )
        )

    return patch.object(DashboardAssistantClient, "async_open_voice_tunnel", _open)


async def wait_for_state(hass: HomeAssistant, entity_id: str, state: str) -> None:
    async with asyncio.timeout(2):
        while (current := hass.states.get(entity_id)) is None or (
            current.state != state
        ):
            await asyncio.sleep(0.01)


async def connect(device: FakeVoiceDevice) -> TunnelConnection:
    """Accept Home Assistant's tunnel and answer its describe, as the agent does."""
    conn = await device.next_connection()
    await conn.expect("run-satellite")
    await conn.expect("describe")
    await conn.send(
        satellite_info([(w["id"], w["phrase"]) for w in WAKE_WORDS]).event()
    )
    return conn


def wav(frames: bytes) -> bytes:
    with io.BytesIO() as buf:
        with wave.open(buf, "wb") as f:
            f.setframerate(22050)
            f.setsampwidth(2)
            f.setnchannels(1)
            f.writeframes(frames)
        return buf.getvalue()


class FakeTtsStream:
    """What tts.async_get_stream hands back: a WAV reply."""

    extension = "wav"

    def __init__(self, data: bytes) -> None:
        self._data = data

    async def async_stream_result(self) -> AsyncIterator[bytes]:
        yield self._data


class FakePipeline:
    """Stands in for assist_pipeline.async_pipeline_from_audio_stream."""

    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}
        self.event_callback: Callable[[assist_pipeline.PipelineEvent], None]
        self.audio_received = asyncio.Event()

    async def __call__(
        self,
        hass: HomeAssistant,
        context: Any,
        event_callback: Any,
        stt_metadata: Any,
        stt_stream: Any,
        **kwargs: Any,
    ) -> None:
        self.kwargs = kwargs
        self.event_callback = event_callback
        async for chunk in stt_stream:
            if chunk:
                self.audio_received.set()
                break

    def emit(self, event_type: assist_pipeline.PipelineEventType, data=None) -> None:
        self.event_callback(assist_pipeline.PipelineEvent(event_type, data))


@pytest.fixture
def fake_pipeline() -> Any:
    pipeline = FakePipeline()
    with patch(
        "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
        pipeline,
    ):
        yield pipeline


async def test_voice_entities_exist(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    await setup_device(hass, aioclient_mock, voice_info, with_voice(device_state))

    assert hass.states.get(VOICE_SWITCH).state == "off"
    satellite = hass.states.get(SATELLITE)
    assert satellite is not None
    assert satellite.state == "idle"

    sensitivity = hass.states.get(WAKE_WORD_SENSITIVITY)
    assert sensitivity.state == "slightly_sensitive"
    assert sensitivity.attributes["options"] == [
        "slightly_sensitive",
        "moderately_sensitive",
        "very_sensitive",
    ]
    assert hass.states.get(PIPELINE).state == "preferred"
    assert hass.states.get(VAD_SENSITIVITY).state == "default"


async def test_no_voice_entities_without_the_app(
    hass: HomeAssistant, init_integration: Any
) -> None:
    """The fixture device has no voice section, so none of this exists."""
    for entity_id in (
        SATELLITE,
        VOICE_SWITCH,
        WAKE_WORD_SENSITIVITY,
        PIPELINE,
        VAD_SENSITIVITY,
    ):
        assert hass.states.get(entity_id) is None, entity_id


async def test_voice_switch_drives_daemon(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_voice(device_state)
    await setup_device(hass, aioclient_mock, voice_info, state)
    aioclient_mock.post(
        f"{BASE}/voice", json=state, headers={"Content-Type": "application/json"}
    )

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": VOICE_SWITCH}, blocking=True
    )
    assert last_request_json(aioclient_mock) == {"on": True}

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": VOICE_SWITCH}, blocking=True
    )
    assert last_request_json(aioclient_mock) == {"on": False}


async def test_wake_word_sensitivity_select_drives_daemon(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_voice(device_state)
    entry = await setup_device(hass, aioclient_mock, voice_info, state)
    aioclient_mock.post(
        f"{BASE}/voice", json=state, headers={"Content-Type": "application/json"}
    )

    for option, sensitivity in (
        ("moderately_sensitive", -0.05),
        ("very_sensitive", -0.10),
        ("slightly_sensitive", 0.0),
    ):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": WAKE_WORD_SENSITIVITY, "option": option},
            blocking=True,
        )
        assert last_request_json(aioclient_mock) == {"sensitivity": sensitivity}

    # A value set elsewhere shows as the nearest option.
    coordinator = entry.runtime_data
    for sensitivity, option in (
        (-0.07, "moderately_sensitive"),
        (-0.3, "very_sensitive"),
        (0.2, "slightly_sensitive"),
    ):
        coordinator.async_set_updated_data(
            with_voice(device_state, sensitivity=sensitivity)
        )
        await hass.async_block_till_done()
        assert hass.states.get(WAKE_WORD_SENSITIVITY).state == option


async def test_wake_word_is_configured_from_home_assistants_voice_settings(
    hass: HomeAssistant,
    aioclient_mock: Any,
    hass_ws_client: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
) -> None:
    state = with_voice(device_state)
    await setup_device(hass, aioclient_mock, voice_info, state)
    aioclient_mock.post(
        f"{BASE}/voice", json=state, headers={"Content-Type": "application/json"}
    )
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {"type": "assist_satellite/get_configuration", "entity_id": SATELLITE}
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    assert msg["result"] == {
        "available_wake_words": [
            {"id": "okay_nabu", "wake_word": "Okay Nabu", "trained_languages": ["en"]},
            {
                "id": "hey_jarvis",
                "wake_word": "Hey Jarvis",
                "trained_languages": ["en"],
            },
        ],
        "active_wake_words": ["okay_nabu"],
        "max_active_wake_words": 1,
        "pipeline_entity_id": PIPELINE,
        "vad_entity_id": VAD_SENSITIVITY,
    }

    await client.send_json_auto_id(
        {
            "type": "assist_satellite/set_wake_words",
            "entity_id": SATELLITE,
            "wake_word_ids": ["hey_jarvis"],
        }
    )
    msg = await client.receive_json()
    assert msg["success"], msg
    assert last_request_json(aioclient_mock) == {"wake_word": "hey_jarvis"}


async def test_wake_word_round_trip(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
    voice_device: tuple[FakeVoiceDevice, str],
    fake_pipeline: FakePipeline,
) -> None:
    """Wake word → speech-to-text → reply played on the device, then a tap."""
    device, fingerprint = voice_device
    Event = assist_pipeline.PipelineEventType
    tts_stream = FakeTtsStream(wav(b"1234"))

    with (
        tunnel_to(device, fingerprint),
        patch(
            "homeassistant.components.tts.async_get_stream",
            lambda hass, token: tts_stream if token == "reply" else None,
        ),
    ):
        entry = await setup_device(
            hass,
            aioclient_mock,
            voice_info,
            with_voice(device_state, on=True, state="idle"),
        )
        conn = await connect(device)

        # The wake word, heard on the device.
        await conn.send(Detection(name="okay_nabu", timestamp=0).event())
        await conn.send(
            RunPipeline(
                start_stage=PipelineStage.ASR,
                end_stage=PipelineStage.TTS,
                restart_on_end=False,
            ).event()
        )
        await conn.send(AudioStart(rate=16000, width=2, channels=1).event())
        await conn.send(
            AudioChunk(rate=16000, width=2, channels=1, audio=bytes(1024)).event()
        )
        async with asyncio.timeout(2):
            await fake_pipeline.audio_received.wait()

        device_entry = dr.async_get(hass).async_get_device(
            identifiers={(DOMAIN, voice_info["node_id"])}
        )
        assert fake_pipeline.kwargs["device_id"] == device_entry.id
        assert fake_pipeline.kwargs["wake_word_phrase"] == "Okay Nabu"
        assert fake_pipeline.kwargs["start_stage"] == assist_pipeline.PipelineStage.STT
        assert fake_pipeline.kwargs["end_stage"] == assist_pipeline.PipelineStage.TTS

        fake_pipeline.emit(Event.RUN_START)
        fake_pipeline.emit(Event.STT_START, {"metadata": {"language": "en"}})
        assert hass.states.get(SATELLITE).state == "listening"

        fake_pipeline.emit(Event.STT_END, {"stt_output": {"text": "lights on"}})
        transcript = Transcript.from_event(await conn.expect("transcript"))
        assert transcript.text == "lights on"

        fake_pipeline.emit(Event.INTENT_START)
        assert hass.states.get(SATELLITE).state == "processing"

        fake_pipeline.emit(Event.TTS_START, {"tts_input": "Turned on the lights"})
        fake_pipeline.emit(Event.TTS_END, {"tts_output": {"token": "reply"}})
        start = AudioStart.from_event(await conn.expect("audio-start"))
        assert (start.rate, start.width, start.channels) == (22050, 2, 1)
        chunk = AudioChunk.from_event(await conn.expect("audio-chunk"))
        assert chunk.audio == b"1234"
        await conn.expect("audio-stop")

        fake_pipeline.emit(Event.RUN_END)
        assert hass.states.get(SATELLITE).state == "responding"
        await conn.send(Played().event())
        await wait_for_state(hass, SATELLITE, "idle")

        # A tap on the device: the same, from speech-to-text, with no wake word.
        fake_pipeline.audio_received.clear()
        await conn.send(
            RunPipeline(
                start_stage=PipelineStage.ASR,
                end_stage=PipelineStage.TTS,
                restart_on_end=False,
            ).event()
        )
        await conn.send(
            AudioChunk(rate=16000, width=2, channels=1, audio=bytes(1024)).event()
        )
        async with asyncio.timeout(2):
            await fake_pipeline.audio_received.wait()
        assert fake_pipeline.kwargs["wake_word_phrase"] is None
        assert fake_pipeline.kwargs["start_stage"] == assist_pipeline.PipelineStage.STT

        fake_pipeline.emit(Event.RUN_START)
        fake_pipeline.emit(Event.STT_START, {"metadata": {"language": "en"}})
        fake_pipeline.emit(
            Event.ERROR, {"code": "stt-no-text-recognized", "message": "No text"}
        )
        await conn.expect("error")
        fake_pipeline.emit(Event.RUN_END)
        assert hass.states.get(SATELLITE).state == "idle"

        # Removing the integration closes the tunnel, pausing the satellite first.
        assert await hass.config_entries.async_unload(entry.entry_id)
        await conn.expect("pause-satellite")
        async with asyncio.timeout(2):
            await conn.closed.wait()


async def test_switching_voice_off_closes_the_tunnel(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
    voice_device: tuple[FakeVoiceDevice, str],
) -> None:
    device, fingerprint = voice_device
    with tunnel_to(device, fingerprint):
        entry = await setup_device(
            hass,
            aioclient_mock,
            voice_info,
            with_voice(device_state, on=True, state="idle"),
        )
        conn = await connect(device)

        entry.runtime_data.async_set_updated_data(with_voice(device_state, on=False))
        await conn.expect("pause-satellite")
        async with asyncio.timeout(2):
            await conn.closed.wait()

        # And it opens again when voice is switched back on.
        entry.runtime_data.async_set_updated_data(
            with_voice(device_state, on=True, state="idle")
        )
        await connect(device)
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_tunnel_reconnects_after_a_drop_or_a_refusal(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
    voice_device: tuple[FakeVoiceDevice, str],
) -> None:
    device, fingerprint = voice_device
    # The voice agent is still starting, then an old tunnel is still open.
    device.statuses = [503, 409]
    with (
        tunnel_to(device, fingerprint),
        patch(
            "custom_components.dashboard_assistant.assist_satellite._RECONNECT_MIN_SECONDS",
            0.01,
        ),
    ):
        entry = await setup_device(
            hass,
            aioclient_mock,
            voice_info,
            with_voice(device_state, on=True, state="idle"),
        )
        conn = await connect(device)
        assert len(device.requests) == 3

        # The device drops the tunnel (say, its voice agent restarted).
        await conn.close()
        await connect(device)
        assert len(device.requests) == 4
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_echo_cancellation_repair(
    hass: HomeAssistant,
    aioclient_mock: Any,
    voice_info: dict[str, Any],
    device_state: dict[str, Any],
    voice_device: tuple[FakeVoiceDevice, str],
) -> None:
    device, fingerprint = voice_device
    issues = ir.async_get(hass)
    with tunnel_to(device, fingerprint):
        entry = await setup_device(
            hass,
            aioclient_mock,
            voice_info,
            with_voice(device_state, on=True, state="idle"),
        )
        await connect(device)
        issue_id = f"echo_cancellation_{entry.entry_id}"
        issue = issues.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.severity == ir.IssueSeverity.WARNING
        assert not issue.is_fixable
        assert issue.translation_key == "echo_cancellation"

        # Output and microphone on the same card: fixed.
        same_card = with_voice(device_state, on=True, state="idle")
        same_card["audio"]["output"]["current"] = USB_OUTPUT
        entry.runtime_data.async_set_updated_data(same_card)
        await hass.async_block_till_done()
        assert issues.async_get_issue(DOMAIN, issue_id) is None

        # Different cards again, but voice is off: nothing to warn about.
        entry.runtime_data.async_set_updated_data(with_voice(device_state, on=True))
        await hass.async_block_till_done()
        assert issues.async_get_issue(DOMAIN, issue_id) is not None
        entry.runtime_data.async_set_updated_data(with_voice(device_state, on=False))
        await hass.async_block_till_done()
        assert issues.async_get_issue(DOMAIN, issue_id) is None

        assert await hass.config_entries.async_unload(entry.entry_id)


def test_satellite_info_helper_is_valid_wyoming() -> None:
    """The fake device's info round-trips through wyoming, so it is what the
    real voice agent would send."""
    info = Info.from_event(satellite_info([("okay_nabu", "Okay Nabu")]).event())
    assert info.satellite.active_wake_words == ["okay_nabu"]
    assert info.wake[0].models[0].phrase == "Okay Nabu"
