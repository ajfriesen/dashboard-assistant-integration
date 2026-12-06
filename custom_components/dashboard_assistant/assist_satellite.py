"""The voice assistant: the device as an Assist satellite, over the voice tunnel.

The device's voice agent speaks the Wyoming satellite protocol through the
voice tunnel (ADR 0018; api.async_open_voice_tunnel), and this entity bridges it
to Home Assistant's Assist pipeline. The bridge is adapted from Home Assistant
core's Wyoming satellite, homeassistant/components/wyoming/assist_satellite.py
(Copyright Home Assistant contributors, Apache License 2.0), cut down to what
the agent does: a local wake word or a tap starts a pipeline from speech-to-text,
and the reply is streamed back as WAV audio.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import time
import wave
from collections.abc import AsyncGenerator
from typing import Any, Final

from homeassistant.components import assist_pipeline, tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityDescription,
    AssistSatelliteWakeWord,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from wyoming.asr import Transcript
from wyoming.audio import AudioChunk, AudioChunkConverter, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event, async_read_event, async_write_event
from wyoming.info import Describe
from wyoming.ping import Ping, Pong
from wyoming.pipeline import PipelineStage, RunPipeline
from wyoming.satellite import PauseSatellite, RunSatellite
from wyoming.snd import Played
from wyoming.vad import VoiceStopped
from wyoming.wake import Detection

from .api import (
    DashboardAssistantAuthError,
    DashboardAssistantCertMismatchError,
    DashboardAssistantError,
    DashboardAssistantNoVoiceError,
)
from .const import DOMAIN, LOGGER
from .coordinator import DashboardAssistantConfigEntry
from .entity import DashboardAssistantEntity

# Reconnect backoff: doubles from the minimum after each failed attempt. A 409
# (the old tunnel not yet closed on the device) or a 503 (the agent still
# starting) clears within seconds, so the first retries come quickly.
_RECONNECT_MIN_SECONDS: Final = 1.0
_RECONNECT_MAX_SECONDS: Final = 60.0
# Refusals no retry fixes soon: a wrong token or certificate, no voice app.
_REFUSED_RETRY_SECONDS: Final = 300.0
# The device answers pings; anything it sends counts as alive.
_PING_SECONDS: Final = 2.0
_PING_TIMEOUT: Final = 5.0
_TTS_SAMPLE_RATE: Final = 22050
_AUDIO_CHUNK_BYTES: Final = 2048
_TTS_TIMEOUT_EXTRA: Final = 1.0

# Wyoming stage -> Assist stage
_STAGES: Final = {
    PipelineStage.WAKE: assist_pipeline.PipelineStage.WAKE_WORD,
    PipelineStage.ASR: assist_pipeline.PipelineStage.STT,
    PipelineStage.HANDLE: assist_pipeline.PipelineStage.INTENT,
    PipelineStage.TTS: assist_pipeline.PipelineStage.TTS,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DashboardAssistantConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the satellite on devices with the voice assistant app."""
    coordinator = entry.runtime_data
    if "voice" in coordinator.data:
        async_add_entities([DashboardAssistantSatellite(coordinator)])


