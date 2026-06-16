"""Connection coordinator for the Delta Dore Tydom integration.

Tydom is push based: a single websocket stays open and the gateway pushes
device updates as they happen. This coordinator owns that connection, keeps an
in-memory view of every endpoint, and notifies entities through the standard
:class:`DataUpdateCoordinator` listener mechanism. It does not poll, but it
periodically re-requests data as a keep-alive and reconnects with backoff.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN, KEEPALIVE_INTERVAL
from .tydom_client import TydomClient

_LOGGER = logging.getLogger(__name__)

# device key -> {"name": str, "usage": str | None, "data": {name: value}}
DeviceKey = tuple[int, int]
DeviceMap = dict[DeviceKey, dict[str, Any]]


class TydomCoordinator(DataUpdateCoordinator[DeviceMap]):
    """Maintain the websocket connection and the device state map."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: TydomClient
    ) -> None:
        """Initialise the coordinator (no polling interval: push only)."""
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry)
        self.entry = entry
        self.client = client
        self.devices: DeviceMap = {}
        self._listen_task: asyncio.Task | None = None
        self._keepalive_task: asyncio.Task | None = None
        self._closing = False
        self._ready = asyncio.Event()
        self._got_config = False
        self._got_data = False

    async def async_start(self) -> None:
        """Open the connection once (validating auth) then listen in the back.

        Raises the client errors so config entry setup can map them to the
        proper Home Assistant outcome (auth failed / not ready).
        """
        await self.client.connect()
        self._listen_task = self.hass.async_create_background_task(
            self._listen_loop(), f"{DOMAIN}-listen"
        )

    async def async_wait_until_ready(self, timeout: float = 15.0) -> None:
        """Wait until initial configuration and data have been received."""
        try:
            await asyncio.wait_for(self._ready.wait(), timeout)
        except asyncio.TimeoutError:
            _LOGGER.warning(
                "Timed out waiting for the first Tydom data; "
                "entities may appear shortly"
            )

    async def async_stop(self) -> None:
        """Stop listening and close the connection."""
        self._closing = True
        self._stop_keepalive()
        if self._listen_task:
            self._listen_task.cancel()
            try:
                await self._listen_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._listen_task = None
        await self.client.disconnect()

    async def _listen_loop(self) -> None:
        """Consume pushed frames, reconnecting with backoff on failure."""
        backoff = 5
        while not self._closing:
            try:
                await self.client.refresh_all()
                self._start_keepalive()
                async for message in self.client.messages():
                    self._handle_message(message)
                # The async iterator returning means the socket closed.
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - log and reconnect
                _LOGGER.warning("Tydom connection lost: %s", err)
            finally:
                self._stop_keepalive()
                await self.client.disconnect()

            if self._closing:
                break

            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)
            try:
                await self.client.connect()
                backoff = 5
                _LOGGER.info("Reconnected to Tydom gateway")
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - retry on next iteration
                _LOGGER.warning("Tydom reconnection failed: %s", err)

    def _start_keepalive(self) -> None:
        if self._keepalive_task is None or self._keepalive_task.done():
            self._keepalive_task = self.hass.async_create_background_task(
                self._keepalive(), f"{DOMAIN}-keepalive"
            )

    def _stop_keepalive(self) -> None:
        if self._keepalive_task is not None:
            self._keepalive_task.cancel()
            self._keepalive_task = None

    async def _keepalive(self) -> None:
        try:
            while True:
                await asyncio.sleep(KEEPALIVE_INTERVAL)
                await self.client.get_devices_data()
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - surfaced by the listen loop
            _LOGGER.debug("Tydom keep-alive failed: %s", err)

    @callback
    def _handle_message(self, message: dict[str, Any]) -> None:
        """Apply a parsed frame to the device map and notify listeners."""
        uri = (message.get("uri") or "").lower()
        data = message.get("data")
        changed = False

        if "configs/file" in uri:
            changed = self._update_config(data)
        elif "devices/data" in uri or "devices/cdata" in uri:
            changed = self._update_devices_data(data)
        # Other URIs (/info, /groups, acknowledgements...) are ignored.

        if not changed:
            return

        if not self._ready.is_set() and self._got_config and self._got_data:
            self._ready.set()
        self.async_set_updated_data(self.devices)

    def _update_config(self, data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        endpoints = data.get("endpoints")
        if not isinstance(endpoints, list):
            return False
        changed = False
        for endpoint in endpoints:
            device_id = endpoint.get("id_device")
            endpoint_id = endpoint.get("id_endpoint")
            if device_id is None or endpoint_id is None:
                continue
            usage = endpoint.get("last_usage") or endpoint.get("first_usage")
            entry = self.devices.setdefault((device_id, endpoint_id), {"data": {}})
            entry["name"] = endpoint.get("name") or f"Tydom {device_id}"
            entry["usage"] = usage
            changed = True
        if changed:
            self._got_config = True
        return changed

    def _update_devices_data(self, data: Any) -> bool:
        if not isinstance(data, list):
            return False
        changed = False
        for device in data:
            device_id = device.get("id")
            if device_id is None:
                continue
            for endpoint in device.get("endpoints", []):
                endpoint_id = endpoint.get("id")
                if endpoint_id is None:
                    continue
                entry = self.devices.setdefault(
                    (device_id, endpoint_id),
                    {"data": {}, "name": f"Tydom {device_id}", "usage": None},
                )
                values = entry.setdefault("data", {})
                for item in endpoint.get("data", []):
                    name = item.get("name")
                    if name is not None:
                        values[name] = item.get("value")
                changed = True
        if changed:
            self._got_data = True
        return changed
