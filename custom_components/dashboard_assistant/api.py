"""HTTP + SSE client for the Dashboard Assistant daemon API (daemon/ha.go)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import ssl
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
from homeassistant.util.ssl import get_default_no_verify_context

from .const import LOGGER


class DashboardAssistantError(Exception):
    """Base error talking to the daemon.

    An HTTP error carries its status and the device's own words (``reason``),
    which may be worth showing: the license server's reason for refusing a
    key, say.
    """

    def __init__(
        self, message: str, *, status: int | None = None, reason: str = ""
    ) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class DashboardAssistantAuthError(DashboardAssistantError):
    """The bearer token was rejected (HTTP 401)."""


class DashboardAssistantConnectionError(DashboardAssistantError):
    """The daemon could not be reached."""


class DashboardAssistantRejectedError(DashboardAssistantError):
    """The device understood the request and refused it (HTTP 400)."""


class DashboardAssistantPairingClosedError(DashboardAssistantError):
    """The device is not currently in pairing mode (HTTP 403)."""


class DashboardAssistantCertMismatchError(DashboardAssistantError):
    """The device presented a different TLS certificate than the pinned one.

    Its own class, and caught ahead of aiohttp.ClientError, because
    ServerFingerprintMismatch subclasses ClientError: left to fall through it
    would surface as a plain connection failure, and "this is not the device you
    paired with" would read as "the device is offline". The benign cause is a
    factory reset, which regenerates the certificate -- reauth re-pins.
    """


class DashboardAssistantNoVoiceError(DashboardAssistantError):
    """The device has no voice assistant app (HTTP 404 on the voice tunnel)."""


class DashboardAssistantTunnelBusyError(DashboardAssistantError):
    """Another voice tunnel to the device is still open (HTTP 409)."""


class DashboardAssistantVoiceOffError(DashboardAssistantError):
    """The voice assistant is switched off, or its agent is not reachable
    (HTTP 503 on the voice tunnel)."""


_TUNNEL_ERRORS: dict[int, type[DashboardAssistantError]] = {
    401: DashboardAssistantAuthError,
    404: DashboardAssistantNoVoiceError,
    409: DashboardAssistantTunnelBusyError,
    503: DashboardAssistantVoiceOffError,
}


def pin_for(fingerprint: str) -> aiohttp.Fingerprint:
    """The per-request ``ssl`` argument for a device's pinned certificate.

    Per-request rather than per-session on purpose: Home Assistant shares one
    aiohttp connector process-wide, so a custom SSLContext on the session would
    leak into every other integration, and building our own connector would lose
    HA's DNS resolver, connection limits and shutdown hooks. aiohttp resolves
    ``ssl`` per request, so a Fingerprint here overrides the shared connector for
    this call alone -- and selects the unverified context, which is what we want:
    the certificate is self-signed and the device is reached at an IP that
    changes on DHCP renewal, so there is no chain and no hostname worth checking.
    The fingerprint identifies the machine instead.
    """
    return aiohttp.Fingerprint(bytes.fromhex(fingerprint))


async def async_fetch_fingerprint(hass: Any, host: str, port: int) -> str:
    """SHA-256 of the device's TLS certificate, for pinning on first contact.

    This is the "first use" of trust-on-first-use: the certificate is accepted
    unseen, and every later connection must present the same one. That protects
    the session against anyone who arrives afterwards; it does not protect
    against an attacker already intercepting at this moment, which is accepted
    (the threat being closed is passive capture, not active interception).

    Runs in an executor: ssl.get_server_certificate blocks on the network, and
    Home Assistant's event loop must not.
    """

    def _fetch() -> str:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        pem = ssl.get_server_certificate((host, port), timeout=10)
        der = ssl.PEM_cert_to_DER_cert(pem)
        return hashlib.sha256(der).hexdigest()

    try:
        return await hass.async_add_executor_job(_fetch)
    except OSError as err:
        raise DashboardAssistantConnectionError(str(err)) from err


async def async_identify(
    session: aiohttp.ClientSession, host: str, port: int
) -> dict[str, Any]:
    """Fetch the device's stable identity (``node_id``, ``name``, ``tls_port``).

    Unauthenticated, side-effect free and in the clear, on the port the device
    advertises over mDNS: the config flow calls it during discovery to key on a
    stable id instead of the IP, so one device is one Home Assistant entry
    regardless of address, and to learn where its TLS listener is.
    """
    url = f"http://{host}:{port}/api/ha/identify"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status >= 400:
                text = await resp.text()
                raise DashboardAssistantError(f"HTTP {resp.status}: {text.strip()}")
            return await resp.json()
    except aiohttp.ServerFingerprintMismatch as err:
        raise DashboardAssistantCertMismatchError(str(err)) from err
    except aiohttp.ClientError as err:
        raise DashboardAssistantConnectionError(str(err)) from err


async def async_pair(
    session: aiohttp.ClientSession, host: str, port: int, fingerprint: str
) -> dict[str, Any]:
    """Fetch the API token from a device whose pairing window is open.

    The daemon returns the token (plus ``node_id`` and ``name``) only while the
    device has not yet been paired — or where the build sets pairAutoConfirm —
    so no one has to read or type it. A device only pairs once, which is what
    stops a stranger on the network adopting the panel. The call carries no
    auth: the gate is the pairing window, not a token the caller does not yet
    have. Raises :class:`DashboardAssistantPairingClosedError` when the window
    is closed.
    """
    url = f"https://{host}:{port}/api/ha/pair"
    try:
        async with session.post(
            url,
            timeout=aiohttp.ClientTimeout(total=15),
            ssl=pin_for(fingerprint),
        ) as resp:
            if resp.status == 403:
                raise DashboardAssistantPairingClosedError("pairing window not open")
            if resp.status >= 400:
                text = await resp.text()
                raise DashboardAssistantError(f"HTTP {resp.status}: {text.strip()}")
            return await resp.json()
    except aiohttp.ServerFingerprintMismatch as err:
        raise DashboardAssistantCertMismatchError(str(err)) from err
    except aiohttp.ClientError as err:
        raise DashboardAssistantConnectionError(str(err)) from err


class DashboardAssistantClient:
    """Thin async wrapper over the daemon's authenticated LAN API.

    All state-changing commands (display/page/zoom/theme) return the full state
    snapshot the daemon computes after applying them, so callers can push it
    straight into the coordinator for instant feedback.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        port: int,
        token: str,
        fingerprint: str,
    ) -> None:
        self._session = session
        self._host = host
        self._port = port
        self._ssl = pin_for(fingerprint)
        self._base = f"https://{host}:{port}/api/ha"
        self._headers = {"Authorization": f"Bearer {token}"}

    @property
    def host(self) -> str:
        """The address Home Assistant reaches the device at."""
        return self._host

    @property
    def events_url(self) -> str:
        """URL of the SSE stream."""
        return f"{self._base}/events"

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | bytes | None = None,
        timeout: float = 15,
    ) -> Any:
        url = f"{self._base}{path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=self._headers,
                json=None if isinstance(payload, bytes) else payload,
                data=payload if isinstance(payload, bytes) else None,
                timeout=aiohttp.ClientTimeout(total=timeout),
                ssl=self._ssl,
            ) as resp:
                if resp.status == 401:
                    raise DashboardAssistantAuthError("invalid API token")
                if resp.status >= 400:
                    text = await resp.text()
                    # Only a 400 is the device refusing what was sent; a 404,
                    # 408 or 429 says nothing about whether the choice is valid.
                    error = (
                        DashboardAssistantRejectedError
                        if resp.status == 400
                        else DashboardAssistantError
                    )
                    raise error(
                        f"HTTP {resp.status}: {text.strip()}",
                        status=resp.status,
                        reason=text.strip(),
                    )
                if resp.content_type == "application/json":
                    return await resp.json()
                return await resp.read()
        except aiohttp.ServerFingerprintMismatch as err:
            raise DashboardAssistantCertMismatchError(str(err)) from err
        except aiohttp.ClientError as err:
            raise DashboardAssistantConnectionError(str(err)) from err
        except TimeoutError as err:
            # The total timeout raises a bare TimeoutError, not a ClientError.
            raise DashboardAssistantConnectionError(
                f"no answer within {timeout:g}s"
            ) from err

    async def async_get_info(self) -> dict[str, Any]:
        """Device identity + capabilities. Also validates the token."""
        return await self._request("GET", "/info")

    async def async_get_state(self) -> dict[str, Any]:
        """Full state snapshot."""
        return await self._request("GET", "/state")

    async def async_kiosk_login(
        self, token: str, ha_url: str | None = None
    ) -> dict[str, Any]:
        """Stage a Home Assistant login on the device.

        Hands the kiosk a long-lived access token so its browser signs in
        automatically — no one has to type HA credentials on the device — and
        optionally Home Assistant's URL, the only origin the kiosk signs in on.
        The daemon persists them and relaunches the kiosk.
        """
        payload: dict[str, Any] = {"token": token}
        if ha_url:
            payload["ha_url"] = ha_url
        return await self._request("POST", "/kiosk_login", payload)

    async def async_set_display(
        self, *, on: bool | None = None, brightness: int | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if on is not None:
            payload["on"] = on
        if brightness is not None:
            payload["brightness"] = brightness
        return await self._request("POST", "/display", payload)

    async def async_set_page(
        self, *, select: str | None = None, direction: str | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if select is not None:
            payload["select"] = select
        if direction is not None:
            payload["dir"] = direction
        return await self._request("POST", "/page", payload)

    async def async_set_pages(self, pages: list[dict[str, str]]) -> dict[str, Any]:
        """Replace the device's page list ({"name", "url"} each, in order)."""
        return await self._request("POST", "/pages", {"pages": pages})

    async def async_set_region(self, timezone: str, locale: str) -> dict[str, Any]:
        """Set the device's timezone (IANA name) and locale (BCP 47 tag).

        A locale change relaunches the kiosk, so the browser and the on-screen
        keyboard start in it; a timezone change applies without one. The
        relaunch can delay the answer, hence the longer timeout.
        """
        return await self._request(
            "POST", "/region", {"timezone": timezone, "locale": locale}, timeout=60
        )

    async def async_set_zoom(self, percent: int) -> dict[str, Any]:
        return await self._request("POST", "/zoom", {"percent": percent})

    async def async_set_theme(self, dark: bool) -> dict[str, Any]:
        return await self._request("POST", "/theme", {"dark": dark})

    async def async_set_bar(self, visible: bool) -> dict[str, Any]:
        return await self._request("POST", "/bar", {"visible": visible})

    async def async_set_battery(
        self, *, charge_start: int | None = None, charge_end: int | None = None
    ) -> dict[str, Any]:
        """Set the battery's charge thresholds in percent: charging begins
        below the start and stops at the end. The snapshot it answers with
        carries what the battery accepted, which a driver may have adjusted."""
        body = {
            k: v
            for k, v in {"charge_start": charge_start, "charge_end": charge_end}.items()
            if v is not None
        }
        return await self._request("POST", "/battery", body)

    async def async_set_rotation(self, degrees: int) -> dict[str, Any]:
        return await self._request("POST", "/rotation", {"degrees": degrees})

    async def async_set_audio(
        self, output: str | None = None, input: str | None = None
    ) -> dict[str, Any]:
        """Make a sink the device's audio output and/or a source its audio
        input, each by its PipeWire node name."""
        body = {
            k: v for k, v in {"output": output, "input": input}.items() if v is not None
        }
        return await self._request("POST", "/audio", body)

    async def async_set_sendspin(self, on: bool) -> dict[str, Any]:
        return await self._request("POST", "/sendspin", {"on": on})

    async def async_set_voice(
        self,
        *,
        on: bool | None = None,
        wake_word: str | None = None,
        sensitivity: float | None = None,
    ) -> dict[str, Any]:
        """Switch the voice assistant on or off, pick its wake word (an id from
        the snapshot's ``voice.wake_words``), or set how sensitive the wake word
        is: added to the model's cutoff, so negative triggers more easily."""
        payload: dict[str, Any] = {}
        if on is not None:
            payload["on"] = on
        if wake_word is not None:
            payload["wake_word"] = wake_word
        if sensitivity is not None:
            payload["sensitivity"] = sensitivity
        return await self._request("POST", "/voice", payload)

    async def async_set_license(self, key: str) -> dict[str, Any]:
        """Give the device its license key; an empty key removes it.

        The device checks the key with the license server before it answers,
        so a refused key comes back as a 400 with the server's reason, and an
        unreachable license server as a 502. It waits up to 30 s for the
        license server, hence the longer timeout.
        """
        return await self._request("POST", "/license", {"key": key}, timeout=45)

    async def async_immich_albums(self, url: str, api_key: str) -> list[dict[str, Any]]:
        """The albums an Immich API key can read, asked by the device, which
        talks to Immich itself. A key or server Immich refuses is a 400 with
        the reason."""
        data = await self._request(
            "POST", "/immich/albums", {"url": url, "api_key": api_key}, timeout=45
        )
        return list(data.get("albums") or [])

    async def async_set_immich(
        self, url: str, api_key: str, album: str
    ) -> dict[str, Any]:
        """Set the Immich screen saver's server, key and album (empty: the whole
        library); an empty url removes them. The device checks them with Immich
        first, hence the longer timeout."""
        return await self._request(
            "POST",
            "/immich",
            {"url": url, "api_key": api_key, "album": album},
            timeout=45,
        )

    async def async_ring(self) -> str:
        """Start a temporary preview, unless the device is taking a SIP call."""
        return (await self._request("POST", "/doorbell", {}))["session"]

    async def async_camera_frame(self, session: str, frame: bytes) -> bool:
        """An expired or dismissed session must never reopen the window."""
        result = await self._request(
            "POST", f"/doorbell?session={session}", frame, timeout=5
        )
        return result["session"] == session

    async def async_set_intercom(self, **changes: Any) -> dict[str, Any]:
        """Change the intercom's settings: any of ``on``, ``registrar``,
        ``username``, ``password``, ``door_station`` and ``door_code``. What
        is left out stays as it is; an empty door code removes it. A new
        account or door station restarts the device's SIP client. TLS only on
        the device, as every request here is."""
        return await self._request("POST", "/intercom", changes)

    async def async_intercom_call(self, action: str) -> dict[str, Any]:
        """Act on the intercom's call: ``answer``, ``hangup`` or ``door`` (send
        the door code, during a call only). Nothing to act on is a 409."""
        return await self._request("POST", "/intercom/call", {"action": action})

    async def async_open_voice_tunnel(
        self, timeout: float = 10
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open the voice tunnel: an HTTP upgrade to Wyoming (ADR 0018).

        A raw connection rather than an aiohttp request, because after the
        ``101 Switching Protocols`` the socket carries Wyoming events both ways
        for as long as the voice assistant is on. It is pinned like every other
        request (see pin_for): the certificate is checked against the stored
        fingerprint after the handshake and before the token is sent. Returns
        the streams positioned right after the response headers.
        """
        writer: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(timeout):
                reader, writer = await asyncio.open_connection(
                    self._host, self._port, ssl=get_default_no_verify_context()
                )
                ssl_object = writer.get_extra_info("ssl_object")
                der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
                got = hashlib.sha256(der or b"").digest()
                if not hmac.compare_digest(got, self._ssl.fingerprint):
                    raise DashboardAssistantCertMismatchError(
                        f"expected certificate {self._ssl.fingerprint.hex()}, "
                        f"got {got.hex()}"
                    )
                host = f"[{self._host}]" if ":" in self._host else self._host
                writer.write(
                    (
                        "GET /api/ha/voice HTTP/1.1\r\n"
                        f"Host: {host}:{self._port}\r\n"
                        f"Authorization: {self._headers['Authorization']}\r\n"
                        "Connection: Upgrade\r\n"
                        "Upgrade: wyoming\r\n"
                        "\r\n"
                    ).encode()
                )
                await writer.drain()
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        except DashboardAssistantError:
            if writer is not None:
                writer.close()
            raise
        except (OSError, TimeoutError, asyncio.IncompleteReadError) as err:
            if writer is not None:
                writer.close()
            raise DashboardAssistantConnectionError(
                str(err) or type(err).__name__
            ) from err

        status_line, *header_lines = head.split("\r\n")
        parts = status_line.split(" ", 2)
        status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        headers = {
            name.strip().lower(): value.strip().lower()
            for name, _, value in (line.partition(":") for line in header_lines)
        }
        if status == 101 and headers.get("upgrade") == "wyoming":
            return reader, writer
        writer.close()
        error = _TUNNEL_ERRORS.get(status, DashboardAssistantError)
        raise error(f"voice tunnel: {status_line}")

    async def async_set_vnc(
        self, *, on: bool | None = None, timeout: int | None = None
    ) -> dict[str, Any]:
        """Switch VNC on or off, or set its auto-close timeout in minutes (0 = never)."""
        payload: dict[str, Any] = {}
        if on is not None:
            payload["on"] = on
        if timeout is not None:
            payload["timeout"] = timeout
        return await self._request("POST", "/vnc", payload)

    async def async_set_screensaver(
        self,
        *,
        active: bool | None = None,
        name: str | None = None,
        weather: dict[str, Any] | None = None,
        timeout: int | None = None,
        brightness: int | None = None,
    ) -> dict[str, Any]:
        """Start/stop the screen saver, pick which one, set the idle timeout or
        the panel brightness while it shows.

        ``timeout`` is in minutes; 0 disables the idle trigger. ``brightness``
        is 0..100; 0 leaves the brightness alone.
        """
        payload: dict[str, Any] = {}
        if active is not None:
            payload["active"] = active
        if name is not None:
            payload["name"] = name
        if timeout is not None:
            payload["timeout"] = timeout
        if brightness is not None:
            payload["brightness"] = brightness
        if weather is not None:
            payload["weather"] = weather
        return await self._request("POST", "/screensaver", payload)

    async def async_power(self, action: str) -> None:
        await self._request("POST", "/power", {"action": action})

    async def async_reset(self) -> None:
        """Factory-reset the device: clear provisioning and Wi-Fi, then reboot.

        The device regenerates its API token on the next boot, so the entry
        that sent this can never connect again.
        """
        await self._request("POST", "/reset")

    async def async_roll_back(self, generation: int) -> None:
        """Boot an earlier generation; the device switches to it and reboots."""
        await self._request("POST", "/rollback", {"generation": generation})

    async def async_check_updates(self) -> None:
        """Have the device check its release source now, not on its schedule.

        The device answers once the check is done, which is a round trip to
        GitHub on its side, so this allows longer than the default timeout.
        """
        await self._request("POST", "/check_updates", timeout=30)

    async def async_install_update(self) -> None:
        await self._request("POST", "/update")

    async def async_install_version(self, tag: str) -> None:
        """Switch the device to a specific released tag (picker install).

        Any discovered release the daemon knows about — newer or older (a
        downgrade), stable or prerelease. The daemon validates the tag against
        its known release set and then drives the same privileged rebuild as a
        normal update.
        """
        await self._request("POST", "/install_version", {"tag": tag})

    async def async_reload(self) -> None:
        """Load the page the kiosk browser is on again."""
        await self._request("POST", "/reload", {})

    async def async_take_screenshot(self) -> None:
        await self._request("POST", "/screenshot")

    async def async_get_screenshot(self) -> bytes:
        """Fetch the latest captured screenshot as raw JPEG bytes."""
        return await self._request("GET", "/screenshot.jpg")

    async def async_stream_events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield state snapshots from the SSE stream until the connection drops.

        Keep-alive comment lines (starting with ``:``) are ignored. Each event is
        a single-line ``data:`` payload carrying a full snapshot.
        """
        async with self._session.get(
            self.events_url,
            headers={**self._headers, "Accept": "text/event-stream"},
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=60),
            ssl=self._ssl,
        ) as resp:
            if resp.status == 401:
                raise DashboardAssistantAuthError("invalid API token")
            resp.raise_for_status()
            async for raw in resp.content:
                line = raw.decode("utf-8", "replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if not data:
                    continue
                try:
                    yield json.loads(data)
                except json.JSONDecodeError:
                    LOGGER.debug("dropping malformed SSE frame: %s", data)
