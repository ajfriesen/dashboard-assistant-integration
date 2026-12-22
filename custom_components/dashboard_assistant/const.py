"""Constants for the Dashboard Assistant integration."""

from __future__ import annotations

import logging
from datetime import timedelta

DOMAIN = "dashboard_assistant"
LOGGER = logging.getLogger(__package__)

DEFAULT_PORT = 8081

# Options flow fields.
CONF_TIMEZONE = "timezone"
CONF_LOCALE = "locale"

# mDNS service the device advertises (see modules/core/ha-api.nix).
ZEROCONF_TYPE = "_dashboard-assistant._tcp.local."

MANUFACTURER = "Dashboard Assistant"

# Auto-provisioned kiosk login. The integration creates a dedicated Home Assistant
# user and a long-lived token, then hands it to the device so its browser signs in
# without anyone typing credentials on the kiosk. These keys record what was
# created, in the config entry data, so provisioning is idempotent across restarts
# and the user can be cleaned up when the integration is removed.
#
# Base display name for the per-tablet kiosk user. provision.py names each user
# after the device itself ("Dashboard Assistant (45299a)", matching the HA device
# card) so displays are distinguishable in HA's user list, using this as the
# fallback base when the device reports no name; the token carries the same label.
KIOSK_USER_NAME = "Dashboard Assistant"
CONF_KIOSK_USER_ID = "kiosk_user_id"
CONF_KIOSK_REFRESH_TOKEN_ID = "kiosk_refresh_token_id"
# Set once the login has actually been pushed to the device. Distinct from
# CONF_KIOSK_USER_ID (recorded as soon as the HA user is created, before the
# push) so the self-healing retry knows whether the device itself is signed in,
# not just whether the HA-side user exists.
CONF_KIOSK_PROVISIONED = "kiosk_provisioned"
# The URL that login carried: Home Assistant's own URL, the only origin the
# device signs in on (or, for a device older than home_is_first_page, its first
# page; see wanted_kiosk_url). It can change with Home Assistant's network
# settings, and when the URL Home Assistant would send now differs from this
# one, the login is pushed again.
CONF_KIOSK_URL = "kiosk_url"
# Entry data: the home an entry made before 1.3 kept as an option, waiting to
# be put first in the device's page list (see async_apply_legacy_home).
CONF_LEGACY_HOME = "legacy_home"

# SHA-256 of the device's TLS certificate, pinned when the device pairs; every
# authenticated call is made over TLS against it (see pin_for in api.py). Not a
# secret: it is a hash of a certificate the device shows to anyone who connects,
# so it stays visible in diagnostics, where it is the first thing worth seeing
# when a device stops connecting after a reset.
CONF_CERT_FINGERPRINT = "cert_fingerprint"

# Poll fallback interval. The primary update path is the SSE push stream; this
# is a safety net in case the stream drops without the socket erroring.
POLL_INTERVAL = timedelta(seconds=60)

# A page's Home Assistant page: Home Assistant's default dashboard, i.e. its
# bare URL. Any other value is a path on Home Assistant: a dashboard's url_path,
# or "<url_path>/<view>" for one of its tabs. Not "": the frontend's select can
# read an empty value as nothing chosen. No dashboard can be called "default":
# Home Assistant requires a hyphen in the url_path of a dashboard a user
# creates, and its built-in ones are named for what they show (lovelace, map,
# energy, ...).
HA_DEFAULT_PAGE = "default"

# The pages field of the options form: a list of {"name", "ha_page" or "url"},
# the first of which is the device's home. Never stored
# in the entry; the device owns its page list (see DashboardAssistantOptionsFlow).
CONF_PAGES = "pages"

# The license form (options flow): the key to send, and removing the one set.
CONF_LICENSE_KEY = "license_key"
CONF_REMOVE_LICENSE = "remove_license"
# Configure → Immich: the Immich server, its API key, the album (empty: the
# whole library), the checkbox that removes them from the device, and the
# one on the album list that goes to the server and key.
CONF_IMMICH_URL = "url"
CONF_IMMICH_API_KEY = "api_key"
CONF_IMMICH_ALBUM = "album"
CONF_REMOVE_IMMICH = "remove_immich"
CONF_CHANGE_IMMICH = "change_immich"

# The intercom's form (Configure → Intercom): the SIP account the device
# registers with, and the door code it sends to open the door.
CONF_INTERCOM_REGISTRAR = "registrar"
CONF_INTERCOM_USERNAME = "username"
CONF_INTERCOM_PASSWORD = "password"
CONF_INTERCOM_DOOR_CODE = "door_code"
CONF_INTERCOM_DOOR_STATION = "door_station"
CONF_INTERCOM_QUICK_DIAL = "quick_dial"
CONF_REMOVE_DOOR_CODE = "remove_door_code"

# What the intercom's status can be (the OS repo's docs/adr/0023): off,
# unlicensed and unconfigured from the daemon, the rest the agent's live state.
INTERCOM_STATES = [
    "off",
    "unlicensed",
    "unconfigured",
    "unregistered",
    "idle",
    "ringing",
    "in_call",
    "error",
]
