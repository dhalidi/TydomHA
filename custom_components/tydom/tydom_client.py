"""Low-level asyncio client for Delta Dore Tydom / Tywell gateways.

The gateway speaks an HTTP-over-WebSocket dialect: requests and pushed updates
are framed as small HTTP/1.1 messages sent over a single TLS websocket. This
module implements just enough of it to drive roller shutters (covers):

* obtaining the local gateway password from the Delta Dore cloud (optional),
* the digest-authenticated websocket handshake,
* request framing (GET /configs/file, GET /devices/data, PUT .../data),
* parsing of (possibly chunked) response and push frames.

It has no Home Assistant dependency on purpose, so it can be reasoned about and
tested in isolation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import ssl
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

from .const import (
    DELTADORE_API_SITES,
    DELTADORE_AUTH_CLIENTID,
    DELTADORE_AUTH_GRANT_TYPE,
    DELTADORE_AUTH_SCOPE,
    DELTADORE_AUTH_URL,
    MEDIATION_URL,
)

_LOGGER = logging.getLogger(__name__)

_CLOUD_TIMEOUT = aiohttp.ClientTimeout(total=30)
_PROBE_TIMEOUT = aiohttp.ClientTimeout(total=15)


class TydomError(Exception):
    """Base class for Tydom client errors."""


class TydomAuthError(TydomError):
    """Authentication was rejected (bad account or gateway password)."""


class TydomConnectionError(TydomError):
    """The gateway or cloud could not be reached."""


def normalize_mac(mac: str) -> str:
    """Return the MAC address as uppercase hex without separators."""
    return re.sub(r"[^0-9A-Za-z]", "", mac or "").upper()


def _md5_hex(value: str) -> str:
    # MD5 is mandated by the gateway's HTTP digest scheme, not a security choice.
    return hashlib.md5(value.encode("utf-8")).hexdigest()  # noqa: S324


def create_ssl_context() -> ssl.SSLContext:
    """Build a permissive TLS context for the gateway's self-signed certificate.

    This performs blocking work (cipher/cert setup) and must be created in an
    executor when called from the Home Assistant event loop.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    # Older Tydom firmwares negotiate weak ciphers; lower the security level so
    # the handshake succeeds. Ignored on builds that don't support the syntax.
    for ciphers in ("DEFAULT@SECLEVEL=0", "DEFAULT@SECLEVEL=1"):
        try:
            context.set_ciphers(ciphers)
            break
        except ssl.SSLError:  # pragma: no cover - depends on OpenSSL build
            continue
    return context


async def async_get_gateway_password(
    session: aiohttp.ClientSession, email: str, password: str, mac: str
) -> str:
    """Retrieve the local gateway password from the Delta Dore cloud.

    Performs the Azure AD B2C ROPC flow with the user's Delta Dore account and
    then reads the gateway credentials for ``mac`` from the sites API.
    """
    mac = normalize_mac(mac)

    # 1. Discover the OAuth token endpoint.
    try:
        async with session.get(DELTADORE_AUTH_URL, timeout=_CLOUD_TIMEOUT) as resp:
            resp.raise_for_status()
            openid = await resp.json()
        token_endpoint = openid["token_endpoint"]
    except (aiohttp.ClientError, KeyError, asyncio.TimeoutError) as err:
        raise TydomConnectionError(
            f"Unable to reach the Delta Dore authentication service: {err}"
        ) from err

    # 2. Exchange the account credentials for an access token.
    payload = {
        "username": email,
        "password": password,
        "grant_type": DELTADORE_AUTH_GRANT_TYPE,
        "client_id": DELTADORE_AUTH_CLIENTID,
        "scope": DELTADORE_AUTH_SCOPE,
    }
    try:
        async with session.post(
            token_endpoint, data=payload, timeout=_CLOUD_TIMEOUT
        ) as resp:
            if resp.status in (400, 401):
                raise TydomAuthError("Invalid Delta Dore account credentials")
            resp.raise_for_status()
            token = await resp.json()
        access_token = token["access_token"]
    except TydomAuthError:
        raise
    except (aiohttp.ClientError, KeyError, asyncio.TimeoutError) as err:
        raise TydomConnectionError(
            f"Unable to obtain a Delta Dore access token: {err}"
        ) from err

    # 3. Read the gateway password for the requested MAC.
    headers = {"Authorization": f"Bearer {access_token}"}
    try:
        async with session.get(
            DELTADORE_API_SITES + mac, headers=headers, timeout=_CLOUD_TIMEOUT
        ) as resp:
            resp.raise_for_status()
            sites = await resp.json()
        return sites["sites"][0]["gateway"]["password"]
    except (aiohttp.ClientError, KeyError, IndexError, asyncio.TimeoutError) as err:
        raise TydomConnectionError(
            f"No gateway found for MAC {mac} on this Delta Dore account: {err}"
        ) from err


