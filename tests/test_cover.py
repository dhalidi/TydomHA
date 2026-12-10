"""Tests for the Tydom cover platform."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_CURRENT_TILT_POSITION,
    ATTR_POSITION,
    SERVICE_CLOSE_COVER,
    SERVICE_OPEN_COVER,
    SERVICE_SET_COVER_POSITION,
    SERVICE_STOP_COVER,
    CoverState,
)
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tydom.const import DOMAIN

from .conftest import ENTRY_DATA, MAC


@pytest.fixture(autouse=True)
def no_initial_wait():
    """Skip the 15 s wait for the first frames: tests push them by hand."""
    with patch(
        "custom_components.tydom.TydomCoordinator.async_wait_until_ready",
        AsyncMock(),
    ):
        yield


CONFIG = {
    "uri": "/configs/file",
    "data": {
        "endpoints": [
            {
                "id_device": 10,
                "id_endpoint": 10,
                "name": "Salon",
                "last_usage": "shutter",
            },
            {
                "id_device": 11,
                "id_endpoint": 11,
                "name": "BSO",
                "last_usage": "klineshutter",
            },
            {
                "id_device": 12,
                "id_endpoint": 12,
                "name": "Alarme",
                "last_usage": "alarm",
            },
        ]
    },
}


def _data(device_id: int, **values) -> dict:
    return {
        "uri": "/devices/data",
        "data": [
            {
                "id": device_id,
                "endpoints": [
                    {
                        "id": device_id,
                        "data": [{"name": k, "value": v} for k, v in values.items()],
                    }
                ],
            }
        ],
    }


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id=MAC)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _push(hass: HomeAssistant, entry: MockConfigEntry, message: dict) -> None:
    hass.data[DOMAIN][entry.entry_id]._handle_message(message)


async def test_covers_created_and_updated(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    entry = await _setup(hass)
    _push(hass, entry, CONFIG)
    _push(hass, entry, _data(10, position=40))
    _push(hass, entry, _data(11, position=0, slope=30))
    await hass.async_block_till_done()

    salon = hass.states.get("cover.salon")
    assert salon is not None
    assert salon.state == CoverState.OPEN
    assert salon.attributes[ATTR_CURRENT_POSITION] == 40
    assert ATTR_CURRENT_TILT_POSITION not in salon.attributes

    bso = hass.states.get("cover.bso")
    assert bso.state == CoverState.CLOSED
    assert bso.attributes[ATTR_CURRENT_TILT_POSITION] == 30

    # Non cover usages are not exposed.
    assert hass.states.get("cover.alarme") is None

    # Pushed updates are applied.
    _push(hass, entry, _data(10, position=0))
    await hass.async_block_till_done()
    assert hass.states.get("cover.salon").state == CoverState.CLOSED


async def test_cover_commands(hass: HomeAssistant, mock_client: MagicMock) -> None:
    entry = await _setup(hass)
    _push(hass, entry, CONFIG)
    _push(hass, entry, _data(10, position=40))
    await hass.async_block_till_done()

    target = {ATTR_ENTITY_ID: "cover.salon"}
    for service, expected in (
        (SERVICE_OPEN_COVER, ("positionCmd", "UP")),
        (SERVICE_CLOSE_COVER, ("positionCmd", "DOWN")),
        (SERVICE_STOP_COVER, ("positionCmd", "STOP")),
    ):
        await hass.services.async_call(COVER_DOMAIN, service, target, blocking=True)
        mock_client.put_devices_data.assert_awaited_with(10, 10, *expected)

    await hass.services.async_call(
        COVER_DOMAIN,
        SERVICE_SET_COVER_POSITION,
        {**target, ATTR_POSITION: 75},
        blocking=True,
    )
    mock_client.put_devices_data.assert_awaited_with(10, 10, "position", 75)


async def test_unload(hass: HomeAssistant, mock_client: MagicMock) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    mock_client.disconnect.assert_awaited()
