"""Cover platform for Delta Dore Tydom roller shutters."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    ATTR_TILT_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import COVER_DEVICE_CLASSES, COVER_USAGES, DOMAIN
from .coordinator import DeviceKey, TydomCoordinator

_LOGGER = logging.getLogger(__name__)

_DEVICE_CLASS_MAP = {
    "shutter": CoverDeviceClass.SHUTTER,
    "awning": CoverDeviceClass.AWNING,
    "garage": CoverDeviceClass.GARAGE,
    "gate": CoverDeviceClass.GATE,
}


def _to_int(value: Any) -> int | None:
    """Coerce a Tydom value to an int percentage, or ``None`` if unknown."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Tydom covers and keep watching for newly reported ones."""
    coordinator: TydomCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[DeviceKey] = set()

    @callback
    def _discover() -> None:
        new_entities: list[TydomCover] = []
        for key, device in coordinator.devices.items():
            if key in known or not _is_cover(device):
                continue
            known.add(key)
            new_entities.append(TydomCover(coordinator, key))
        if new_entities:
            async_add_entities(new_entities)

    _discover()
    entry.async_on_unload(coordinator.async_add_listener(_discover))


def _is_cover(device: dict[str, Any]) -> bool:
    """Return whether a device endpoint should be exposed as a cover."""
    usage = (device.get("usage") or "").lower()
    if usage in COVER_USAGES:
        return True
    # Fall back to a positionable device when the gateway did not report a
    # usage but the endpoint clearly behaves like a shutter.
    if not usage:
        data = device.get("data", {})
        return "position" in data or "positionCmd" in data
    return False


class TydomCover(CoordinatorEntity[TydomCoordinator], CoverEntity):
    """A Tydom shutter / awning exposed as a Home Assistant cover."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: TydomCoordinator, key: DeviceKey) -> None:
        """Initialise the cover entity for a (device, endpoint) pair."""
        super().__init__(coordinator)
        self._key = key
        self._device_id, self._endpoint_id = key
        mac = coordinator.client.mac
        self._attr_unique_id = f"{mac}_{self._device_id}_{self._endpoint_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=self._device.get("name") or f"Tydom {self._device_id}",
            manufacturer="Delta Dore",
            model="Tydom shutter",
            via_device=(DOMAIN, mac),
        )

    @property
    def _device(self) -> dict[str, Any]:
        return self.coordinator.devices.get(self._key, {})

    @property
    def _data(self) -> dict[str, Any]:
        return self._device.get("data", {})

    @property
    def available(self) -> bool:
        """Available while the websocket is up and the device is still known."""
        return self.coordinator.client.connected and self._key in self.coordinator.devices

    @property
    def device_class(self) -> CoverDeviceClass:
        usage = (self._device.get("usage") or "shutter").lower()
        return _DEVICE_CLASS_MAP.get(
            COVER_DEVICE_CLASSES.get(usage, "shutter"), CoverDeviceClass.SHUTTER
        )

    @property
    def supported_features(self) -> CoverEntityFeature:
        features = (
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
            | CoverEntityFeature.SET_POSITION
        )
        if "slope" in self._data:
            features |= (
                CoverEntityFeature.OPEN_TILT
                | CoverEntityFeature.CLOSE_TILT
                | CoverEntityFeature.STOP_TILT
                | CoverEntityFeature.SET_TILT_POSITION
            )
        return features

    @property
    def current_cover_position(self) -> int | None:
        """Return the position: 0 is closed, 100 is fully open (HA & Tydom agree)."""
        return _to_int(self._data.get("position"))

    @property
    def current_cover_tilt_position(self) -> int | None:
        return _to_int(self._data.get("slope"))

    @property
    def is_closed(self) -> bool | None:
        position = self.current_cover_position
        if position is None:
            return None
        return position == 0

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._command("positionCmd", "UP")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._command("positionCmd", "DOWN")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._command("positionCmd", "STOP")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self._command("position", int(kwargs[ATTR_POSITION]))

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        await self._command("slope", 100)

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        await self._command("slope", 0)

    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        await self._command("positionCmd", "STOP")

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        await self._command("slope", int(kwargs[ATTR_TILT_POSITION]))

    async def _command(self, name: str, value: Any) -> None:
        """Send a command and optimistically refresh shortly after."""
        await self.coordinator.client.put_devices_data(
            self._device_id, self._endpoint_id, name, value
        )
