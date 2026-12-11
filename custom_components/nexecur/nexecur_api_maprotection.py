"""Client for the "Ma Protection" (Crédit Agricole / Nexecur) cloud backend.

Reverse-engineered from the iOS app (bundle id ``fr.nexecur.maprotection``):

* Authentication is OpenID Connect against Keycloak, realm ``nx-realm``,
  confidential client ``nx-api`` (grant ``password``, then ``refresh_token``).
  The client requires a fixed ``client_secret`` shipped inside the app; without
  it Keycloak answers ``unauthorized_client``. Both the iOS and Android builds
  send the same secret, so it is baked in here as ``CLIENT_SECRET``.
* The REST API lives at ``https://web.maprotectionmaison.fr`` (the host the
  mobile apps use for sites, devices and device-authorization; ``front.`` only
  serves ``/version/compatibility``). Every call carries ``Authorization:
  Bearer <token>``, a ``branding`` header and a ``telId`` header, both equal to
  this install's ``phoneId``.

A site exposes three arming states, encoded as strings:

* ``ACTIV``   -> full arming  (armed away)
* ``NIGHT``   -> night arming (armed night)
* ``INACTIV`` -> disarmed

The JSON shapes come from the app's own bundled response fixtures (``Mocks/``),
so the parsing here matches what the real backend returns.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from aiohttp import ClientError, ClientSession

try:  # package import in Home Assistant
    from .nexecur_api import (
        NexecurAuthError,
        NexecurConnectionError,
        NexecurError,
        NexecurState,
        NexecurUnavailableError,
    )
except ImportError:  # flat import in the test suite
    from nexecur_api import (
        NexecurAuthError,
        NexecurConnectionError,
        NexecurError,
        NexecurState,
        NexecurUnavailableError,
    )

_LOGGER = logging.getLogger(__name__)

TOKEN_URL = "https://sso.xiotnxc.com/auth/realms/nx-realm/protocol/openid-connect/token"
API_BASE_URL = "https://web.maprotectionmaison.fr"
CLIENT_ID = "nx-api"
# Fixed secret of the confidential "nx-api" client, shipped in the iOS and
# Android apps. Required: Keycloak rejects the token request without it.
CLIENT_SECRET = "e614f1e4-959d-4d64-859b-5d420b579850"
OAUTH_SCOPE = "offline_access"
# White-label brand sent on every API call (the apps are Crédit Agricole /
# "productionCa" builds). The backend rejects calls without it.
BRANDING = "CA"

REQUEST_TIMEOUT = 30
# Refresh the access token this many seconds before it actually expires.
TOKEN_EXPIRY_MARGIN = 30

# Site arming states, as sent and received on /sites/{id}/state.
SITE_STATE_TOTAL = "ACTIV"
SITE_STATE_NIGHT = "NIGHT"
SITE_STATE_OFF = "INACTIV"

# Map an arm mode (as used by the alarm panel entity) to the API state.
ARM_MODE_TO_STATE = {
    "away": SITE_STATE_TOTAL,
    "night": SITE_STATE_NIGHT,
    "home": SITE_STATE_NIGHT,  # no distinct "home" mode: fall back to night
    "off": SITE_STATE_OFF,
}

# Map the API state to the integer status the alarm mapping understands.
STATE_TO_STATUS = {
    SITE_STATE_OFF: 0,
    SITE_STATE_TOTAL: 1,
    SITE_STATE_NIGHT: 3,
}

# Peripheral subtypes that carry a live video stream.
CAMERA_SUBTYPES = {"cameraHd", "cameraSd"}
# Resolution values requested from the camera endpoint (wire values inferred
# from the app's CameraResolution enum).
RESOLUTION_HD = "highDefinition"
RESOLUTION_SD = "standardDefinition"

# Device-authorization ("whitelist") endpoint. A new phoneId must be authorized
# before the account can be used: the backend answers 200 (New: an SMS is sent),
# 201 (Pending: still waiting) or 204 (Authorized). Approval happens out of band
# (the user follows the SMS), there is no code to submit back. Request body is
# {phoneId, modele, phoneName}; the 200/201 body carries {numTel}.
PHONE_AUTH_PATH = "/phone-authorization/ask-authorization"


class NexecurDeviceNotAuthorizedError(NexecurError):
    """This phoneId is not authorized yet; the user must approve it by SMS."""

    def __init__(self, num_tel: str = "", pending: bool = False) -> None:
        self.num_tel = num_tel
        self.pending = pending
        super().__init__(
            "Device not authorized"
            + (" (pending)" if pending else "")
            + (f"; SMS sent to {num_tel}" if num_tel else "")
        )


class NexecurEmptySiteListError(NexecurConnectionError):
    """The backend returned an empty site list.

    This is a transient outage, not a deleted site: the list is filtered by
    phoneId, so it also comes back empty when the device lost its
    authorization server-side. Callers must not conclude from it that the
    configured site no longer exists.
    """


class NexecurMaProtectionClient:
    """Minimal async client: authenticate, read site state, change it."""

    def __init__(
        self,
        username: str,
        password: str,
        phone_id: str,
        site_id: str = "",
        client_secret: str = "",
        device_name: str = "Home Assistant",
        session: Optional[ClientSession] = None,
        refresh_token: str = "",
    ) -> None:
        self._username = username
        self._password = password
        self._phone_id = phone_id
        self._site_id = site_id
        # An empty secret means "use the app's built-in one"; a config override
        # still wins.
        self._client_secret = client_secret or CLIENT_SECRET
        self._device_name = device_name
        self._session = session
        # A session passed in belongs to Home Assistant: never close it.
        self._owns_session = session is None
        self._refresh_token = refresh_token
        self._access_token = ""
        self._access_expiry = 0.0
        # One arming order at a time, like the other clients.
        self._command_lock = asyncio.Lock()

    # --- public properties persisted across restarts ---
    @property
    def site_id(self) -> str:
        return self._site_id

    @property
    def refresh_token(self) -> str:
        return self._refresh_token

    @property
    def token(self) -> str:
        return self._access_token

    async def _session_ensure(self) -> ClientSession:
        if self._session is None or self._session.closed:
            from aiohttp import ClientSession as _CS

            self._session = _CS()
        return self._session

    async def async_close(self) -> None:
        if self._owns_session and self._session and not self._session.closed:
            await self._session.close()

    # --- authentication ---------------------------------------------------
    async def async_login(self) -> None:
        """Obtain a fresh session, reusing the refresh token when possible."""
        if self._refresh_token:
            try:
                await self._refresh_access_token()
                return
            except NexecurAuthError:
                # The stored refresh token is stale; fall back to a password login.
                _LOGGER.debug("Ma Protection refresh token rejected; full login")
        await self._password_login()

    async def _password_login(self) -> None:
        data = {
            "grant_type": "password",
            "client_id": CLIENT_ID,
            "username": self._username,
            "password": self._password,
            "scope": OAUTH_SCOPE,
        }
        await self._token_request(data)

    async def async_force_password_login(self) -> None:
        """Drop the stored session and open a brand-new one with the password.

        A refresh keeps the same server session alive; when the site list
        stays empty that session is the suspect, so a full re-login is the
        only way to reset it.
        """
        self._refresh_token = ""
        self._access_token = ""
        self._access_expiry = 0.0
        await self._password_login()

    async def _refresh_access_token(self) -> None:
        data = {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": self._refresh_token,
        }
        await self._token_request(data)

    async def _token_request(self, data: Dict[str, str]) -> None:
        if self._client_secret:
            data["client_secret"] = self._client_secret
        session = await self._session_ensure()
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.post(
                    TOKEN_URL,
                    data=data,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                ) as resp:
                    if resp.status in (400, 401, 403):
                        # Credentials, client or refresh token rejected. Read
                        # only Keycloak's error fields (never the whole body,
                        # which could echo the form): "unauthorized_client" means
                        # a wrong client/secret, "invalid_grant" wrong password.
                        detail = ""
                        try:
                            err_body = await resp.json(content_type=None)
                            detail = (
                                err_body.get("error_description")
                                or err_body.get("error")
                                or ""
                            )
                        except (ValueError, AttributeError):
                            detail = ""
                        _LOGGER.debug(
                            "Ma Protection auth rejected: HTTP %s %s",
                            resp.status,
                            detail,
                        )
                        raise NexecurAuthError(
                            f"Authentication rejected (HTTP {resp.status})"
                            + (f": {detail}" if detail else "")
                        )
                    if resp.status < 200 or resp.status >= 300:
                        resp.release()
                        raise NexecurConnectionError(
                            f"Token endpoint returned HTTP {resp.status}"
                        )
                    payload = await resp.json(content_type=None)
        except TimeoutError as err:
            raise NexecurConnectionError("Timeout while authenticating") from err
        except ClientError as err:
            raise NexecurConnectionError("Connection failed while authenticating") from err
        except ValueError as err:
            raise NexecurConnectionError("Invalid token response") from err

        token = payload.get("access_token")
        if not token:
            raise NexecurAuthError("No access token returned")
        self._access_token = token
        self._access_expiry = time.monotonic() + float(payload.get("expires_in", 300))
        if payload.get("refresh_token"):
            self._refresh_token = payload["refresh_token"]

    async def _ensure_token(self) -> None:
        if self._access_token and time.monotonic() < self._access_expiry - TOKEN_EXPIRY_MARGIN:
            return
        await self.async_login()

    # --- REST helpers -----------------------------------------------------
    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "branding": BRANDING,
            # The apps identify the device with telId (= phoneId) on every call.
            "telId": self._phone_id,
            "phoneId": self._phone_id,
            "platform": "CLIENT_IOS",
            "device_model": self._device_name,
            "appVersion": "18.1.0",
            "os_version": "HomeAssistant",
            "Accept-Language": "fr",
        }

    async def _request(
        self,
        method: str,
        path: str,
        json: Optional[Any] = None,
        params: Optional[Dict[str, str]] = None,
    ) -> Any:
        await self._ensure_token()
        session = await self._session_ensure()
        url = API_BASE_URL + path
        headers = self._headers()
        if json is not None:
            headers["Content-Type"] = "application/json"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.request(
                    method, url, json=json, params=params, headers=headers
                ) as resp:
                    if resp.status in (401, 403):
                        # Either the token went stale (re-auth next call) or the
                        # phone is not yet authorized for this account. Log the
                        # short error body so the device-authorization gate, if
                        # any, is visible in the logs.
                        body = (await resp.text())[:300]
                        self._access_token = ""
                        _LOGGER.debug(
                            "Ma Protection %s rejected (HTTP %s): %s",
                            path,
                            resp.status,
                            body,
                        )
                        raise NexecurAuthError(f"{path} rejected the session")
                    if resp.status < 200 or resp.status >= 300:
                        body = (await resp.text())[:300]
                        _LOGGER.debug(
                            "Ma Protection %s failed (HTTP %s): %s",
                            path,
                            resp.status,
                            body,
                        )
                        raise NexecurConnectionError(f"HTTP {resp.status} from {path}")
                    return await resp.json(content_type=None)
        except TimeoutError as err:
            raise NexecurConnectionError(f"Timeout while calling {path}") from err
        except ClientError as err:
            raise NexecurConnectionError(f"Connection failed while calling {path}") from err
        except ValueError as err:
            raise NexecurConnectionError(f"Invalid response from {path}") from err

    async def async_get_sites(self) -> List[Dict[str, Any]]:
        """Return the sites the account can access."""
        # The app passes phoneId as a query param here (not just the header);
        # the backend filters the site list by it.
        data = await self._request(
            "GET", "/sites", params={"phoneId": self._phone_id}
        )
        return data if isinstance(data, list) else []

    def _site_from_list(self, sites: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not sites:
            # An empty list is a transient outage (or a lost device
            # authorization), not a deleted site: report it as a connection
            # error so the caller keeps retrying instead of concluding the
            # site is gone.
            _LOGGER.debug("Ma Protection site list returned empty")
            raise NexecurEmptySiteListError(
                "Site list returned empty; the service may be temporarily "
                "unavailable"
            )
        for site in sites:
            if site.get("siteId") == self._site_id:
                return site
        raise NexecurUnavailableError(
            f"Site {self._site_id} is no longer listed on the account"
        )

    async def async_get_status(self) -> NexecurState:
        """Read the current arming state of the configured site."""
        site = self._site_from_list(await self.async_get_sites())
        state = site.get("status")
        status = STATE_TO_STATUS.get(state)
        if status is None:
            # Unknown site state: never claim "disarmed". -1 maps to no HA state.
            _LOGGER.debug("Ma Protection unknown site state: %s", state)
            status = -1
        return NexecurState(
            status=status,
            # One partial mode only (night); expose it, not a "home" mode.
            panel_sp1_available=False,
            panel_sp2_available=True,
            raw=site,
        )

    async def async_set_site_state(self, state: str) -> None:
        """Send one arming order: ACTIV, NIGHT or INACTIV."""
        if state not in STATE_TO_STATUS:
            raise ValueError(f"Unsupported site state: {state}")
        async with self._command_lock:
            await self._request(
                "PUT", f"/sites/{self._site_id}/state", json={"position": state}
            )

    async def async_set_armed(self, armed: bool) -> None:
        """Disarm, or arm the whole site (used for away/disarm)."""
        await self.async_set_site_state(SITE_STATE_TOTAL if armed else SITE_STATE_OFF)

    async def async_get_all_devices(self) -> List[Dict[str, Any]]:
        """Return every device the site reports (peripherals and cameras)."""
        data = await self._request("GET", f"/sites/{self._site_id}/devices")
        return data if isinstance(data, list) else []

    async def async_get_devices(self) -> List[Dict[str, Any]]:
        """Return the site's radio peripherals (detectors, sirens, readers).

        The backend also lists integrated parts (gateway, speaker, network
        cards...); those report ``isConnected: false`` and carry no telemetry,
        so only the paired radio devices are kept.
        """
        return [d for d in await self.async_get_all_devices() if d.get("isConnected")]

    @staticmethod
    def filter_cameras(devices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Keep the devices that expose a video stream."""
        return [d for d in devices if d.get("subType") in CAMERA_SUBTYPES]

    async def async_get_camera_stream(
        self, device_id: str, hd: bool = True
    ) -> Dict[str, Any]:
        """Request the live stream of a camera.

        Returns the device dict, whose ``url`` is the stream (as played by the
        app) and ``preview`` a still image. The path and resolution query are
        inferred from the app and not verified against the live backend.
        """
        resolution = RESOLUTION_HD if hd else RESOLUTION_SD
        data = await self._request(
            "GET", f"/devices/{device_id}?resolution={resolution}"
        )
        return data if isinstance(data, dict) else {}

    async def async_fetch_bytes(self, url: str) -> Optional[bytes]:
        """Fetch a still-image URL with the authenticated headers."""
        await self._ensure_token()
        session = await self._session_ensure()
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.get(url, headers=self._headers()) as resp:
                    if resp.status < 200 or resp.status >= 300:
                        resp.release()
                        return None
                    return await resp.read()
        except (TimeoutError, ClientError):
            return None

    async def async_get_temperature(self) -> Optional[float]:
        """Return the site temperature in °C, or None when unavailable."""
        try:
            data = await self._request(
                "GET", f"/sites/{self._site_id}/temperature"
            )
        except NexecurError as err:
            _LOGGER.debug("Ma Protection temperature unavailable: %s", err)
            return None
        try:
            return float(data.get("temperature"))
        except (AttributeError, TypeError, ValueError):
            return None

    async def async_request_device_authorization(self) -> None:
        """Make sure this phoneId is authorized for the account.

        Returns normally when the device is authorized (HTTP 204). Otherwise
        raises NexecurDeviceNotAuthorizedError: the backend has sent (New, 200)
        or is still waiting on (Pending, 201) an out-of-band SMS approval.
        """
        await self._ensure_token()
        session = await self._session_ensure()
        url = API_BASE_URL + PHONE_AUTH_PATH
        body = {
            "phoneId": self._phone_id,
            "modele": self._device_name,
            "phoneName": self._device_name,
        }
        headers = self._headers()
        headers["Content-Type"] = "application/json"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.post(url, json=body, headers=headers) as resp:
                    if resp.status == 204:
                        return
                    if resp.status in (200, 201):
                        num_tel = ""
                        try:
                            data = await resp.json(content_type=None)
                            num_tel = (data or {}).get("numTel", "") or ""
                        except (ValueError, AttributeError):
                            num_tel = ""
                        raise NexecurDeviceNotAuthorizedError(
                            num_tel, pending=resp.status == 201
                        )
                    if resp.status in (401, 403):
                        resp.release()
                        self._access_token = ""
                        raise NexecurAuthError("Device authorization rejected the session")
                    resp.release()
                    raise NexecurConnectionError(
                        f"HTTP {resp.status} from {PHONE_AUTH_PATH}"
                    )
        except TimeoutError as err:
            raise NexecurConnectionError("Timeout while authorizing device") from err
        except ClientError as err:
            raise NexecurConnectionError(
                "Connection failed while authorizing device"
            ) from err


__all__ = [
    "NexecurMaProtectionClient",
    "NexecurError",
    "NexecurDeviceNotAuthorizedError",
    "NexecurEmptySiteListError",
    "CLIENT_SECRET",
    "BRANDING",
    "PHONE_AUTH_PATH",
    "ARM_MODE_TO_STATE",
    "STATE_TO_STATUS",
    "SITE_STATE_TOTAL",
    "SITE_STATE_NIGHT",
    "SITE_STATE_OFF",
]