def _dechunk(body: str) -> str:
    """Decode an HTTP chunked transfer body into the raw payload."""
    parts: list[str] = []
    rest = body
    while rest:
        nl = rest.find("\r\n")
        step = 2
        if nl == -1:
            nl = rest.find("\n")
            step = 1
        if nl == -1:
            parts.append(rest)
            break
        token = rest[:nl].strip()
        if not token:
            rest = rest[nl + step :]
            continue
        try:
            size = int(token, 16)
        except ValueError:
            # Not a chunk header: treat the remainder as raw payload.
            parts.append(rest)
            break
        if size == 0:
            break
        start = nl + step
        parts.append(rest[start : start + size])
        rest = rest[start + size :]
        if rest.startswith("\r\n"):
            rest = rest[2:]
        elif rest.startswith("\n"):
            rest = rest[1:]
    return "".join(parts)


def _extract_json(text: str) -> Any | None:
    """Best-effort extraction of the JSON payload from a frame body."""
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("[", "]"), ("{", "}")):
        start = text.find(opener)
        end = text.rfind(closer)
        if 0 <= start < end:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                continue
    return None


def parse_frame(raw: bytes) -> dict[str, Any] | None:
    """Parse an HTTP-over-websocket frame into ``{"uri": str|None, "data": Any}``.

    Returns ``None`` for frames without a usable JSON payload (acks, pings...).
    """
    text = raw.decode("utf-8", errors="ignore")
    if text and text[0] == "\x02":
        text = text[1:]

    separator = "\r\n\r\n"
    idx = text.find(separator)
    if idx == -1:
        separator = "\n\n"
        idx = text.find(separator)
    if idx == -1:
        head, body = text, ""
    else:
        head, body = text[:idx], text[idx + len(separator) :]

    uri: str | None = None
    chunked = False
    lines = head.split("\n")
    for line in lines:
        low = line.lower()
        if low.startswith("uri-origin"):
            uri = line.split(":", 1)[1].strip()
        elif low.startswith("transfer-encoding") and "chunked" in low:
            chunked = True

    if uri is None and lines:
        # Pushed updates carry the path on the request line, e.g.
        # "PUT /devices/data HTTP/1.1".
        match = re.match(r"[A-Z]+\s+(\S+)\s+HTTP", lines[0].strip())
        if match:
            uri = match.group(1)

    if chunked:
        body = _dechunk(body)

    data = _extract_json(body)
    if data is None:
        return None
    return {"uri": uri, "data": data}


