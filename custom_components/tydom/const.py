"""Constants for the Delta Dore Tydom integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "tydom"

PLATFORMS: list[Platform] = [Platform.COVER]

# --- Configuration keys -----------------------------------------------------
CONF_MAC = "mac"
CONF_EMAIL = "email"
CONF_METHOD = "method"

METHOD_CLOUD = "cloud"
METHOD_LOCAL = "local"

# --- Delta Dore cloud (used only to retrieve the local gateway password) ----
# Azure AD B2C "Resource Owner Password Credentials" flow.
DELTADORE_AUTH_URL = (
    "https://deltadoreadb2ciot.b2clogin.com/deltadoreadb2ciot.onmicrosoft.com/"
    "v2.0/.well-known/openid-configuration?p=B2C_1_AccountProviderROPC_SignIn"
)
DELTADORE_AUTH_GRANT_TYPE = "password"
DELTADORE_AUTH_CLIENTID = "8782839f-3264-472a-ab87-4d4e23524da4"
DELTADORE_AUTH_SCOPE = (
    "openid profile offline_access "
    "https://deltadoreadb2ciot.onmicrosoft.com/iotapi/sites_management_allowed "
    "https://deltadoreadb2ciot.onmicrosoft.com/iotapi/"
    "sites_management_gateway_credentials "
    "https://deltadoreadb2ciot.onmicrosoft.com/iotapi/pilotage_allowed "
    "https://deltadoreadb2ciot.onmicrosoft.com/iotapi/tydom_backend_allowed "
    "https://deltadoreadb2ciot.onmicrosoft.com/iotapi/websocket_remote_access"
)
DELTADORE_API_SITES = (
    "https://prod.iotdeltadore.com/sitesmanagement/api/v1/sites?gateway_mac="
)

# Host to use for a remote (cloud-relayed) connection.
MEDIATION_URL = "mediation.tydom.com"

# --- Tydom device usages that map to a Home Assistant cover -----------------
# Values reported by the gateway in /configs/file (first_usage / last_usage).
COVER_USAGES: frozenset[str] = frozenset(
    {
        "shutter",
        "klineshutter",
        "awning",
        "window",
        "windowfrench",
        "windowsliding",
        "garage_door",
        "gate",
    }
)

# Usages that are covers but should be classified as something other than a
# plain roller shutter.
COVER_DEVICE_CLASSES: dict[str, str] = {
    "shutter": "shutter",
    "klineshutter": "shutter",
    "awning": "awning",
    "window": "shutter",
    "windowfrench": "shutter",
    "windowsliding": "shutter",
    "garage_door": "garage",
    "gate": "gate",
}

# How often (seconds) we proactively ask the gateway for a full refresh. This
# doubles as a keep-alive for the websocket connection.
KEEPALIVE_INTERVAL = 30
