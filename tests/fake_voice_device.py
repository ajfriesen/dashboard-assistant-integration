"""A fake device that serves the voice tunnel over real TLS on 127.0.0.1.

It answers ``GET /api/ha/voice`` the way the daemon does (ADR 0018) and, once
upgraded, plays the device's voice agent: a Wyoming satellite with a local wake
word. Pings are answered by itself; every other event Home Assistant sends lands
in the connection's queue for the test to read.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import ssl
from dataclasses import dataclass, field
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from wyoming.event import Event, async_read_event, async_write_event
from wyoming.info import Attribution, Info, Satellite, WakeModel, WakeProgram
from wyoming.ping import Ping, Pong

_REASONS = {
    101: "Switching Protocols",
    401: "Unauthorized",
    404: "Not Found",
    409: "Conflict",
    426: "Upgrade Required",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


def make_certificate(directory: Path) -> tuple[Path, Path, str]:
    """A self-signed certificate like the device's: (cert, key, SHA-256 hex)."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dashboard-assistant")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "cert.pem"
    key_path = directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    fingerprint = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER))
    return cert_path, key_path, fingerprint.hexdigest()


def satellite_info(wake_words: list[tuple[str, str]]) -> Info:
    """The ``info`` the device's voice agent answers ``describe`` with."""
    attribution = Attribution(name="", url="")
    return Info(
        wake=[
            WakeProgram(
                name="da-wakeword",
                attribution=attribution,
                installed=True,
                description=None,
                version=None,
                models=[
                    WakeModel(
                        name=ident,
                        attribution=attribution,
                        installed=True,
                        description=None,
                        version=None,
                        languages=["en"],
                        phrase=phrase,
                    )
                    for ident, phrase in wake_words
                ],
            )
        ],
        satellite=Satellite(
            name="da-voice-agent",
            attribution=attribution,
            installed=True,
            description=None,
            version=None,
            active_wake_words=[wake_words[0][0]],
            max_active_wake_words=1,
            supports_trigger=True,
        ),
    )


@dataclass
class TunnelConnection:
    """One upgraded connection, seen from the device."""

    request: str
    writer: asyncio.StreamWriter
    events: asyncio.Queue[Event] = field(default_factory=asyncio.Queue)
    closed: asyncio.Event = field(default_factory=asyncio.Event)

    async def send(self, event: Event) -> None:
        await async_write_event(event, self.writer)

    async def expect(self, event_type: str, timeout: float = 2) -> Event:
        """The next event of this type Home Assistant sent, skipping others
        (such as ``transcribe``) the device has no use for."""
        async with asyncio.timeout(timeout):
            while (event := await self.events.get()).type != event_type:
                pass
        return event

    async def close(self) -> None:
        self.writer.close()


class FakeVoiceDevice:
    """Serves the tunnel; ``statuses`` scripts the answers, one per connection."""

    def __init__(self, cert: Path, key: Path, token: str) -> None:
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(cert, key)
        self.token = token
        self.statuses: list[int] = []
        self.requests: list[str] = []
        self.connections: asyncio.Queue[TunnelConnection] = asyncio.Queue()
        self._server: asyncio.Server | None = None
        self._writers: list[asyncio.StreamWriter] = []
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, ssl=self._ctx
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for writer in self._writers:
            writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def next_connection(self, timeout: float = 5) -> TunnelConnection:
        async with asyncio.timeout(timeout):
            return await self.connections.get()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writers.append(writer)
        try:
            request = (await reader.readuntil(b"\r\n\r\n")).decode()
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()
            return
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 101
        if status == 101 and f"Bearer {self.token}" not in request:
            status = 401
        head = f"HTTP/1.1 {status} {_REASONS[status]}\r\n"
        if status == 101:
            head += "Connection: Upgrade\r\nUpgrade: wyoming\r\n\r\n"
        else:
            head += "Content-Length: 0\r\n\r\n"
        writer.write(head.encode())
        await writer.drain()
        if status != 101:
            writer.close()
            return
        conn = TunnelConnection(request=request, writer=writer)
        self.connections.put_nowait(conn)
        try:
            while (event := await async_read_event(reader)) is not None:
                if Ping.is_type(event.type):
                    await conn.send(Pong(text=Ping.from_event(event).text).event())
                    continue
                conn.events.put_nowait(event)
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass
        finally:
            conn.closed.set()
            writer.close()
