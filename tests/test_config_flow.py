"""Tests for the Tydom config flow."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tydom.const import (
    CONF_EMAIL,
    CONF_MAC,
    CONF_METHOD,
    DOMAIN,
    METHOD_CLOUD,
    METHOD_LOCAL,
)
from custom_components.tydom.tydom_client import (
    TydomAuthError,
    TydomConnectionError,
)

from .conftest import HOST, MAC


@pytest.fixture(autouse=True)
def no_setup():
    """Do not set the entry up after the flow creates it."""
    with patch("custom_components.tydom.async_setup_entry", return_value=True):
        yield


async def _start_local(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": METHOD_LOCAL}
    )


async def test_local_flow_creates_entry(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    result = await _start_local(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_HOST: HOST, CONF_MAC: "00:1a:25:00:00:01", CONF_PASSWORD: "pw"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"Tydom {MAC}"
    assert result["data"] == {
        CONF_HOST: HOST,
        CONF_MAC: MAC,
        CONF_PASSWORD: "pw",
        CONF_METHOD: METHOD_LOCAL,
    }
    assert result["result"].unique_id == MAC
    mock_client.connect.assert_awaited()
    mock_client.disconnect.assert_awaited()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TydomAuthError("bad"), "invalid_auth"),
        (TydomConnectionError("down"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_local_flow_errors(
    hass: HomeAssistant, mock_client: MagicMock, error: Exception, code: str
) -> None:
    mock_client.connect.side_effect = error
    result = await _start_local(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_MAC: MAC, CONF_PASSWORD: "pw"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": code}


async def test_cloud_flow_stores_resolved_password(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": METHOD_CLOUD}
    )
    with patch(
        "custom_components.tydom.config_flow.async_get_gateway_password",
        return_value="resolved",
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_HOST: HOST,
                CONF_MAC: MAC,
                CONF_EMAIL: "user@example.com",
                CONF_PASSWORD: "account-pw",
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PASSWORD] == "resolved"
    assert result["data"][CONF_METHOD] == METHOD_CLOUD
