"""Tests for the Ma Protection client and its state mapping."""

import os
import sys
import time

import pytest

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "custom_components", "nexecur")
)

from alarm_mapping import maprotection_panel_state  # noqa: E402
from nexecur_api_maprotection import (  # noqa: E402
    ARM_MODE_TO_STATE,
    BRANDING,
    CLIENT_SECRET,
    NexecurEmptySiteListError,
    NexecurMaProtectionClient,
    SITE_STATE_NIGHT,
    SITE_STATE_OFF,
    SITE_STATE_TOTAL,
)
from nexecur_api import (  # noqa: E402
    NexecurAuthError,
    NexecurConnectionError,
    NexecurUnavailableError,
)


SITES_RESPONSE = [
    {"siteId": "SITE_A", "name": "Maison", "status": "ACTIV"},
    {"siteId": "SITE_B", "name": "Bureau", "status": "NIGHT"},
]


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._payload

    async def text(self):
        return ""

    def release(self):
        pass


class _FakeSession:
    """Records requests and replays canned responses."""

    def __init__(self, request_payload=None, request_status=200, token_payload=None):
        self.closed = False
        self.calls = []
        self._request_payload = request_payload
        self._request_status = request_status
        self._token_payload = token_payload or {
            "access_token": "AT",
            "expires_in": 300,
            "refresh_token": "RT2",
        }

    def request(
        self, method, url, json=None, params=None, headers=None, skip_auto_headers=None
    ):
        self.calls.append((method, url, json, headers, params))
        return _FakeResponse(self._request_status, self._request_payload)

    def post(self, url, data=None, headers=None):
        self.calls.append(("POST", url, data, headers))
        return _FakeResponse(200, self._token_payload)


def _client(session, **kw):
    return NexecurMaProtectionClient(
        username="u@example.com",
        password="secret",
        phone_id="phone123",
        session=session,
        **kw,
    )


def test_state_mapping():
    assert maprotection_panel_state(0) == "disarmed"
    assert maprotection_panel_state(1) == "armed_away"
    assert maprotection_panel_state(3) == "armed_night"
    # Unknown status never becomes "disarmed".
    assert maprotection_panel_state(-1) is None
    assert maprotection_panel_state(99) is None


def test_arm_mode_to_state():
    assert ARM_MODE_TO_STATE["away"] == SITE_STATE_TOTAL
    assert ARM_MODE_TO_STATE["night"] == SITE_STATE_NIGHT
    # No distinct "home" mode: it falls back to night, not to disarmed.
    assert ARM_MODE_TO_STATE["home"] == SITE_STATE_NIGHT


async def test_login_sends_builtin_client_secret():
    session = _FakeSession()
    client = _client(session, site_id="SITE_A")
    await client.async_login()
    assert client.token == "AT"
    assert client.refresh_token == "RT2"
    # Confidential client: the built-in secret is sent when none is configured.
    body = session.calls[-1][2]
    assert body["grant_type"] == "password"
    assert body["client_id"] == "nx-api"
    assert body["client_secret"] == CLIENT_SECRET


async def test_force_password_login_ignores_refresh_token():
    # Even with a stored refresh token, a forced re-login must start a brand-new
    # session with the password grant (not resurrect the old one via refresh).
    session = _FakeSession()
    client = _client(session, site_id="SITE_A", refresh_token="OLDREFRESH")
    client._access_token = "STALE"
    await client.async_force_password_login()
    body = session.calls[-1][2]
    assert body["grant_type"] == "password"
    assert "refresh_token" not in body
    assert client.token == "AT"


async def test_login_includes_client_secret_when_set():
    session = _FakeSession()
    client = _client(session, site_id="SITE_A", client_secret="shh")
    await client.async_login()
    assert session.calls[-1][2]["client_secret"] == "shh"


async def test_get_status_reads_configured_site():
    session = _FakeSession(request_payload=SITES_RESPONSE)
    client = _client(session, site_id="SITE_B")
    # Pre-authenticate so no token call is needed.
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000

    state = await client.async_get_status()
    assert state.status == 3  # NIGHT
    assert state.panel_sp2_available is True
    method, url, _, headers, params = session.calls[-1]
    url = str(url)
    assert method == "GET"
    # API host the apps actually use (not front.maprotectionmaison.fr).
    assert url.startswith("https://web.maprotectionmaison.fr/sites?")
    assert headers["Authorization"] == "Bearer AT"
    # White-label brand header the backend requires.
    assert headers["branding"] == BRANDING
    # Device id header the apps send on every call.
    assert headers["telId"] == "phone123"
    # The Android app sends only Authorization/branding/telId (+ okhttp UA);
    # a phoneId or platform header would mark the record as a non-native client.
    assert "phoneId" not in headers
    assert "platform" not in headers
    assert headers["User-Agent"] == "okhttp/4.12.0"
    # The app sends phoneId as a pre-encoded query, not an aiohttp param.
    assert "phoneId=phone123" in url
    assert params is None