class DashboardAssistantSatellite(DashboardAssistantEntity, AssistSatelliteEntity):
    """The device's microphone and speaker as an Assist satellite.

    Keeps the voice tunnel open while the voice assistant is switched on, and
    closes it, pausing the satellite first, when it is switched off.
    """

    entity_description = AssistSatelliteEntityDescription(key="assist_satellite")
    _attr_name = None

    def __init__(self, coordinator) -> None:
        DashboardAssistantEntity.__init__(self, coordinator, "assist_satellite")
        AssistSatelliteEntity.__init__(self)
        self._voice_on = asyncio.Event()
        self._writer: asyncio.StreamWriter | None = None
        self._chunk_converter = AudioChunkConverter(rate=16000, width=2, channels=1)
        self._audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._is_pipeline_running = False
        self._tts_stream_token: str | None = None
        self._is_tts_streaming = False
        self._run_id = 0

    @property
    def _voice(self) -> dict[str, Any]:
        return self.data.get("voice") or {}

    def _select_entity_id(self, key: str) -> str | None:
        """A select from assist_pipeline attached to this device (select.py)."""
        return er.async_get(self.hass).async_get_entity_id(
            Platform.SELECT, DOMAIN, f"{self.coordinator.node_id}-{key}"
        )

    @property
    def pipeline_entity_id(self) -> str | None:
        return self._select_entity_id("pipeline")

    @property
    def vad_sensitivity_entity_id(self) -> str | None:
        return self._select_entity_id("vad_sensitivity")

    @property
    def tts_options(self) -> dict[str, Any]:
        """Ask text-to-speech for WAV, which is what goes down the tunnel."""
        return {
            tts.ATTR_PREFERRED_FORMAT: "wav",
            tts.ATTR_PREFERRED_SAMPLE_RATE: _TTS_SAMPLE_RATE,
            tts.ATTR_PREFERRED_SAMPLE_CHANNELS: 1,
            tts.ATTR_PREFERRED_SAMPLE_BYTES: 2,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._handle_coordinator_update()
        self.coordinator.config_entry.async_create_background_task(
            self.hass, self._run(), f"{DOMAIN} voice tunnel"
        )

    async def async_will_remove_from_hass(self) -> None:
        await super().async_will_remove_from_hass()
        self._voice_on.clear()
        await self._close_tunnel()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._voice.get("on"):
            self._voice_on.set()
        elif self._voice_on.is_set():
            self._voice_on.clear()
            self.coordinator.config_entry.async_create_background_task(
                self.hass, self._close_tunnel(), f"{DOMAIN} close voice tunnel"
            )
        super()._handle_coordinator_update()

    # -- configuration, for Home Assistant's voice settings ------------------

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        voice = self._voice
        return AssistSatelliteConfiguration(
            available_wake_words=[
                AssistSatelliteWakeWord(
                    id=word["id"],
                    wake_word=word.get("phrase") or word["id"],
                    trained_languages=list(word.get("languages") or []),
                )
                for word in voice.get("wake_words") or []
            ],
            active_wake_words=[voice["wake_word"]] if voice.get("wake_word") else [],
            max_active_wake_words=1,
        )

    async def async_set_configuration(
        self, config: AssistSatelliteConfiguration
    ) -> None:
        if not config.active_wake_words:
            return  # the device always listens for one
        wake_word = config.active_wake_words[0]
        if wake_word != self._voice.get("wake_word"):
            snapshot = await self.coordinator.client.async_set_voice(
                wake_word=wake_word
            )
            await self._run_command(snapshot)

    # -- the tunnel -----------------------------------------------------------

    async def _run(self) -> None:
        """Keep the tunnel open while voice is on, reconnecting with backoff."""
        backoff = _RECONNECT_MIN_SECONDS
        while True:
            await self._voice_on.wait()
            try:
                reader, writer = await self.coordinator.client.async_open_voice_tunnel()
            except (
                DashboardAssistantAuthError,
                DashboardAssistantCertMismatchError,
                DashboardAssistantNoVoiceError,
            ) as err:
                LOGGER.warning("The device refused the voice tunnel: %s", err)
                await asyncio.sleep(_REFUSED_RETRY_SECONDS)
                continue
            except DashboardAssistantError as err:
                LOGGER.debug("Voice tunnel not open (%s); retry in %ss", err, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _RECONNECT_MAX_SECONDS)
                continue
            backoff = _RECONNECT_MIN_SECONDS
            if not self._voice_on.is_set():
                writer.close()  # switched off while it was opening
                continue
            self._writer = writer
            try:
                await self._serve(reader, writer)
            except Exception as err:  # noqa: BLE001
                # Whatever ended it, the next tunnel starts afresh.
                LOGGER.debug("Voice tunnel dropped: %r", err)
            finally:
                self._writer = None
                writer.close()
                self._audio_queue.put_nowait(None)
                await self._cancel_running_pipeline()
            if self._voice_on.is_set():
                await asyncio.sleep(backoff)

    async def _close_tunnel(self) -> None:
        """Pause the satellite and close the tunnel, if one is open."""
        if (writer := self._writer) is None:
            return
        self._audio_queue.put_nowait(None)
        with contextlib.suppress(ConnectionError, RuntimeError):
            await async_write_event(PauseSatellite().event(), writer)
        writer.close()

    async def _write(self, event: Event) -> None:
        """Send an event to the device, if the tunnel is still open."""
        if (writer := self._writer) is None:
            return
        with contextlib.suppress(ConnectionError, RuntimeError):
            await async_write_event(event, writer)

    def _send(self, event: Event) -> None:
        """Send an event from a callback."""
        self.coordinator.config_entry.async_create_background_task(
            self.hass, self._write(event), f"{DOMAIN} voice event"
        )

    async def _ping(self, writer: asyncio.StreamWriter) -> None:
        while True:
            await asyncio.sleep(_PING_SECONDS)
            await async_write_event(Ping().event(), writer)

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Run the satellite until the tunnel closes."""
        await async_write_event(RunSatellite().event(), writer)
        await async_write_event(Describe().event(), writer)
        pinger = self.coordinator.config_entry.async_create_background_task(
            self.hass, self._ping(writer), f"{DOMAIN} voice ping"
        )
        wake_word_phrase: str | None = None
        try:
            while True:
                async with asyncio.timeout(_PING_TIMEOUT):
                    event = await async_read_event(reader)
                if event is None:
                    return
                if Ping.is_type(event.type):
                    ping = Ping.from_event(event)
                    await async_write_event(Pong(text=ping.text).event(), writer)
                elif Detection.is_type(event.type):
                    wake_word_phrase = self._phrase(Detection.from_event(event).name)
                elif RunPipeline.is_type(event.type):
                    # A detection just before means the wake word; none, a tap.
                    self._run_pipeline(RunPipeline.from_event(event), wake_word_phrase)
                    wake_word_phrase = None
                elif AudioChunk.is_type(event.type) and self._is_pipeline_running:
                    chunk = self._chunk_converter.convert(AudioChunk.from_event(event))
                    self._audio_queue.put_nowait(chunk.audio)
                elif AudioStop.is_type(event.type) and self._is_pipeline_running:
                    self._audio_queue.put_nowait(None)
                elif Played.is_type(event.type):
                    self.tts_response_finished()
        finally:
            pinger.cancel()

    def _phrase(self, wake_word_id: str) -> str:
        """The phrase of a wake word, which is how Assist tells apart several
        satellites woken by the same words."""
        for word in self._voice.get("wake_words") or []:
            if word.get("id") == wake_word_id:
                return word.get("phrase") or wake_word_id
        return wake_word_id

    def _run_pipeline(
        self, run_pipeline: RunPipeline, wake_word_phrase: str | None
    ) -> None:
        start_stage = _STAGES.get(run_pipeline.start_stage)
        end_stage = _STAGES.get(run_pipeline.end_stage)
        if start_stage is None or end_stage is None:
            raise ValueError(f"invalid pipeline stages: {run_pipeline}")
        self._audio_queue = asyncio.Queue()
        self._is_pipeline_running = True
        self._run_id += 1
        self.coordinator.config_entry.async_create_background_task(
            self.hass,
            self.async_accept_pipeline_from_satellite(
                audio_stream=self._stt_stream(self._audio_queue),
                start_stage=start_stage,
                end_stage=end_stage,
                wake_word_phrase=wake_word_phrase,
            ),
            f"{DOMAIN} voice pipeline",
        )

    @staticmethod
    async def _stt_stream(queue: asyncio.Queue[bytes | None]) -> AsyncGenerator[bytes]:
        while chunk := await queue.get():
            yield chunk

    # -- pipeline events, to the device ---------------------------------------

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        if event.type is PipelineEventType.RUN_END:
            self._is_pipeline_running = False
            self._tts_stream_token = None
            self._is_tts_streaming = False
        elif event.type is PipelineEventType.RUN_START:
            if event.data and (tts_output := event.data.get("tts_output")):
                # Known early, so the reply can stream before TTS_END.
                self._tts_stream_token = tts_output["token"]
                self._is_tts_streaming = False
        elif event.type is PipelineEventType.STT_VAD_END:
            if event.data:
                self._send(VoiceStopped(timestamp=event.data["timestamp"]).event())
        elif event.type is PipelineEventType.STT_END:
            if event.data:
                text = event.data["stt_output"]["text"]
                self._send(Transcript(text=text).event())
        elif event.type is PipelineEventType.INTENT_PROGRESS:
            if (
                event.data
                and event.data.get("tts_start_streaming")
                and self._tts_stream_token
                and (stream := tts.async_get_stream(self.hass, self._tts_stream_token))
            ):
                self._is_tts_streaming = True
                self._stream_tts_in_background(stream)
        elif event.type is PipelineEventType.TTS_END:
            if (
                event.data
                and (tts_output := event.data.get("tts_output"))
                and not self._is_tts_streaming
                and (stream := tts.async_get_stream(self.hass, tts_output["token"]))
            ):
                self._stream_tts_in_background(stream)
        elif event.type is PipelineEventType.ERROR:
            if event.data:
                self._send(
                    Error(text=event.data["message"], code=event.data["code"]).event()
                )

    def _stream_tts_in_background(self, stream: tts.ResultStream) -> None:
        self.coordinator.config_entry.async_create_background_task(
            self.hass, self._stream_tts(stream), f"{DOMAIN} voice reply"
        )

    async def _stream_tts(self, stream: tts.ResultStream) -> None:
        """Stream the WAV reply to the device as audio-start, chunks, audio-stop."""
        if stream.extension != "wav":
            LOGGER.warning("Cannot play a %s reply on the device", stream.extension)
            return
        run_id = self._run_id
        start = time.monotonic()
        seconds = 0.0
        try:
            header = b""
            audio_format: tuple[int, int, int] | None = None
            timestamp = 0
            async for data in stream.async_stream_result():
                if audio_format is None:
                    header += data
                    if len(header) < 44 or (parsed := _parse_wav(header)) is None:
                        continue  # most WAV headers are 44 bytes
                    rate, width, channels, data = parsed
                    audio_format = (rate, width, channels)
                    await self._write(
                        AudioStart(
                            rate=rate, width=width, channels=channels, timestamp=0
                        ).event()
                    )
                rate, width, channels = audio_format
                for i in range(0, len(data), _AUDIO_CHUNK_BYTES):
                    chunk = AudioChunk(
                        rate=rate,
                        width=width,
                        channels=channels,
                        audio=data[i : i + _AUDIO_CHUNK_BYTES],
                        timestamp=timestamp,
                    )
                    await self._write(chunk.event())
                    timestamp += chunk.milliseconds
                    seconds += chunk.seconds
            await self._write(AudioStop(timestamp=timestamp).event())
        finally:
            # Back to idle even if the device never says it played the reply.
            wait = max(0, seconds - (time.monotonic() - start)) + _TTS_TIMEOUT_EXTRA
            self.coordinator.config_entry.async_create_background_task(
                self.hass, self._tts_timeout(wait, run_id), f"{DOMAIN} reply timeout"
            )

    async def _tts_timeout(self, seconds: float, run_id: int) -> None:
        await asyncio.sleep(seconds)
        if run_id == self._run_id:
            self.tts_response_finished()


def _parse_wav(data: bytes) -> tuple[int, int, int, bytes] | None:
    """(rate, width, channels, audio) of a WAV buffer, or None if incomplete."""
    try:
        with io.BytesIO(data) as buf, wave.open(buf, "rb") as wav:
            return (
                wav.getframerate(),
                wav.getsampwidth(),
                wav.getnchannels(),
                wav.readframes(wav.getnframes()),
            )
    except (wave.Error, EOFError):
        return None
