"""The Delta Dore Tydom integration (roller shutters)."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .const import CONF_MAC, DOMAIN, PLATFORMS
from .coordinator import TydomCoordinator
from .tydom_client import (
    TydomAuthError,
    TydomClient,
    TydomConnectionError,
    create_ssl_context,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Tydom from a config entry."""
    ssl_context = await hass.async_add_executor_job(create_ssl_context)
    client = TydomClient(
        entry.data[CONF_HOST],
        entry.data[CONF_MAC],
        entry.data[CONF_PASSWORD],
        ssl_context=ssl_context,
    )
    coordinator = TydomCoordinator(hass, entry, client)

    try:
        await coordinator.async_start()
    except TydomAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except TydomConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err

    # Register the gateway itself so shutters can attach to it.
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, client.mac)},
        manufacturer="Delta Dore",
        name=f"Tydom {client.mac}",
        model="Tydom / Tywell gateway",
    )

    await coordinator.async_wait_until_ready()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator: TydomCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_stop()
        if not hass.data[DOMAIN]:
            hass.data.pop(DOMAIN)
    return unload_ok