async def test_get_sites_percent_encodes_token_colon():
    # A native token contains ":"; the app sends it as %3A, so match byte-for-byte.
    session = _FakeSession(request_payload=SITES_RESPONSE)
    client = NexecurMaProtectionClient(
        username="u@example.com",
        password="secret",
        phone_id="feZ9:APA91bXYZ",
        site_id="SITE_B",
        session=session,
    )
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    await client.async_get_sites()
    url = str(session.calls[-1][1])
    assert "phoneId=feZ9%3AAPA91bXYZ" in url
    assert ":APA91bXYZ" not in url


async def test_get_status_missing_site_raises():
    session = _FakeSession(request_payload=SITES_RESPONSE)
    client = _client(session, site_id="GONE")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    with pytest.raises(NexecurUnavailableError):
        await client.async_get_status()


async def test_get_status_empty_site_list_is_transient():
    session = _FakeSession(request_payload=[])
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    # An empty list is a transient outage (or a lost device authorization),
    # not a deleted site: it must surface as a connection error, so the
    # coordinator keeps retrying instead of concluding the site is gone.
    with pytest.raises(NexecurEmptySiteListError) as excinfo:
        await client.async_get_status()
    assert isinstance(excinfo.value, NexecurConnectionError)


async def test_set_site_state_puts_expected_body():
    session = _FakeSession(request_payload="OK")
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000

    await client.async_set_site_state(SITE_STATE_NIGHT)
    method, url, body, _, _ = session.calls[-1]
    assert method == "PUT"
    assert url.endswith("/sites/SITE_A/state")
    assert body == {"position": "NIGHT"}

    await client.async_set_armed(False)
    assert session.calls[-1][2] == {"position": SITE_STATE_OFF}


async def test_set_site_state_rejects_unknown_value():
    client = _client(_FakeSession(), site_id="SITE_A")
    with pytest.raises(ValueError):
        await client.async_set_site_state("BOGUS")


async def test_bad_credentials_raise_auth_error():
    session = _FakeSession()
    session._token_payload = {}  # no access_token

    class _AuthFail(_FakeSession):
        def post(self, url, data=None, headers=None):
            self.calls.append(("POST", url, data, headers))
            return _FakeResponse(401, {})

    client = _client(_AuthFail(), site_id="SITE_A")
    with pytest.raises(NexecurAuthError):
        await client.async_login()


# --- device listing / temperature / peripheral helpers --------------------
from maprotection_devices import (  # noqa: E402
    peripheral_device_info,
    peripheral_label,
    peripheral_name,
)

DEVICES_RESPONSE = [
    {"deviceId": "GW", "subType": "gateway", "isConnected": False},
    {
        "deviceId": "D1",
        "subType": "magnetShockDetector",
        "isConnected": True,
        "levelBatteryIsHigh": True,
        "isInhibited": False,
        "signalStrength": 5,
        "location": "cuisine",
    },
    {
        "deviceId": "D2",
        "subType": "smokeDetector",
        "isConnected": True,
        "levelBatteryIsHigh": False,
        "isInhibited": None,
        "signalStrength": 3,
        "location": "escalier",
    },
]


async def test_get_devices_keeps_only_connected_peripherals():
    session = _FakeSession(request_payload=DEVICES_RESPONSE)
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    devices = await client.async_get_devices()
    ids = [d["deviceId"] for d in devices]
    assert ids == ["D1", "D2"]  # gateway (isConnected False) dropped
    assert session.calls[-1][1].endswith("/sites/SITE_A/devices")


