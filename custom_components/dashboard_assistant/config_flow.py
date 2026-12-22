"""Config flow for Dashboard Assistant."""

from __future__ import annotations

import asyncio
import functools
import zoneinfo
from typing import Any
from urllib.parse import urlparse

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.generated.languages import LANGUAGES
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    LanguageSelector,
    LanguageSelectorConfig,
    ObjectSelector,
    ObjectSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import (
    DashboardAssistantAuthError,
    DashboardAssistantCertMismatchError,
    DashboardAssistantClient,
    DashboardAssistantError,
    DashboardAssistantPairingClosedError,
    DashboardAssistantRejectedError,
    async_fetch_fingerprint,
    async_identify,
    async_pair,
)
from .const import (
    CONF_CERT_FINGERPRINT,
    CONF_IMMICH_ALBUM,
    CONF_IMMICH_API_KEY,
    CONF_IMMICH_URL,
    CONF_INTERCOM_DOOR_CODE,
    CONF_INTERCOM_DOOR_STATION,
    CONF_INTERCOM_PASSWORD,
    CONF_INTERCOM_QUICK_DIAL,
    CONF_INTERCOM_REGISTRAR,
    CONF_INTERCOM_USERNAME,
    CONF_LICENSE_KEY,
    CONF_REMOVE_DOOR_CODE,
    CONF_CHANGE_IMMICH,
    CONF_REMOVE_IMMICH,
    CONF_REMOVE_LICENSE,
    CONF_LOCALE,
    CONF_PAGES,
    CONF_TIMEZONE,
    DEFAULT_PORT,
    DOMAIN,
)
from .provision import (
    async_ha_pages,
    async_kiosk_is_admin,
    ha_base_url,
    ha_page_url,
    ha_page_value,
)


class DashboardAssistantConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Dashboard Assistant."""

    VERSION = 1
    # 1.3: the home became the first page (see async_migrate_entry).
    MINOR_VERSION = 3

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """The device's pages and, on a device that has them, its region."""
        return DashboardAssistantOptionsFlow()

    def __init__(self) -> None:
        self._host: str | None = None
        self._port: int = DEFAULT_PORT
        self._name: str | None = None
        # The device's certificate, pinned when the user confirms and carried
        # into the entry.
        self._fingerprint: str | None = None

    async def _validate(
        self, host: str, port: int, token: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return (info, error_code)."""
        assert self._fingerprint is not None
        session = async_get_clientsession(self.hass)
        client = DashboardAssistantClient(session, host, port, token, self._fingerprint)
        try:
            info = await client.async_get_info()
        except DashboardAssistantAuthError:
            return None, "invalid_auth"
        except DashboardAssistantCertMismatchError:
            return None, "cert_mismatch"
        except DashboardAssistantError:
            return None, "cannot_connect"
        return info, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a device by its address, where discovery cannot reach it.

        mDNS stays inside one network segment, so a device on another VLAN is
        never discovered. The address is all that is asked for: the token still
        never leaves the device except through pairing.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            self._port = DEFAULT_PORT
            error = await self._async_identify(attempts=1)
            if error is None:
                return await self.async_step_zeroconf_confirm()
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_HOST, default=self._host or ""): str}
            ),
            errors=errors,
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle a device discovered over mDNS."""
        self._host = discovery_info.host
        self._port = discovery_info.port or DEFAULT_PORT
        self._name = discovery_info.name.removesuffix(
            "._dashboard-assistant._tcp.local."
        )
        # The device's API can be briefly unready right at boot, so retry a little.
        # If it still can't be reached, abort: HA re-fires discovery when the
        # device re-announces.
        error = await self._async_identify(attempts=3)
        if error is not None:
            return self.async_abort(reason=error)
        return await self.async_step_zeroconf_confirm()

    async def _async_identify(self, *, attempts: int) -> str | None:
        """Identify the device at self._host, ready it for pairing.

        Returns an error code, or None when the flow can go on to confirm.

        Identify keys the flow on the device's stable node id — so every address
        it's reached at (IPv4/IPv6/…, discovered or typed) and any later DHCP
        change map to one entry — and titles the card with its friendly name
        rather than the raw mDNS instance name ("Dashboard Assistant on <host>").
        There is no fallback to an address-based id: an address-keyed flow would
        not de-duplicate against the node-id one, showing a spurious second card.
        """
        assert self._host is not None
        ident = None
        session = async_get_clientsession(self.hass)
        for attempt in range(attempts):
            try:
                ident = await async_identify(session, self._host, self._port)
                break
            except DashboardAssistantError:
                if attempt < attempts - 1:
                    await asyncio.sleep(2)
        if not ident or not ident.get("node_id"):
            return "cannot_connect"

        self._name = ident.get("name") or self._name

        # Pairing hands over the device token, and kiosk_login later pushes a
        # long-lived Home Assistant credential, so neither may cross the network
        # in the clear. A device that offers no TLS is not offered at all.
        if not ident.get("tls_port"):
            return "tls_required"
        self._port = int(ident["tls_port"])
        # Read the certificate now, so a device whose TLS listener is not
        # answering does not get a card that can never pair.
        try:
            self._fingerprint = await async_fetch_fingerprint(
                self.hass, self._host, self._port
            )
        except DashboardAssistantError:
            return "cannot_connect"

        await self.async_set_unique_id(ident["node_id"])
        # Deliberately NOT updating the fingerprint here. Rediscovery rewrites
        # entry data with no user interaction, so a spoofed mDNS record could
        # otherwise silently re-pin a configured device. A device whose
        # certificate really changed (a factory reset) is deleted and re-added.
        self._abort_if_unique_id_configured(
            updates={CONF_HOST: self._host, CONF_PORT: self._port}
        )
        self.context["title_placeholders"] = {"name": self._name or self._host}
        return None

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding the discovered device, then fetch its token by pairing.

        A fresh device pairs openly, so confirming just works. An already-paired
        device refuses, and has to be factory-reset before Submit can succeed.
        """
        errors: dict[str, str] = {}
        if user_input is not None:
            assert self._host is not None
            session = async_get_clientsession(self.hass)
            try:
                # Pin the certificate the device has now. A card can wait for
                # days, and a factory reset in between gives the device a new
                # one; the pin taken at discovery would then fail every Submit.
                # Confirming is the moment trust is actually given.
                self._fingerprint = await async_fetch_fingerprint(
                    self.hass, self._host, self._port
                )
                result = await async_pair(
                    session, self._host, self._port, self._fingerprint
                )
            except DashboardAssistantPairingClosedError:
                errors["base"] = "pairing_closed"
            except DashboardAssistantCertMismatchError:
                errors["base"] = "cert_mismatch"
            except DashboardAssistantError:
                errors["base"] = "cannot_connect"
            else:
                token = result["token"]
                info, error = await self._validate(self._host, self._port, token)
                if error:
                    errors["base"] = error
                else:
                    await self.async_set_unique_id(
                        info["node_id"], raise_on_progress=False
                    )
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=info.get("name") or self._name or "Dashboard Assistant",
                        data={
                            CONF_HOST: self._host,
                            CONF_PORT: self._port,
                            CONF_TOKEN: token,
                            CONF_CERT_FINGERPRINT: self._fingerprint,
                        },
                    )

        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"name": self._name or self._host},
            errors=errors,
        )


class DashboardAssistantOptionsFlow(OptionsFlow):
    """Edit the device's preferences: its pages and its region.

    Preferences rather than connection data, so they live here and not in the
    config flow: pairing stays one click, and they can change at any time.
    Nothing is stored here: the device keeps the one copy of each, so every
    form starts from what the device reports and saving writes straight back
    to it.

    A menu picks the form, so each saves on its own: changing the timezone
    never rewrites the page list. A device too old to have a region or a
    license check reports neither, and goes straight to its pages.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            # Everything here comes from the device, so there is nothing to show.
            return self.async_abort(reason="device_unavailable")
        data = entry.runtime_data.data
        menu = ["pages"]
        if _region(data) is not None:
            menu.append("region")
        if isinstance(data.get("license"), dict):
            menu.append("license")
        if isinstance(data.get("immich"), dict):
            menu.append("immich")
        if isinstance(data.get("intercom"), dict):
            menu.append("intercom")
        if menu == ["pages"]:
            return await self.async_step_pages()
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_pages(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The device's pages, the first of which is its home.

        Each page is a Home Assistant page, picked from its dashboards and
        their tabs, or any website. The device starts on the first page and its
        Home button goes back to it. The device keeps its page list as names
        and URLs. No reload: the coordinator's update re-pushes the login if it
        needs to (see wanted_kiosk_url).
        """
        if self.config_entry.state is not ConfigEntryState.LOADED:
            # Unloaded since the menu was shown: runtime_data is gone.
            return self.async_abort(reason="device_unavailable")
        coordinator = self.config_entry.runtime_data
        base = ha_base_url(self.hass)
        ha_pages = await async_ha_pages(
            self.hass, await async_kiosk_is_admin(self.hass, self.config_entry)
        )

        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            pages = user_input.get(CONF_PAGES, [])
            try:
                wanted = _to_device(pages, base, dict(ha_pages))
            except _PageError as err:
                errors[CONF_PAGES] = err.key
                placeholders["page"] = err.page
            else:
                try:
                    await _write_pages(coordinator, wanted)
                except DashboardAssistantError:
                    errors["base"] = "cannot_connect"
                else:
                    return self.async_create_entry(data={})
        else:
            pages = _to_form(
                _device_pages(coordinator.data), base, [value for value, _ in ha_pages]
            )

        return self.async_show_form(
            step_id="pages",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_PAGES, default=pages): ObjectSelector(
                        ObjectSelectorConfig(
                            fields={
                                "name": {"selector": {"text": {}}},
                                "ha_page": {
                                    "selector": {
                                        "select": {
                                            "options": [
                                                SelectOptionDict(
                                                    value=value, label=label
                                                )
                                                for value, label in ha_pages
                                            ],
                                            "mode": SelectSelectorMode.DROPDOWN,
                                        }
                                    }
                                },
                                "url": {"selector": {"text": {"type": "url"}}},
                            },
                            multiple=True,
                            label_field="name",
                            translation_key=CONF_PAGES,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_region(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The device's timezone and language.

        The timezone sets the clock on the screen saver and in every page; the
        language is the browser's, so pages that follow it (Home Assistant's own,
        unless the device's user picked one in their profile) show in it, and the
        on-screen keyboard's layout. Saving always sends both, even unchanged:
        the device restarts the kiosk only when the language changes, and
        re-applies a timezone it failed to set, so an unchanged save is the
        repair.

        Both lists offer the device's own value as it reports it (en-US, not
        the closest Home Assistant language), so what the user picks is what
        is sent: there is no mapping to undo.
        """
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="device_unavailable")
        coordinator = entry.runtime_data
        device = _region(coordinator.data)
        if device is None:
            # The device stopped reporting one since the menu was shown
            # (rolled back to an older OS, say).
            return self.async_abort(reason="region_unavailable")

        errors: dict[str, str] = {}
        shown = dict(device)
        if user_input is not None:
            wanted = {
                CONF_TIMEZONE: user_input[CONF_TIMEZONE],
                CONF_LOCALE: user_input[CONF_LOCALE],
            }
            try:
                snapshot = await coordinator.client.async_set_region(
                    wanted[CONF_TIMEZONE], wanted[CONF_LOCALE]
                )
            except DashboardAssistantRejectedError:
                errors["base"] = "region_rejected"
            except DashboardAssistantError:
                errors["base"] = "cannot_connect"
            else:
                coordinator.apply_snapshot(snapshot)
                return self.async_create_entry(data={})
            shown = wanted

        timezones = await self.hass.async_add_executor_job(_timezones)
        return self.async_show_form(
            step_id="region",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_TIMEZONE, default=shown[CONF_TIMEZONE]
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=sorted({*timezones, device[CONF_TIMEZONE]}),
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(
                        CONF_LOCALE, default=shown[CONF_LOCALE]
                    ): LanguageSelector(
                        LanguageSelectorConfig(
                            languages=sorted({*LANGUAGES, device[CONF_LOCALE]})
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                "ha_timezone": self.hass.config.time_zone,
                "ha_language": self.hass.config.language,
            },
        )

    async def async_step_license(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The device's license key, for the supporter features (voice).

        The device keeps the key and never reports it whole, so the field
        starts empty and an empty field changes nothing; removing the key is
        its own checkbox. The device checks a new key with the license server
        before it answers, so a refused key shows the server's reason here.
        """
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="device_unavailable")
        coordinator = entry.runtime_data
        license = coordinator.data.get("license")
        if not isinstance(license, dict):
            return self.async_abort(reason="license_unavailable")

        errors: dict[str, str] = {}
        placeholders = {
            "current": _license_summary(license),
            "reason": "",
            "sponsor_url": SPONSOR_URL,
        }
        if user_input is not None:
            key = "".join(user_input.get(CONF_LICENSE_KEY, "").split())
            if user_input.get(CONF_REMOVE_LICENSE):
                key = ""
            elif not key:
                return self.async_create_entry(data={})
            try:
                snapshot = await coordinator.client.async_set_license(key)
            except DashboardAssistantRejectedError as err:
                errors[CONF_LICENSE_KEY] = "license_rejected"
                placeholders["reason"] = err.reason
            except DashboardAssistantError as err:
                errors["base"] = (
                    "license_server_unreachable"
                    if err.status == 502
                    else "cannot_connect"
                )
            else:
                coordinator.apply_snapshot(snapshot)
                return self.async_create_entry(data={})

        return self.async_show_form(
            step_id="license",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_LICENSE_KEY, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_REMOVE_LICENSE, default=False): BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_immich(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure → Immich screen saver.

        A device that has Immich set up opens on the album list, from the key
        it keeps, so changing the album never asks for the key again. One that
        has not, or whose key Immich no longer takes, opens on the server and
        key.
        """
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="device_unavailable")
        coordinator = entry.runtime_data
        immich = coordinator.data.get("immich")
        if not isinstance(immich, dict):
            return self.async_abort(reason="immich_unavailable")
        if not immich.get("licensed"):
            return self.async_abort(
                reason="immich_needs_license",
                description_placeholders={"sponsor_url": SPONSOR_URL},
            )
        if not immich.get("configured"):
            return await self.async_step_immich_server()
        return await self._async_immich_albums(str(immich.get("url") or ""), "")

    async def _async_immich_albums(self, url: str, key: str) -> ConfigFlowResult:
        """Ask the device for the albums and go on to pick one; an empty key
        is the one the device keeps for this server. What Immich refuses goes
        back to the server and key, with the reason."""
        coordinator = self.config_entry.runtime_data
        try:
            albums = await coordinator.client.async_immich_albums(url, key)
        except DashboardAssistantRejectedError as err:
            return await self.async_step_immich_server(
                errors={CONF_IMMICH_API_KEY: "immich_rejected"}, reason=err.reason
            )
        except DashboardAssistantError:
            return await self.async_step_immich_server(
                errors={"base": "cannot_connect"}
            )
        self._immich = {"url": url, "api_key": key, "albums": albums}
        return await self.async_step_immich_album()

    async def async_step_immich_server(
        self,
        user_input: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
        reason: str = "",
    ) -> ConfigFlowResult:
        """The Immich screen saver's server and API key.

        The device keeps the key and never reports it, so the field starts
        empty, and left empty it keeps the device's key for the same server.
        Next is the album; removing the settings is its own checkbox.
        """
        coordinator = self.config_entry.runtime_data
        immich = coordinator.data.get("immich") or {}
        kept = str(immich.get("url") or "") if immich.get("configured") else ""
        errors = dict(errors or {})
        placeholders = {"current": _immich_summary(immich), "reason": reason}
        url = kept
        if user_input is not None:
            url = user_input.get(CONF_IMMICH_URL, "").strip().rstrip("/")
            key = "".join(user_input.get(CONF_IMMICH_API_KEY, "").split())
            if user_input.get(CONF_REMOVE_IMMICH):
                try:
                    snapshot = await coordinator.client.async_set_immich("", "", "")
                except DashboardAssistantError:
                    errors["base"] = "cannot_connect"
                else:
                    coordinator.apply_snapshot(snapshot)
                    return self.async_create_entry(data={})
            elif not key and (not kept or url != kept):
                errors[CONF_IMMICH_API_KEY] = "immich_key_needed"
            else:
                return await self._async_immich_albums(url, key)

        return self.async_show_form(
            step_id="immich_server",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_IMMICH_URL, default=url): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.URL)
                    ),
                    vol.Optional(CONF_IMMICH_API_KEY, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_REMOVE_IMMICH, default=False): BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_immich_album(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which photos: one album, or the whole library. A tick goes to the
        server and key instead."""
        coordinator = self.config_entry.runtime_data
        chosen = self._immich
        errors: dict[str, str] = {}
        placeholders = {"reason": ""}
        if user_input is not None:
            if user_input.get(CONF_CHANGE_IMMICH):
                return await self.async_step_immich_server()
            try:
                snapshot = await coordinator.client.async_set_immich(
                    chosen["url"], chosen["api_key"], _immich_album(user_input)
                )
            except DashboardAssistantRejectedError as err:
                errors["base"] = "immich_rejected"
                placeholders["reason"] = err.reason
            except DashboardAssistantError:
                errors["base"] = "cannot_connect"
            else:
                coordinator.apply_snapshot(snapshot)
                return self.async_create_entry(data={})

        current = str((coordinator.data.get("immich") or {}).get("album") or ALL_PHOTOS)
        options = [{"value": ALL_PHOTOS, "label": "All photos"}] + [
            {"value": str(a["id"]), "label": f"{a['name']} ({a.get('photos', 0)})"}
            for a in chosen["albums"]
        ]
        if current not in [o["value"] for o in options]:
            current = ALL_PHOTOS
        return self.async_show_form(
            step_id="immich_album",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_IMMICH_ALBUM, default=current): SelectSelector(
                        SelectSelectorConfig(
                            options=options,
                            mode=SelectSelectorMode.DROPDOWN,
                            translation_key="immich_album",
                        )
                    ),
                    vol.Optional(CONF_CHANGE_IMMICH, default=False): BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_intercom(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The intercom's SIP account, the door station and the code that
        opens the door.

        The door station is its number as the registrar presents it: its
        calls are rings, everyone else's just calls, which never open the
        door. Unlike the secrets it is always sent, so an empty one clears it.
        The device keeps the password and the door code and never reports
        them, so those fields start empty and an empty one changes nothing;
        removing the door code is its own checkbox. The device checks the
        values before it keeps any of them and says what it refused.
        """
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="device_unavailable")
        coordinator = entry.runtime_data
        intercom = coordinator.data.get("intercom")
        if not isinstance(intercom, dict):
            return self.async_abort(reason="intercom_unavailable")
        if not intercom.get("licensed"):
            return self.async_abort(
                reason="intercom_needs_license",
                description_placeholders={"sponsor_url": SPONSOR_URL},
            )

        errors: dict[str, str] = {}
        placeholders = {
            "current": _intercom_summary(intercom),
            "reason": "",
            "line": "",
        }
        registrar = str(intercom.get("registrar") or "")
        username = str(intercom.get("username") or "")
        door_station = str(intercom.get("door_station") or "")
        if user_input is not None:
            registrar = user_input.get(CONF_INTERCOM_REGISTRAR, "").strip()
            username = user_input.get(CONF_INTERCOM_USERNAME, "").strip()
            door_station = user_input.get(CONF_INTERCOM_DOOR_STATION, "").strip()
            changes: dict[str, Any] = {"registrar": registrar, "username": username}
            if password := user_input.get(CONF_INTERCOM_PASSWORD, ""):
                changes["password"] = password
            changes["door_station"] = door_station
            if "quick_dial" in intercom:
                quick_dial_text = user_input.get(CONF_INTERCOM_QUICK_DIAL, "")
                try:
                    quick_dial = parse_quick_dial(quick_dial_text)
                except ValueError as err:
                    errors[CONF_INTERCOM_QUICK_DIAL] = "quick_dial_invalid"
                    placeholders["line"] = str(err.args[0])
                else:
                    if quick_dial != intercom["quick_dial"]:
                        changes["quick_dial"] = quick_dial
            if "camera_set" in intercom:
                if user_input.get("remove_camera"):
                    changes["camera"] = ""
                elif camera := user_input.get("camera", "").strip():
                    changes["camera"] = camera
            door_code = "".join(user_input.get(CONF_INTERCOM_DOOR_CODE, "").split())
            if user_input.get(CONF_REMOVE_DOOR_CODE):
                changes["door_code"] = ""
            elif door_code:
                changes["door_code"] = door_code
            if not errors:
                try:
                    snapshot = await coordinator.client.async_set_intercom(**changes)
                except DashboardAssistantRejectedError as err:
                    errors["base"] = "intercom_rejected"
                    placeholders["reason"] = err.reason
                except DashboardAssistantError:
                    errors["base"] = "cannot_connect"
                else:
                    coordinator.apply_snapshot(snapshot)
                    return self.async_create_entry(data={})

        camera_fields = {}
        if "quick_dial" in intercom:
            shown = (
                user_input.get(CONF_INTERCOM_QUICK_DIAL, "")
                if user_input is not None
                else format_quick_dial(intercom["quick_dial"])
            )
            # Suggested, not a default: the form leaves an emptied optional
            # field out, a default would bring the list back, and a missing
            # one clears it above.
            camera_fields[
                vol.Optional(
                    CONF_INTERCOM_QUICK_DIAL, description={"suggested_value": shown}
                )
            ] = TextSelector(TextSelectorConfig(multiline=True))
        if "camera_set" in intercom:
            camera_fields[vol.Optional("camera", default="")] = TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            )
            if intercom["camera_set"]:
                camera_fields[vol.Optional("remove_camera", default=False)] = (
                    BooleanSelector()
                )

        return self.async_show_form(
            step_id="intercom",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_INTERCOM_REGISTRAR, default=registrar
                    ): TextSelector(),
                    vol.Required(
                        CONF_INTERCOM_USERNAME, default=username
                    ): TextSelector(),
                    vol.Optional(CONF_INTERCOM_PASSWORD, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(
                        CONF_INTERCOM_DOOR_STATION, default=door_station
                    ): TextSelector(),
                    **camera_fields,
                    vol.Optional(CONF_INTERCOM_DOOR_CODE, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(
                        CONF_REMOVE_DOOR_CODE, default=False
                    ): BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )


def parse_quick_dial(text: str) -> list[dict[str, str]]:
    """The quick-dial lines, ``Name = number``, split on the last ``=``.

    Blank lines are skipped. A line that is not ``Name = number`` raises
    ``ValueError`` carrying its 1-based line number. What a name or a number
    may contain is the device's to judge: it refuses the whole list.
    """
    entries = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        name, separator, number = line.rpartition("=")
        name, number = name.strip(), number.strip()
        if not separator or not name or not number:
            raise ValueError(line_number)
        entries.append({"name": name, "number": number})
    return entries


def format_quick_dial(entries: list[dict[str, str]]) -> str:
    return "\n".join(f"{e['name']} = {e['number']}" for e in entries)


# Where a license is bought; a placeholder, since hassfest refuses URLs in
# strings.json.
SPONSOR_URL = "https://dashboardassistant.org/sponsor/"


# The album choice for the whole library: Immich album ids are UUIDs, so this
# never names one, and it is a key the selector can translate.
ALL_PHOTOS = "all_photos"


def _immich_album(user_input: dict[str, Any]) -> str:
    album = str(user_input.get(CONF_IMMICH_ALBUM) or "")
    return "" if album == ALL_PHOTOS else album


def _immich_summary(immich: dict[str, Any]) -> str:
    """What the form says about the device's Immich settings: never the key."""
    if not immich.get("configured"):
        return "none"
    album = immich.get("album_name")
    return (
        f"{immich.get('url')}, album {album}"
        if album
        else f"{immich.get('url')}, all photos"
    )


def _intercom_summary(intercom: dict[str, Any]) -> str:
    """What the form says about the device's SIP account: never the password
    or the door code."""
    registrar = intercom.get("registrar")
    username = intercom.get("username")
    if not registrar or not username:
        return "none"
    station = intercom.get("door_station")
    station = f"door station {station}" if station else "no door station"
    door = "door code set" if intercom.get("door_code_set") else "no door code"
    return f"{username} at {registrar}, {station}, {door}"


def _license_summary(license: dict[str, Any]) -> str:
    """What the form says about the device's license: never the whole key."""
    if not license.get("key_set"):
        return "none"
    summary = f"key ending in {license.get('key') or '?'}"
    valid_until = str(license.get("valid_until") or "")
    if license.get("licensed") and valid_until:
        return f"{summary}, valid until {valid_until[:10]}"
    if license.get("last_error"):
        return f"{summary}, not valid: {license['last_error']}"
    return f"{summary}, not checked yet"


def _region(data: dict[str, Any]) -> dict[str, str] | None:
    """The device's timezone and locale, or None on an OS without a region.

    Only these two keys: anything else the device adds to its region is not
    the form's to send back.
    """
    region = data.get("region")
    if not isinstance(region, dict):
        return None
    timezone, locale = region.get("timezone"), region.get("locale")
    if not timezone or not locale:
        return None
    return {CONF_TIMEZONE: timezone, CONF_LOCALE: locale}


@functools.cache
def _timezones() -> frozenset[str]:
    """Every IANA timezone. Blocking the first time: it reads the
    zoneinfo files; the result is cached, as they do not change at runtime.

    Only Area/Location names and UTC: the rest of the database (EST5EDT,
    Factory, …) are legacy aliases nobody picks for a wall display. Etc/ is
    left out too: its GMT offsets have the opposite sign (Etc/GMT-5 is UTC+5),
    an easy wrong pick. A device already on one still gets it offered, so its
    form can be saved.
    """
    return frozenset(
        tz
        for tz in zoneinfo.available_timezones()
        if ("/" in tz and not tz.startswith("Etc/")) or tz == "UTC"
    )


class _PageError(Exception):
    """A page the form refuses: the error's translation key, and the page it
    names (``{page}`` in the message) so the user knows which to open."""

    def __init__(self, key: str, page: str) -> None:
        super().__init__(key)
        self.key = key
        self.page = page


def _device_pages(data: dict[str, Any]) -> list[dict[str, str]]:
    """The device's page list, as it reports it."""
    return [{"name": p["name"], "url": p["url"]} for p in data["page"]["list"]]


def _to_form(
    pages: list[dict[str, str]], base: str | None, values: list[str]
) -> list[dict[str, str]]:
    """Device pages as the form shows them: a URL that is one of Home
    Assistant's pages as that page, anything else as a website."""
    shown = []
    for page in pages:
        value = ha_page_value(base, page["url"], values) if base else None
        if value is None:
            shown.append({"name": page["name"], "url": page["url"]})
        else:
            shown.append({"name": page["name"], "ha_page": value})
    return shown


def _to_device(
    pages: list[dict[str, Any]], base: str | None, labels: dict[str, str]
) -> list[dict[str, str]]:
    """Form pages as the device keeps them: a name and a URL each.

    Each needs exactly one of a Home Assistant page and a website, and a
    website the same check the device makes, so a refusal keeps the user in
    the form. An unnamed Home Assistant page is named after it.
    """
    out = []
    for position, page in enumerate(pages, start=1):
        name = str(page.get("name") or "").strip()
        ha_page = str(page.get("ha_page") or "").strip()
        url = str(page.get("url") or "").strip()
        shown = name or f"Page {position}"
        if ha_page and url:
            raise _PageError("page_has_both", shown)
        if not ha_page and not url:
            raise _PageError("page_has_neither", shown)
        if ha_page:
            if base is None:
                raise _PageError("no_ha_url", shown)
            out.append(
                {
                    "name": name or labels.get(ha_page, ha_page),
                    "url": ha_page_url(base, ha_page),
                }
            )
            continue
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise _PageError("invalid_url", shown)
        out.append({"name": name, "url": url})
    return out


async def _write_pages(coordinator: Any, wanted: list[dict[str, str]]) -> None:
    """Make the device's page list exactly ``wanted``, in order."""
    if wanted == _device_pages(coordinator.data):
        return  # an unchanged list should not rewrite the device's
    snapshot = await coordinator.client.async_set_pages(wanted)
    coordinator.async_set_updated_data(snapshot)