class TydomClient:
    """Manage a single websocket connection to a Tydom gateway."""

    def __init__(
        self,
        host: str,
        mac: str,
        password: str,
        *,
        remote: bool = False,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        """Initialise the client.

        ``remote`` selects the cloud-relayed dialect (used when ``host`` is the
        Delta Dore mediation server rather than a LAN address).
        """
        self.host = host
        self.mac = normalize_mac(mac)
        self.password = password
        self.remote = remote or host == MEDIATION_URL
        self._cmd_prefix = "\x02" if self.remote else ""
        self._ssl_context = ssl_context
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._transac_id = 0

    @property
    def connected(self) -> bool:
        """Return whether the websocket is currently open."""
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> None:
        """Open (and authenticate) the websocket connection.

        Raises :class:`TydomAuthError` if the gateway rejects the credentials
        and :class:`TydomConnectionError` for any other connection failure.
        """
        if self._ssl_context is None:
            loop = asyncio.get_running_loop()
            self._ssl_context = await loop.run_in_executor(None, create_ssl_context)
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()

        ws_path = f"/mediation/client?mac={self.mac}&appli=1"
        probe_url = f"https://{self.host}:443{ws_path}"

        # 1. Probe the endpoint to obtain the digest challenge (if required).
        try:
            async with self._session.get(
                probe_url,
                ssl=self._ssl_context,
                allow_redirects=False,
                timeout=_PROBE_TIMEOUT,
            ) as resp:
                challenge = resp.headers.get("WWW-Authenticate")
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise TydomConnectionError(
                f"Cannot reach the Tydom gateway at {self.host}: {err}"
            ) from err

        headers: dict[str, str] = {}
        if challenge:
            headers["Authorization"] = self._build_digest_header(challenge, ws_path)

        # 2. Upgrade to the websocket.
        try:
            self._ws = await self._session.ws_connect(
                f"wss://{self.host}:443{ws_path}",
                headers=headers,
                ssl=self._ssl_context,
                heartbeat=None,
                autoclose=False,
                max_msg_size=0,
            )
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                raise TydomAuthError(
                    "The Tydom gateway rejected the password"
                ) from err
            raise TydomConnectionError(
                f"Websocket handshake failed ({err.status}): {err.message}"
            ) from err
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise TydomConnectionError(f"Cannot open the websocket: {err}") from err

        _LOGGER.debug("Connected to Tydom gateway %s", self.host)

    def _build_digest_header(
        self, challenge: str, uri: str, method: str = "GET"
    ) -> str:
        """Build an HTTP Digest ``Authorization`` header from the challenge.

        The output format mirrors ``requests``' ``HTTPDigestAuth`` (the proven
        client for Tydom gateways): the ``opaque`` value is echoed back, ``qop``
        is quoted, and ``algorithm`` is only sent if the server advertised it.
        Real gateways send ``realm="Protected Area"`` locally and require these
        details to validate the response.
        """
        params = dict(re.findall(r'(\w+)\s*=\s*"?([^",]+)"?', challenge))
        realm = params.get("realm") or (
            "ServiceMedia" if self.remote else "Protected Area"
        )
        nonce = params.get("nonce", "")
        qop = params.get("qop", "auth")
        opaque = params.get("opaque")
        algorithm = params.get("algorithm")
        ha1 = _md5_hex(f"{self.mac}:{realm}:{self.password}")
        ha2 = _md5_hex(f"{method}:{uri}")
        cnonce = os.urandom(8).hex()
        nc = "00000001"
        if qop:
            response = _md5_hex(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
        else:
            response = _md5_hex(f"{ha1}:{nonce}:{ha2}")
        header = (
            f'Digest username="{self.mac}", realm="{realm}", nonce="{nonce}", '
            f'uri="{uri}", response="{response}"'
        )
        if opaque:
            header += f', opaque="{opaque}"'
        if algorithm:
            header += f', algorithm="{algorithm}"'
        if qop:
            header += f', qop="{qop}", nc={nc}, cnonce="{cnonce}"'
        return header

    def _next_transac_id(self) -> int:
        self._transac_id += 1
        return self._transac_id

    async def _send(self, method: str, uri: str, body: str = "") -> None:
        if self._ws is None or self._ws.closed:
            raise TydomConnectionError("Not connected")
        request = (
            f"{self._cmd_prefix}{method} {uri} HTTP/1.1\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n"
            f"Transac-Id: {self._next_transac_id()}\r\n"
            f"\r\n{body}"
        )
        try:
            await self._ws.send_bytes(request.encode("utf-8"))
        except (aiohttp.ClientError, ConnectionError) as err:
            raise TydomConnectionError(f"Failed to send command: {err}") from err

    async def get_info(self) -> None:
        """Ask the gateway for its identity (used to validate a connection)."""
        await self._send("GET", "/info")

    async def refresh_all(self) -> None:
        """Request the device configuration and the current device data."""
        await self._send("GET", "/configs/file")
        await self._send("GET", "/devices/data")

    async def get_devices_data(self) -> None:
        """Request the current data for all devices."""
        await self._send("GET", "/devices/data")

    async def put_devices_data(
        self, device_id: int, endpoint_id: int, name: str, value: Any
    ) -> None:
        """Send a command to a device endpoint (e.g. position / positionCmd)."""
        body = json.dumps([{"name": name, "value": value}])
        await self._send(
            "PUT", f"/devices/{device_id}/endpoints/{endpoint_id}/data", body
        )

    async def messages(self) -> AsyncIterator[dict[str, Any]]:
        """Yield parsed frames until the connection closes."""
        if self._ws is None:
            raise TydomConnectionError("Not connected")
        async for msg in self._ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                raw = msg.data
            elif msg.type == aiohttp.WSMsgType.TEXT:
                raw = msg.data.encode("utf-8")
            elif msg.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
                aiohttp.WSMsgType.CLOSED,
            ):
                break
            elif msg.type == aiohttp.WSMsgType.ERROR:
                raise TydomConnectionError(
                    f"Websocket error: {self._ws.exception()}"
                )
            else:
                continue
            parsed = parse_frame(raw)
            if parsed is not None:
                yield parsed

    async def disconnect(self) -> None:
        """Close the websocket and the underlying session."""
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.close()
            except (aiohttp.ClientError, ConnectionError):  # pragma: no cover
                pass
        self._ws = None
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