async def test_get_temperature_parses_and_tolerates_bad():
    client = _client(_FakeSession(request_payload={"temperature": "21.0"}), site_id="A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    assert await client.async_get_temperature() == 21.0

    client2 = _client(_FakeSession(request_payload={"temperature": None}), site_id="A")
    client2._access_token = "AT"
    client2._access_expiry = time.monotonic() + 1000
    assert await client2.async_get_temperature() is None


def test_peripheral_label_and_name():
    assert peripheral_label({"subType": "smokeDetector"}) == "Détecteur de fumée"
    assert peripheral_label({"subType": "weird"}) == "weird"
    assert peripheral_name(DEVICES_RESPONSE[1]) == "Détecteur d'ouverture cuisine"


def test_peripheral_device_info_links_to_hub():
    info = peripheral_device_info("nexecur", "SITE_A", DEVICES_RESPONSE[1])
    assert info["identifiers"] == {("nexecur", "maprotection_SITE_A_D1")}
    assert info["via_device"] == ("nexecur", "maprotection_SITE_A")


# --- camera flow ----------------------------------------------------------
from nexecur_api_maprotection import RESOLUTION_HD  # noqa: E402

CAMERAS_DEVICES = [
    {"deviceId": "GW", "subType": "gateway", "isConnected": False},
    {"deviceId": "CAM1", "subType": "cameraHd", "isConnected": False},
    {"deviceId": "CAM2", "subType": "cameraSd", "isConnected": False},
    {"deviceId": "D1", "subType": "pircam", "isConnected": True, "signalStrength": 2},
]


class _CamSession(_FakeSession):
    def __init__(self, request_payload=None, image=b"JPEGBYTES"):
        super().__init__(request_payload=request_payload)
        self._image = image

    def get(self, url, headers=None):
        self.calls.append(("GET", url, None, headers))
        resp = _FakeResponse(200, None)
        resp.read = lambda: _coro(self._image)
        return resp


async def _coro(v):
    return v


def test_filter_cameras_picks_video_devices():
    cams = NexecurMaProtectionClient.filter_cameras(CAMERAS_DEVICES)
    assert [c["deviceId"] for c in cams] == ["CAM1", "CAM2"]


async def test_camera_stream_uses_hd_resolution():
    session = _FakeSession(request_payload={"url": "rtsp://x", "preview": "http://p"})
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    data = await client.async_get_camera_stream("CAM1")
    assert data["url"] == "rtsp://x"
    assert session.calls[-1][1].endswith(f"/devices/CAM1?resolution={RESOLUTION_HD}")


async def test_fetch_bytes_returns_image():
    session = _CamSession()
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    out = await client.async_fetch_bytes("http://preview")
    assert out == b"JPEGBYTES"


# --- device authorization (2FA) -------------------------------------------
from nexecur_api_maprotection import NexecurDeviceNotAuthorizedError  # noqa: E402


class _PhoneAuthSession(_FakeSession):
    def __init__(self, status, payload=None):
        super().__init__()
        self._auth_status = status
        self._auth_payload = payload or {}

    def post(self, url, json=None, data=None, headers=None, skip_auto_headers=None):
        self.calls.append(("POST", url, json, headers))
        return _FakeResponse(self._auth_status, self._auth_payload)


def _authed_client(session):
    client = _client(session, site_id="SITE_A")
    client._access_token = "AT"
    client._access_expiry = time.monotonic() + 1000
    return client


async def test_device_authorization_ok_on_204():
    session = _PhoneAuthSession(204)
    client = _authed_client(session)
    await client.async_request_device_authorization()  # authorized: no raise
    method, url, body, _ = session.calls[-1]
    assert method == "POST" and url.endswith("/phone-authorization/ask-authorization")
    assert set(body) == {"phoneId", "modele", "phoneName"}


async def test_device_authorization_new_on_200():
    client = _authed_client(_PhoneAuthSession(200, {"numTel": "06****89"}))
    with pytest.raises(NexecurDeviceNotAuthorizedError) as exc:
        await client.async_request_device_authorization()
    assert exc.value.num_tel == "06****89"
    assert exc.value.pending is False


async def test_device_authorization_pending_on_201():
    client = _authed_client(_PhoneAuthSession(201, {"numTel": "06****89"}))
    with pytest.raises(NexecurDeviceNotAuthorizedError) as exc:
        await client.async_request_device_authorization()
    assert exc.value.pending is True


from nexecur_api_maprotection import (  # noqa: E402
    FCM_OS,
    FIREBASE_CONFIG_PATH,
    _gcm_checkin_request,
    _parse_checkin_response,
    async_mint_fcm_token,
)


async def test_register_push_posts_phone_id_as_firebase_id():
    # The identity is the native token (= phoneId), so /firebase/config confirms
    # exactly that id, not a separately stored one.
    session = _FakeSession(request_payload=None)
    client = _authed_client(session)
    await client.async_register_push()
    method, url, body, headers, _ = session.calls[-1]
    assert method == "POST"
    assert url.endswith(FIREBASE_CONFIG_PATH)
    assert body == {"firebaseId": "phone123", "os": FCM_OS}
    assert headers["telId"] == "phone123"


async def test_mint_fcm_token_returns_none_on_google_error():
    class _GoogleDown:
        closed = False

        def post(self, url, data=None, json=None, headers=None):
            return _FakeResponse(500, None)

    assert await async_mint_fcm_token(_GoogleDown()) is None


def test_checkin_response_parser_round_trip():
    # Craft a response: field 3 (time_msec, varint), 7 (android_id, fixed64),
    # 8 (security_token, fixed64), 1 (stats_ok, varint) in mixed order.
    def fixed64(field, value):
        return bytes([(field << 3) | 1]) + value.to_bytes(8, "little")

    def varint_field(field, value):
        return bytes([(field << 3) | 0, value])

    data = (
        varint_field(1, 1)
        + fixed64(7, 5600127947977108644)
        + varint_field(3, 42)
        + fixed64(8, 1190786897241537295)
    )
    android_id, security_token = _parse_checkin_response(data)
    assert android_id == 5600127947977108644
    assert security_token == 1190786897241537295


def test_checkin_request_is_android_bytes():
    # Encodes without error and poses as an Android device (Chrome-type check-in
    # makes register3 answer PHONE_REGISTRATION_ERROR).
    payload = _gcm_checkin_request()
    assert isinstance(payload, bytes) and len(payload) > 10
    assert b"Pixel 8" in payload
    assert b"Europe/Paris" in payload
    # No longer the old Chrome-browser check-in.
    assert b"94.0.4606.51" not in payload


# --- rejected login vs rejected token; preview host guard ------------------
from nexecur_api import NexecurSessionError  # noqa: E402
from nexecur_api_maprotection import API_BASE_URL  # noqa: E402


async def test_rejected_login_is_not_a_session_error():
    """Only this one may open re-authentication."""

    class _AuthFail(_FakeSession):
        def post(self, url, data=None, headers=None):
            self.calls.append(("POST", url, data, headers))
            return _FakeResponse(401, {"error": "invalid_grant"})

    session = _AuthFail()
    client = _client(session, site_id="SITE_A", refresh_token="RT")
    with pytest.raises(NexecurAuthError) as excinfo:
        await client.async_get_status()
    assert not isinstance(excinfo.value, NexecurSessionError)
    # Refresh token first, then the password: both rejected.
    assert [c[2]["grant_type"] for c in session.calls] == ["refresh_token", "password"]


async def test_api_401_is_a_session_error_and_the_next_call_logs_in_again():
    session = _FakeSession(request_payload=SITES_RESPONSE, request_status=401)
    client = _authed_client(session)
    client._site_id = "SITE_A"
    client._refresh_token = "RT"
    with pytest.raises(NexecurSessionError):
        await client.async_get_status()

    session._request_status = 200
    state = await client.async_get_status()
    assert state.status == 1
    # The retry went through a token refresh, not the password.
    token_calls = [c for c in session.calls if c[0] == "POST"]
    assert [c[2]["grant_type"] for c in token_calls] == ["refresh_token"]


@pytest.mark.parametrize(
    "url",
    [
        "https://cdn.example.com/preview.jpg",
        "http://web.maprotectionmaison.fr/preview.jpg",
        "https://web.maprotectionmaison.fr.evil.example/preview.jpg",
        "https://web.maprotectionmaison.fr@evil.example/preview.jpg",
        "https://evil.example/?u=https://web.maprotectionmaison.fr/",
    ],
)
async def test_fetch_bytes_sends_no_credentials_to_another_host(url):
    session = _CamSession()
    client = _authed_client(session)
    assert await client.async_fetch_bytes(url) == b"JPEGBYTES"
    assert session.calls[-1][3] == {}


async def test_fetch_bytes_authenticates_on_the_api_host():
    session = _CamSession()
    client = _authed_client(session)
    assert await client.async_fetch_bytes(API_BASE_URL + "/p.jpg") == b"JPEGBYTES"
    headers = session.calls[-1][3]
    assert headers["Authorization"] == "Bearer AT"
    assert headers["telId"] == "phone123"


@pytest.mark.parametrize(
    "status, payload",
    [
        (400, {"error": "invalid_request"}),
        (403, {"error": "temporarily_unavailable"}),
        (403, {}),  # no Keycloak error at all, e.g. a proxy page
        (400, None),
        (200, {}),  # success without a token
    ],
)
async def test_unusable_token_answer_is_not_a_rejected_login(status, payload):
    class _Odd(_FakeSession):
        def post(self, url, data=None, headers=None):
            return _FakeResponse(status, payload)

    client = _client(_Odd(), site_id="SITE_A")
    with pytest.raises(NexecurConnectionError):
        await client.async_login()


async def test_fetch_bytes_ignores_a_malformed_url():
    client = _authed_client(_CamSession())
    assert await client.async_fetch_bytes("https://[bad/preview.jpg") is None
