"""Send camera images to a device while a doorbell preview is open."""

import asyncio

import voluptuous as vol
from homeassistant.components.camera import async_get_image
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .api import DashboardAssistantClient, DashboardAssistantError
from .const import DOMAIN, LOGGER


async def _preview(
    hass: HomeAssistant, client: DashboardAssistantClient, session: str, camera: str
) -> None:
    """One outstanding image at a time. The device owns the dismissal timer."""
    deadline = hass.loop.time() + 30
    while hass.loop.time() < deadline:
        try:
            image = await async_get_image(
                hass, camera, timeout=4, width=960, height=540
            )
        except (HomeAssistantError, TimeoutError):
            await asyncio.sleep(1)
            continue
        try:
            if not await client.async_camera_frame(session, image.content):
                return
        except DashboardAssistantError:
            LOGGER.debug("Doorbell preview interrupted", exc_info=True)
            return
        await asyncio.sleep(0.5)


@callback
def setup_doorbell(hass: HomeAssistant) -> None:
    """Restrict initiating a camera feed to admins and automations."""

    async def show(call: ServiceCall) -> None:
        entry = hass.config_entries.async_get_entry(call.data["config_entry_id"])
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
        ):
            raise ServiceValidationError(
                "Choose a connected Dashboard Assistant device"
            )
        camera = call.data["camera_entity_id"]
        if not camera.startswith("camera.") or hass.states.get(camera) is None:
            raise ServiceValidationError("Choose a camera entity")
        client = entry.runtime_data.client
        try:
            session = await client.async_ring()
        except DashboardAssistantError as err:
            raise HomeAssistantError("Could not start doorbell preview") from err
        if session:
            entry.async_create_background_task(
                hass,
                _preview(hass, client, session, camera),
                "dashboard_assistant_doorbell",
            )

    async_register_admin_service(
        hass,
        DOMAIN,
        "show_doorbell",
        show,
        vol.Schema(
            {
                vol.Required("config_entry_id"): cv.string,
                vol.Required("camera_entity_id"): cv.entity_id,
            }
        ),
    )
