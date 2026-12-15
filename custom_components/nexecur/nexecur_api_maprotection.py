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
import os
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession

try:  # package import in Home Assistant
    from .nexecur_api import (
        NexecurAuthError,
        NexecurConnectionError,
        NexecurError,
        NexecurSessionError,
        NexecurState,
        NexecurUnavailableError,
    )
except ImportError:  # flat import in the test suite
    from nexecur_api import (
        NexecurAuthError,
        NexecurConnectionError,
        NexecurError,
        NexecurSessionError,
        NexecurState,
        NexecurUnavailableError,
    )

_LOGGER = logging.getLogger(__name__)

TOKEN_URL = "https://sso.xiotnxc.com/auth/realms/nx-realm/protocol/openid-connect/token"
API_BASE_URL = "https://web.maprotectionmaison.fr"
# The version-compatibility check lives on a different host and carries no bearer.
FRONT_BASE_URL = "https://front.maprotectionmaison.fr"
VERSION_COMPAT_PATH = "/version/compatibility"
FRONT_TYPE = "CLIENT_ANDROID"
CLIENT_ID = "nx-api"
# Fixed secret of the confidential "nx-api" client, shipped in the iOS and
# Android apps. Required: Keycloak rejects the token request without it.
CLIENT_SECRET = "e614f1e4-959d-4d64-859b-5d420b579850"
OAUTH_SCOPE = "offline_access"
# Keycloak error codes that mean the password, the refresh token or the client
# secret was refused. Any other named error is not about the credentials.
CREDENTIAL_ERRORS = {"invalid_grant", "invalid_client", "unauthorized_client"}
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

# Device identity = a native-Android FCM token. Every real Android install sends
# the SAME token as the telId header, as ?phoneId= and as /firebase/config
# firebaseId; the backend prunes, in a nightly ~04:00 cleanup, any device whose
# record is not a coherent Android one (a web token or a mismatched id is dropped,
# which is what made the integration go unavailable around 04:00). So this client
# mints a native token (async_mint_fcm_token) and uses it everywhere. Minting
# needs no extra dependency: an Android GCM check-in (the lone protobuf step,
# encoded by hand), a Firebase installation, then register3, all plain HTTP.
# Values below are the Android "ma-protection" app (18.1.0 build), read from the
# APK; the API key and signing-cert SHA-1 are public client identifiers.
FIREBASE_CONFIG_PATH = "/firebase/config"
FCM_OS = "android"
FCM_PROJECT_ID = "ma-protection"
FCM_APP_ID = "1:288653207464:android:a010fce46b22a4d1"
FCM_API_KEY = "AIzaSyBugfSebboPpB0BGo6UlSc4QlZWBE9AvTs"
FCM_SENDER = "288653207464"
FCM_PACKAGE = "fr.creditagricole.cats.maprotection.ca"
FCM_CERT_SHA1 = "57335D6294732337E114D8BD8475BC9D747C3FF0"
FCM_FIS_SDK_VERSION = "a:19.1.0"
FCM_CLIV = "fcm-25.0.2"
FCM_APP_VER = "18100000"
FCM_APP_VER_NAME = "18.1.0"
FCM_TARGET_SDK = "36"
# Plausible Play Services build and Android version; Google does not enforce them.
FCM_GMSV = "244738035"
FCM_OSV = "34"
GCM_CHECKIN_URL = "https://android.clients.google.com/checkin"
GCM_REGISTER_URL = "https://android.clients.google.com/c2dm/register3"
FCM_INSTALL_URL = (
    "https://firebaseinstallations.googleapis.com/v1/projects/"
    + FCM_PROJECT_ID
    + "/installations"
)
GCM_USER_AGENT = "Android-GCM/1.5"
# User-Agent the Android app (okhttp) sends on every backend call.
HTTP_USER_AGENT = "okhttp/4.12.0"
# Device model reported to the backend (ask-authorization "modele").
DEVICE_MODELE = "Pixel 8"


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


def _pb_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _pb_len(field: int, data: bytes) -> bytes:
    """Encode a length-delimited protobuf field (wire type 2)."""
    return _pb_varint((field << 3) | 2) + _pb_varint(len(data)) + data


def _pb_int(field: int, value: int) -> bytes:
    """Encode a varint protobuf field (wire type 0)."""
    return _pb_varint((field << 3) | 0) + _pb_varint(value)


