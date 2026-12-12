"""What the intercom's commands share: the device's refusals, in words.

The device answers a command it cannot act on now (nothing rings, or the door
is opened outside a call) with 409, one without a license with 403, and one
while its SIP client is down with 503 (the OS repo's daemon/intercom.go).
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .api import DashboardAssistantError
from .const import DOMAIN


async def intercom_command(command: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    """Run an intercom command; answers with the device's snapshot."""
    try:
        return await command
    except DashboardAssistantError as err:
        if err.status == 409:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="intercom_not_now",
                translation_placeholders={"reason": err.reason or ""},
            ) from err
        if err.status == 403:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="intercom_needs_license"
            ) from err
        raise HomeAssistantError(str(err)) from err
