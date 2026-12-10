"""Shared fixtures for the Tydom tests."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_PASSWORD

from custom_components.tydom.const import CONF_MAC, CONF_METHOD, METHOD_LOCAL

MAC = "001A25000001"
HOST = "192.0.2.10"

ENTRY_DATA = {
    CONF_HOST: HOST,
    CONF_MAC: MAC,
    CONF_PASSWORD: "local-secret",
    CONF_METHOD: METHOD_LOCAL,
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components in every test."""
    return


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Patch TydomClient everywhere with a controllable fake."""
    client = MagicMock()
    client.mac = MAC
    client.host = HOST
    client.connected = True
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.get_info = AsyncMock()
    client.refresh_all = AsyncMock()
    client.get_devices_data = AsyncMock()
    client.put_devices_data = AsyncMock()

    async def _no_messages():
        # Keep the listen loop parked until the test ends.
        import asyncio

        await asyncio.Event().wait()
        yield  # pragma: no cover

    client.messages = MagicMock(side_effect=_no_messages)

    with (
        patch("custom_components.tydom.TydomClient", return_value=client),
        patch("custom_components.tydom.config_flow.TydomClient", return_value=client),
        patch("custom_components.tydom.create_ssl_context", return_value=None),
        patch(
            "custom_components.tydom.config_flow.create_ssl_context",
            return_value=None,
        ),
    ):
        yield client