def _gcm_checkin_request() -> bytes:
    """Build an Android-device GCM check-in request as raw protobuf bytes.

    AndroidCheckinRequest{ id(2)=0, digest(3), checkin(4)=AndroidCheckinProto{
    build(1)=AndroidBuildProto{...}, lastCheckinMsec(2)=0, userNumber(9)=0 },
    locale(6), loggingId(7), timeZone(12), securityToken(13)=0, version(14)=3,
    fragment(20)=0 }. A Chrome-browser check-in makes register3 answer
    PHONE_REGISTRATION_ERROR for an Android app, so this poses as a real device.
    Hand-encoded to avoid pulling in the protobuf dependency for one message.
    """
    import struct
    import time

    build = (
        _pb_len(1, b"google/shiba/shiba:14/UQ1A.240205.004/11269751:user/release-keys")
        + _pb_len(2, b"shiba")
        + _pb_len(3, b"google")
        + _pb_len(6, b"android-google")
        + _pb_int(7, int(time.time()) - 86400 * 200)
        + _pb_len(9, b"shiba")
        + _pb_int(10, int(FCM_OSV))
        + _pb_len(11, b"Pixel 8")
        + _pb_len(12, b"Google")
        + _pb_len(13, b"shiba")
    )
    return (
        _pb_int(2, 0)
        + _pb_len(3, b"1-929a0dca0eee55513280171a8585da7dcd3700f8")
        + _pb_len(4, _pb_len(1, build) + _pb_int(2, 0) + _pb_int(9, 0))
        + _pb_len(6, b"fr_FR")
        + _pb_int(7, int.from_bytes(os.urandom(7), "big"))
        + _pb_len(12, b"Europe/Paris")
        + _pb_varint((13 << 3) | 1)
        + struct.pack("<Q", 0)
        + _pb_int(14, 3)
        + _pb_int(20, 0)
    )


def _parse_checkin_response(data: bytes):
    """Return (android_id, security_token) from a check-in response.

    Walks the top-level fields, reading the two fixed64 values (7 and 8) and
    skipping everything else. Returns (None, None) if absent.
    """
    index = 0
    size = len(data)
    android_id = None
    security_token = None
    while index < size:
        key = 0
        shift = 0
        while True:
            byte = data[index]
            index += 1
            key |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        field = key >> 3
        wire = key & 7
        if wire == 0:  # varint
            while data[index] & 0x80:
                index += 1
            index += 1
        elif wire == 1:  # fixed64
            value = int.from_bytes(data[index : index + 8], "little")
            index += 8
            if field == 7:
                android_id = value
            elif field == 8:
                security_token = value
        elif wire == 2:  # length-delimited
            length = 0
            shift = 0
            while True:
                byte = data[index]
                index += 1
                length |= (byte & 0x7F) << shift
                if not byte & 0x80:
                    break
                shift += 7
            index += length
        elif wire == 5:  # fixed32
            index += 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
    return android_id, security_token


