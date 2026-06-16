"""Config flow for the Delta Dore Tydom integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.helpers.aiohttp_client import async_get_clientsession

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from .const import (
    CONF_EMAIL,
    CONF_MAC,
    CONF_METHOD,
    DOMAIN,
    METHOD_CLOUD,
    METHOD_LOCAL,
)
from .tydom_client import (
    TydomAuthError,
    TydomClient,
    TydomConnectionError,
    async_get_gateway_password,
    create_ssl_context,
    normalize_mac,
)

_LOGGER = logging.getLogger(__name__)


class TydomConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the UI configuration of a Tydom gateway."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise discovery / reauth defaults."""
        self._discovered_host: str | None = None
        self._discovered_mac: str | None = None
        self._reauth_entry: ConfigEntry | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose how to provide the gateway password."""
        return self.async_show_menu(
            step_id="user",
            menu_options=[METHOD_CLOUD, METHOD_LOCAL],
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Prefill host and MAC from a DHCP discovery."""
        self._discovered_host = discovery_info.ip
        self._discovered_mac = normalize_mac(discovery_info.macaddress)
        await self.async_set_unique_id(self._discovered_mac)
        self._abort_if_unique_id_configured(updates={CONF_HOST: discovery_info.ip})
        self.context["title_placeholders"] = {"name": f"Tydom {self._discovered_mac}"}
        return await self.async_step_user()

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Retrieve the gateway password from the Delta Dore cloud."""
        errors: dict[str, str] = {}
        if user_input is not None:
            mac = normalize_mac(user_input[CONF_MAC])
            session = async_get_clientsession(self.hass)
            try:
                password = await async_get_gateway_password(
                    session, user_input[CONF_EMAIL], user_input[CONF_PASSWORD], mac
                )
                await self._async_validate(user_input[CONF_HOST], mac, password)
            except TydomAuthError:
                errors["base"] = "invalid_auth"
            except TydomConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during Tydom cloud setup")
                errors["base"] = "unknown"
            else:
                return await self._async_create(
                    mac,
                    {
                        CONF_HOST: user_input[CONF_HOST],
                        CONF_MAC: mac,
                        CONF_PASSWORD: password,
                        CONF_EMAIL: user_input[CONF_EMAIL],
                        CONF_METHOD: METHOD_CLOUD,
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=self._discovered_host or ""): str,
                vol.Required(CONF_MAC, default=self._discovered_mac or ""): str,
                vol.Required(CONF_EMAIL): str,
                vol.Required(CONF_PASSWORD): str,
            }
        )
        return self.async_show_form(
            step_id="cloud", data_schema=schema, errors=errors
        )

    async def async_step_local(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use a gateway password provided directly by the user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            mac = normalize_mac(user_input[CONF_MAC])
            try:
                await self._async_validate(
                    user_input[CONF_HOST], mac, user_input[CONF_PASSWORD]
                )
            except TydomAuthError:
                errors["base"] = "invalid_auth"
            except TydomConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during Tydom local setup")
                errors["base"] = "unknown"
            else:
                return await self._async_create(
                    mac,
                    {
                        CONF_HOST: user_input[CONF_HOST],
                        CONF_MAC: mac,
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_METHOD: METHOD_LOCAL,
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=self._discovered_host or ""): str,
                vol.Required(CONF_MAC, default=self._discovered_mac or ""): str,
                vol.Required(CONF_PASSWORD): str,
            }
        )
        return self.async_show_form(
            step_id="local", data_schema=schema, errors=errors
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle re-authentication when the gateway rejects the password."""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a fresh password and update the entry."""
        assert self._reauth_entry is not None
        entry = self._reauth_entry
        method = entry.data.get(CONF_METHOD, METHOD_LOCAL)
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                if method == METHOD_CLOUD:
                    session = async_get_clientsession(self.hass)
                    password = await async_get_gateway_password(
                        session,
                        entry.data[CONF_EMAIL],
                        user_input[CONF_PASSWORD],
                        entry.data[CONF_MAC],
                    )
                else:
                    password = user_input[CONF_PASSWORD]
                await self._async_validate(
                    entry.data[CONF_HOST], entry.data[CONF_MAC], password
                )
            except TydomAuthError:
                errors["base"] = "invalid_auth"
            except TydomConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during Tydom reauth")
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    entry, data={**entry.data, CONF_PASSWORD: password}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
            description_placeholders={"method": method},
        )

    async def _async_validate(self, host: str, mac: str, password: str) -> None:
        """Open a short-lived connection to validate host/MAC/password."""
        ssl_context = await self.hass.async_add_executor_job(create_ssl_context)
        client = TydomClient(host, mac, password, ssl_context=ssl_context)
        try:
            await client.connect()
            await client.get_info()
        finally:
            await client.disconnect()

    async def _async_create(
        self, mac: str, data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Create (or abort on duplicate) the config entry."""
        await self.async_set_unique_id(mac, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=f"Tydom {mac}", data=data)