async def async_mint_fcm_token(session: ClientSession) -> Optional[Dict[str, Any]]:
    """Mint a native-Android FCM token. Talks to Google only, never the backend.

    Returns ``{"token", "fid", "android_id", "security_token"}`` or None on
    failure. ``token`` is ``<fid>:APA91b...`` and becomes this install's identity
    (phoneId / telId / firebaseId). The register3 call is the same bundle the
    Firebase SDK hands to Play Services, so Google issues a real device token
    rather than a web one. Needs no extra dependency: aiohttp plus stdlib.
    """
    import hashlib
    from base64 import urlsafe_b64encode

    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            # 1. Android check-in -> android_id / security_token.
            async with session.post(
                GCM_CHECKIN_URL,
                data=_gcm_checkin_request(),
                headers={
                    "Content-Type": "application/x-protobuf",
                    "User-Agent": GCM_USER_AGENT,
                },
            ) as resp:
                if resp.status != 200:
                    _LOGGER.debug("Ma Protection FCM check-in HTTP %s", resp.status)
                    return None
                android_id, security_token = _parse_checkin_response(
                    await resp.read()
                )
            if not android_id or not security_token:
                _LOGGER.debug("Ma Protection FCM check-in returned no id")
                return None
            # 2. Firebase installation (Android) -> FID + short-lived auth token.
            raw = bytearray(os.urandom(17))
            raw[0] = 0x70 | (raw[0] & 0x0F)  # FID header nibble 0b0111
            fid = urlsafe_b64encode(bytes(raw)).decode("ascii")[:22]
            async with session.post(
                FCM_INSTALL_URL,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-Android-Package": FCM_PACKAGE,
                    "X-Android-Cert": FCM_CERT_SHA1,
                    "x-goog-api-key": FCM_API_KEY,
                },
                json={
                    "fid": fid,
                    "appId": FCM_APP_ID,
                    "authVersion": "FIS_v2",
                    "sdkVersion": FCM_FIS_SDK_VERSION,
                },
            ) as resp:
                if resp.status != 200:
                    _LOGGER.debug("Ma Protection FCM install HTTP %s", resp.status)
                    return None
                install = await resp.json(content_type=None)
            inst = install or {}
            fid = inst.get("fid") or fid
            fis_auth = ((inst.get("authToken")) or {}).get("token")
            if not fis_auth:
                _LOGGER.debug("Ma Protection FCM install returned no auth token")
                return None
            # 3. register3 the Android-SDK way -> native <fid>:APA91b... token.
            name_hash = (
                urlsafe_b64encode(hashlib.sha1(b"[DEFAULT]").digest())
                .decode("ascii")
                .rstrip("=")
            )
            form = {
                "X-subtype": FCM_SENDER,
                "sender": FCM_SENDER,
                "X-scope": "*",
                "X-gmp_app_id": FCM_APP_ID,
                "X-gmsv": FCM_GMSV,
                "X-osv": FCM_OSV,
                "X-app_ver": FCM_APP_VER,
                "X-app_ver_name": FCM_APP_VER_NAME,
                "X-firebase-app-name-hash": name_hash,
                "X-Goog-Firebase-Installations-Auth": fis_auth,
                "X-appid": fid,
                "X-cliv": FCM_CLIV,
                "app": FCM_PACKAGE,
                "cert": FCM_CERT_SHA1.lower(),
                "device": str(android_id),
                "app_ver": FCM_APP_VER,
                "gcm_ver": FCM_GMSV,
                "target_ver": FCM_TARGET_SDK,
            }
            async with session.post(
                GCM_REGISTER_URL,
                headers={
                    "Authorization": f"AidLogin {android_id}:{security_token}",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": GCM_USER_AGENT,
                },
                data=form,
            ) as resp:
                text = (await resp.text()).strip()
            if not text.startswith("token="):
                _LOGGER.debug("Ma Protection GCM register failed: %s", text[:100])
                return None
            token = text.split("=", 1)[1]
    except (
        TimeoutError,
        ClientError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as err:
        _LOGGER.debug("Ma Protection FCM mint failed: %s", err)
        return None
    _LOGGER.debug("Ma Protection native FCM token obtained")
    return {
        "token": token,
        "fid": fid,
        "android_id": str(android_id),
        "security_token": str(security_token),
    }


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
        fcm_credentials: Optional[Dict[str, Any]] = None,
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
        self._fcm_credentials = fcm_credentials or None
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
    def fcm_credentials(self) -> Optional[Dict[str, Any]]:
        return self._fcm_credentials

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
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "User-Agent": HTTP_USER_AGENT,
                    },
                ) as resp:
                    if resp.status in (400, 401, 403):
                        # Credentials, client or refresh token rejected. Read
                        # only Keycloak's error fields (never the whole body,
                        # which could echo the form): "unauthorized_client" means
                        # a wrong client/secret, "invalid_grant" wrong password.
                        detail = ""
                        error = ""
                        try:
                            err_body = await resp.json(content_type=None)
                            error = err_body.get("error") or ""
                            detail = err_body.get("error_description") or error
                        except (ValueError, AttributeError):
                            detail = ""
                        _LOGGER.debug(
                            "Ma Protection auth rejected: HTTP %s %s",
                            resp.status,
                            detail,
                        )
                        if error not in CREDENTIAL_ERRORS and (
                            error or resp.status != 401
                        ):
                            # Keycloak names another cause, or the answer is
                            # not Keycloak's at all (proxy page, empty 400 or
                            # 403): not a verdict on the password, so never
                            # ask the user for a new one. A bare 401 still is.
                            raise NexecurConnectionError(
                                f"Token endpoint refused the request "
                                f"(HTTP {resp.status})"
                                + (f": {error}" if error else "")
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
            # A success without a token is a malformed answer, not a rejection.
            raise NexecurConnectionError("No access token returned")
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
        # The Android app's interceptor (C5/g.java) adds only these three headers;
        # anything else marks the record as a non-native client. telId is the
        # device identity (= phoneId = the native FCM token). okhttp's own
        # User-Agent and gzip-only Accept-Encoding complete the match.
        return {
            "Authorization": f"Bearer {self._access_token}",
            "branding": BRANDING,
            "telId": self._phone_id,
            "User-Agent": HTTP_USER_AGENT,
            "Accept-Encoding": "gzip",
        }

    async def _request(
        self,
        method: str,
        path: str,
        json: Optional[Any] = None,
        params: Optional[Dict[str, str]] = None,
        query: Optional[str] = None,
    ) -> Any:
        await self._ensure_token()
        session = await self._session_ensure()
        if query is not None:
            # Pre-encoded query (the app sends ":" in phoneId as %3A, which yarl
            # would otherwise leave literal); encoded=True keeps it byte-for-byte.
            from yarl import URL

            url = URL(API_BASE_URL + path + "?" + query, encoded=True)
        else:
            url = API_BASE_URL + path
        headers = self._headers()
        if json is not None:
            headers["Content-Type"] = "application/json; charset=UTF-8"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.request(
                    method,
                    url,
                    json=json,
                    params=params,
                    headers=headers,
                    # okhttp sends no Accept header; drop aiohttp's default "*/*".
                    skip_auto_headers=["Accept"],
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
                        # Not a verdict on the password: the next call logs
                        # in again, and only a rejected login is one.
                        raise NexecurSessionError(f"{path} rejected the session")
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
        # the backend filters the site list by it. The native token contains ":",
        # which the app percent-encodes, so send it pre-encoded (%3A) to match.
        from urllib.parse import quote

        data = await self._request(
            "GET", "/sites", query="phoneId=" + quote(self._phone_id, safe="")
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
        """Fetch a still-image URL, authenticated only on the API's own host.

        The URL comes from an API response: anywhere else (another host, or
        plain http) the access token and device identity must not be sent.
        """
        try:
            target = urlsplit(url)
            trusted = (
                target.scheme == "https"
                and target.hostname == urlsplit(API_BASE_URL).hostname
            )
        except ValueError:
            return None
        headers: Dict[str, str] = {}
        if trusted:
            await self._ensure_token()
            headers = self._headers()
        session = await self._session_ensure()
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.get(url, headers=headers) as resp:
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
            # The app sends a device model here, not the user-facing name.
            "modele": DEVICE_MODELE,
            "phoneName": self._device_name,
        }
        headers = self._headers()
        headers["Content-Type"] = "application/json; charset=UTF-8"
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.post(
                    url, json=body, headers=headers, skip_auto_headers=["Accept"]
                ) as resp:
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
                        raise NexecurSessionError("Device authorization rejected the session")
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

    async def async_register_push(self) -> None:
        """Register this device's push token the way the Android app does.

        The identity already IS the native FCM token (phoneId == telId ==
        firebaseId), so this just confirms it on ``/firebase/config``, matching
        the call the app makes after login.
        """
        await self._request(
            "POST",
            FIREBASE_CONFIG_PATH,
            json={"firebaseId": self._phone_id, "os": FCM_OS},
        )
        _LOGGER.debug("Ma Protection push token registered")

    async def async_check_version(self) -> None:
        """Run the app's version-compatibility check (front host, no bearer).

        Best effort and purely for request parity with the app: a failure is
        logged and ignored. Carries branding + telId but no Authorization.
        """
        session = await self._session_ensure()
        headers = {
            "branding": BRANDING,
            "telId": self._phone_id,
            "User-Agent": HTTP_USER_AGENT,
            "Accept-Encoding": "gzip",
            "Content-Type": "application/json; charset=UTF-8",
        }
        body = {"frontVersion": FCM_APP_VER_NAME, "frontType": FRONT_TYPE}
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with session.post(
                    FRONT_BASE_URL + VERSION_COMPAT_PATH,
                    json=body,
                    headers=headers,
                    skip_auto_headers=["Accept"],
                ) as resp:
                    resp.release()
        except (TimeoutError, ClientError) as err:
            _LOGGER.debug("Ma Protection version check failed: %s", err)


__all__ = [
    "NexecurMaProtectionClient",
    "async_mint_fcm_token",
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
