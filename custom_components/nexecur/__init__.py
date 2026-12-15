from __future__ import annotations

from datetime import timedelta
import logging
import time
from typing import Union

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DOMAIN,
    PLATFORMS,
    CONF_ALARM_VERSION,
    CONF_ID_SITE,
    CONF_PASSWORD,
    CONF_DEVICE_NAME,
    CONF_PHONE,
    CONF_EMAIL,
    CONF_ACCOUNT,
    CONF_COUNTRY_CODE,
    CONF_SSID,
    CONF_FEATURE_CODE,
    CONF_SESSION_ID,
    CONF_RF_SESSION_ID,
    CONF_USER_INFO,
    CONF_API_DOMAIN,
    CONF_INVERT_STATUS,
    CONF_USERNAME,
    CONF_SITE_ID,
    CONF_CLIENT_SECRET,
    CONF_FCM_CREDENTIALS,
    CONF_PHONE_ID,
    CONF_REFRESH_TOKEN,
    ALARM_VERSION_VIDEOFIED,
    ALARM_VERSION_HIKVISION,
    ALARM_VERSION_MAPROTECTION,
)
from .device_removal import is_stale_sub_device
from .nexecur_api import (
    NexecurAccountLockedError,
    NexecurAuthError,
    NexecurClient,
    NexecurError,
    NexecurSessionError,
)
from .nexecur_api_hikvision import (
    NexecurHikvisionClient,
    NexecurAccountLockedError as HikvisionAccountLockedError,
    NexecurAuthError as HikvisionAuthError,
    NexecurError as HikvisionError,
    NexecurMfaRequired,
)
from .nexecur_api_maprotection import (
    NexecurDeviceNotAuthorizedError,
    NexecurEmptySiteListError,
    NexecurMaProtectionClient,
    async_mint_fcm_token,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=30)

# How long the Ma Protection site list may stay empty before the coordinator
# tries to recover the session (force a fresh login, re-check authorization).
EMPTY_SITE_LIST_RECOVER_AFTER_S = 300  # ~5 min

# When the Ma Protection site list first came back empty, per config entry id.
# Kept at module level so the timer survives a setup retry (which rebuilds the
# coordinator closure and would otherwise reset it every attempt).
_MP_EMPTY_SINCE: dict[str, float] = {}

# A locked account is not proof of a wrong PIN or password, so it does not open
# re-authentication; but every further login attempt can extend the lock. Once
# the cloud reports one, leave the account alone for this long. Kept at module
# level, per config entry id, so the pause also holds across setup retries.
ACCOUNT_LOCKED_BACKOFF_S = 900  # 15 min
_LOCKED_UNTIL: dict[str, float] = {}


def _locked_backoff_message(entry: ConfigEntry, err: Exception | None = None) -> str | None:
    """Start (given a lock error) or check the pause; None when not paused."""
    if err is not None:
        _LOCKED_UNTIL[entry.entry_id] = time.monotonic() + ACCOUNT_LOCKED_BACKOFF_S
    remaining = _LOCKED_UNTIL.get(entry.entry_id, 0) - time.monotonic()
    if remaining <= 0:
        return None
    return (
        f"{err or 'The account was reported as locked'}; "
        f"next attempt in {int(remaining // 60) + 1} min"
    )


# Keys from raw API responses that must never reach coordinator.data:
# they would end up exposed in entity state attributes
SENSITIVE_RAW_KEYS = {"token", "password", "pin", "salt", "pwd", "sessionId", "session_id"}

# Type alias for all client types
NexecurClientType = Union[
    NexecurClient, NexecurHikvisionClient, NexecurMaProtectionClient
]


def _get_alarm_version(entry: ConfigEntry) -> str:
    """Get the alarm version from entry data, with backward compatibility."""
    # For backward compatibility: if no alarm_version key, assume Videofied
    return entry.data.get(CONF_ALARM_VERSION, ALARM_VERSION_VIDEOFIED)


# Entry keys that hold a rotating session rather than user configuration.
# They change on their own during normal operation, so a change to one of them
# must not be mistaken for the user editing the entry.
SESSION_KEYS = frozenset(
    {
        CONF_FEATURE_CODE,
        CONF_SESSION_ID,
        CONF_RF_SESSION_ID,
        CONF_USER_INFO,
        CONF_API_DOMAIN,
        CONF_REFRESH_TOKEN,
        CONF_FCM_CREDENTIALS,
    }
)


def _reload_signature(entry: ConfigEntry) -> tuple:
    """The part of an entry that actually warrants a reload when it changes."""
    return (
        {k: v for k, v in entry.data.items() if k not in SESSION_KEYS},
        dict(entry.options),
    )


def hikvision_session_data(client: NexecurHikvisionClient) -> dict:
    """Everything about a Hikvision client that must survive a restart."""
    return {
        CONF_FEATURE_CODE: client.feature_code,
        CONF_SESSION_ID: client.token,
        CONF_RF_SESSION_ID: client.rf_session_id,
        CONF_USER_INFO: client.user_info,
        CONF_API_DOMAIN: client.api_domain,
    }


def _persist_session(
    hass: HomeAssistant, entry: ConfigEntry, client: NexecurHikvisionClient
) -> None:
    """Write the current session back to the entry when it changed.

    Entries created before session persistence get one written on their next
    successful setup, so existing installs upgrade without being reconfigured.
    """
    fresh = hikvision_session_data(client)
    if all(entry.data.get(k) == v for k, v in fresh.items()):
        return
    hass.config_entries.async_update_entry(entry, data={**entry.data, **fresh})


def _persist_maprotection_token(
    hass: HomeAssistant, entry: ConfigEntry, client: NexecurMaProtectionClient
) -> None:
    """Keep the stored OAuth refresh token current when it rotates."""
    token = client.refresh_token
    if not token or entry.data.get(CONF_REFRESH_TOKEN) == token:
        return
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_REFRESH_TOKEN: token}
    )


async def _async_register_maprotection_push(
    hass: HomeAssistant, entry: ConfigEntry, client: NexecurMaProtectionClient
) -> None:
    """Confirm this device's push token on /firebase/config, like the app does.

    The identity is the native FCM token (phoneId), so there is nothing to
    obtain here. Best effort: a rejected /firebase/config is logged and ignored.
    """
    try:
        await client.async_register_push()
    except NexecurError as err:
        _LOGGER.debug("Ma Protection push registration failed: %s", err)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hass.data.setdefault(DOMAIN, {})

    if paused := _locked_backoff_message(entry):
        raise ConfigEntryNotReady(paused)

    session = async_get_clientsession(hass)
    alarm_version = _get_alarm_version(entry)

    client: NexecurClientType

    if alarm_version == ALARM_VERSION_HIKVISION:
        # Hikvision client
        # Get account from new format (CONF_ACCOUNT) or legacy format (CONF_PHONE/CONF_EMAIL)
        account = entry.data.get(CONF_ACCOUNT) or entry.data.get(CONF_PHONE) or entry.data.get(CONF_EMAIL, "")

        client = NexecurHikvisionClient(
            phone=account,
            password=entry.data[CONF_PASSWORD],
            country_code=entry.data.get(CONF_COUNTRY_CODE, "33"),
            ssid=entry.data.get(CONF_SSID, ""),
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=session,
            feature_code=entry.data.get(CONF_FEATURE_CODE),
            session_id=entry.data.get(CONF_SESSION_ID, ""),
            rf_session_id=entry.data.get(CONF_RF_SESSION_ID, ""),
            user_info=entry.data.get(CONF_USER_INFO),
            api_domain=entry.data.get(CONF_API_DOMAIN, ""),
        )
        try:
            # Refresh the stored session rather than logging in again: a fresh
            # login from an untrusted terminal is what triggers the challenge.
            await client.async_ensure_session()
        except NexecurMfaRequired as err:
            # Keep the feature code the challenge was issued against.
            _persist_session(hass, entry, client)
            raise ConfigEntryAuthFailed(str(err)) from err
        except HikvisionAccountLockedError as err:
            raise ConfigEntryNotReady(_locked_backoff_message(entry, err)) from err
        except HikvisionAuthError as err:
            # Rejected password: stop retrying and let the reauth flow ask for
            # the credentials again.
            raise ConfigEntryAuthFailed(str(err)) from err
        except HikvisionError as err:
            raise ConfigEntryNotReady(str(err)) from err

        _persist_session(hass, entry, client)
        _LOGGER.debug(
            "Nexecur Hikvision setup: session=%s account=%s",
            "obtained" if client.token else "missing",
            account[:4] + "***" if account else "",
        )
    elif alarm_version == ALARM_VERSION_MAPROTECTION:
        phone_id = entry.data[CONF_PHONE_ID]
        fcm_credentials = entry.data.get(CONF_FCM_CREDENTIALS)
        newly_minted = False
        if ":" not in phone_id:
            # Legacy uuid4 id: upgrade to a native-Android FCM token, the only
            # record shape the backend keeps through its nightly cleanup. The new
            # id is unauthorized, so the user does one SMS re-auth (below).
            minted = await async_mint_fcm_token(session)
            if minted:
                phone_id = minted["token"]
                fcm_credentials = minted
                newly_minted = True
                hass.config_entries.async_update_entry(
                    entry,
                    data={
                        **entry.data,
                        CONF_PHONE_ID: phone_id,
                        CONF_FCM_CREDENTIALS: minted,
                    },
                )
            else:
                _LOGGER.debug(
                    "Ma Protection native-token upgrade deferred: mint failed"
                )
        client = NexecurMaProtectionClient(
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
            phone_id=phone_id,
            site_id=entry.data[CONF_SITE_ID],
            client_secret=entry.data.get(CONF_CLIENT_SECRET, ""),
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=session,
            refresh_token=entry.data.get(CONF_REFRESH_TOKEN, ""),
            fcm_credentials=fcm_credentials,
        )
        try:
            await client.async_login()
            if newly_minted:
                # The new id is not authorized yet: send the SMS and open
                # re-authentication now instead of waiting for the first empty
                # /sites to trigger it minutes later.
                await client.async_request_device_authorization()
        except NexecurDeviceNotAuthorizedError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except NexecurSessionError as err:
            # A token refused right after login is not a rejected password.
            raise ConfigEntryNotReady(str(err)) from err
        except NexecurAuthError as err:
            # Credentials rejected: offer re-authentication instead of failing
            # permanently.
            raise ConfigEntryAuthFailed(str(err)) from err
        except NexecurError as err:
            raise ConfigEntryNotReady(str(err)) from err
        _persist_maprotection_token(hass, entry, client)
        # The app runs a version-compatibility check at startup; mirror it so the
        # request sequence matches. Best effort (swallows its own errors).
        await client.async_check_version()
        await _async_register_maprotection_push(hass, entry, client)
        _LOGGER.debug(
            "Nexecur Ma Protection setup: token=%s site=%s",
            "obtained" if client.token else "missing",
            entry.data.get(CONF_SITE_ID),
        )
    else:
        # Videofied client (default)
        client = NexecurClient(
            id_site=entry.data[CONF_ID_SITE],
            password=entry.data[CONF_PASSWORD],
            device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=session,
        )
        try:
            await client.async_login()
        except NexecurAccountLockedError as err:
            raise ConfigEntryNotReady(_locked_backoff_message(entry, err)) from err
        except NexecurAuthError as err:
            # Rejected code: a setup retry would send the same one again, so
            # ask the user instead.
            raise ConfigEntryAuthFailed(str(err)) from err
        except NexecurError as err:
            raise ConfigEntryNotReady(str(err)) from err

        _LOGGER.debug(
            "Nexecur Videofied setup: token=%s id_site=%s id_device=%s",
            "obtained" if getattr(client, "token", "") else "missing",
            entry.data.get(CONF_ID_SITE),
            getattr(client, "id_device", ""),
        )

        # Persist id_device to the entry for reuse (Videofied only)
        if not entry.data.get("id_device") and getattr(client, "id_device", None):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, "id_device": client.id_device}
            )

    async def async_update():
        if paused := _locked_backoff_message(entry):
            raise UpdateFailed(paused)
        try:
            state = await client.async_get_status()
            # A successful refresh ends any empty-list recovery timer.
            _MP_EMPTY_SINCE.pop(entry.entry_id, None)

            # Start with existing coordinator data to preserve switch states
            data = coordinator.data.copy() if coordinator.data else {}

            # Update with current panel status. Strip credential-like keys from
            # the raw API response so they never leak into entity attributes.
            safe_raw = {
                k: v for k, v in (state.raw or {}).items() if k not in SENSITIVE_RAW_KEYS
            }
            data.update(
                {
                    "panel_status": state.status,
                    "panel_sp1_available": state.panel_sp1_available,
                    "panel_sp2_available": state.panel_sp2_available,
                    "alarm_version": alarm_version,
                    **safe_raw,
                }
            )

            # Extract devices and cameras from site data
            raw_data = state.raw or {}
            devices = raw_data.get("devices", [])
            cameras = raw_data.get("cameras", [])

            # For Hikvision, fetch sub-devices with pagination
            if alarm_version == ALARM_VERSION_HIKVISION and hasattr(client, "async_get_sub_devices"):
                sub_devices = await client.async_get_sub_devices()
                zones = sub_devices.get("zones", [])
                keypads = sub_devices.get("keypads", [])
                sirens = sub_devices.get("sirens", [])
            else:
                # Fallback to raw data (for Videofied or if method not available)
                zones = raw_data.get("zones", [])
                keypads = raw_data.get("keypads", [])
                sirens = raw_data.get("sirens", [])

            _LOGGER.debug("Nexecur API response keys: %s", list(raw_data.keys()))
            _LOGGER.debug("Nexecur devices count: %d", len(devices))
            _LOGGER.debug("Nexecur cameras count: %d", len(cameras))
            _LOGGER.debug(
                "Nexecur sub-devices: zones=%d, keypads=%d, sirens=%d",
                len(zones),
                len(keypads),
                len(sirens),
            )

            # Initialize stream data if not present
            if "camera_streams" not in data:
                data["camera_streams"] = {}
            if "stream_switches" not in data:
                data["stream_switches"] = {}

            data["devices"] = devices
            data["cameras"] = cameras
            data["zones"] = zones
            data["keypads"] = keypads
            data["sirens"] = sirens

            # Ma Protection: list the radio peripherals and read the site
            # temperature. A failure here must not drop the alarm state, so
            # keep the previous values when a sub-call fails.
            if alarm_version == ALARM_VERSION_MAPROTECTION:
                try:
                    all_devices = await client.async_get_all_devices()
                    data["mp_devices"] = [
                        d for d in all_devices if d.get("isConnected")
                    ]
                    data["mp_cameras"] = client.filter_cameras(all_devices)
                except (NexecurError, HikvisionError) as err:
                    _LOGGER.debug("Ma Protection devices unavailable: %s", err)
                    data.setdefault("mp_devices", [])
                    data.setdefault("mp_cameras", [])
                data["mp_temperature"] = await client.async_get_temperature()

            # The cloud rotates the session on every refresh; keep the stored
            # copy current or the next restart falls back to a full login.
            if alarm_version == ALARM_VERSION_HIKVISION:
                _persist_session(hass, entry, client)
            elif alarm_version == ALARM_VERSION_MAPROTECTION:
                _persist_maprotection_token(hass, entry, client)

            return data
        except NexecurMfaRequired as err:
            # The cloud dropped this terminal's enrolment while we were running.
            # Ask for a new code instead of retrying forever.
            raise ConfigEntryAuthFailed(str(err)) from err
        except NexecurEmptySiteListError as err:
            # Ma Protection only: raised solely by that client when the backend
            # returns an empty site list. A short outage is transient, so keep
            # retrying. But a plain refresh keeps the same server session
            # alive, and if that session is the reason the list is empty, it
            # never recovers on its own. After ~5 minutes of empty lists, reset
            # the session with a full login, then re-check the authorization:
            # a lost authorization (or rejected credentials) raises
            # ConfigEntryAuthFailed so Home Assistant offers re-authentication
            # instead of staying stuck in "retry". The timer lives outside this
            # closure so it survives a setup retry.
            now = time.monotonic()
            since = _MP_EMPTY_SINCE.setdefault(entry.entry_id, now)
            if now - since >= EMPTY_SITE_LIST_RECOVER_AFTER_S:
                # Restart the window so recovery runs at most once per interval.
                _MP_EMPTY_SINCE[entry.entry_id] = now
                if hasattr(client, "async_force_password_login"):
                    try:
                        await client.async_force_password_login()
                        # Save the fresh token now: a setup retry rebuilds the
                        # client from entry.data, and without this it would pick
                        # the stale session back up and stay empty.
                        _persist_maprotection_token(hass, entry, client)
                    except NexecurAuthError as auth_err:
                        raise ConfigEntryAuthFailed(str(auth_err)) from auth_err
                    except NexecurError as relogin_err:
                        _LOGGER.debug(
                            "Ma Protection session reset failed: %s", relogin_err
                        )
                if hasattr(client, "async_request_device_authorization"):
                    try:
                        await client.async_request_device_authorization()
                        # Authorized again: re-attach the push token so the
                        # backend keeps this device through the next cleanup.
                        await _async_register_maprotection_push(
                            hass, entry, client
                        )
                    except NexecurDeviceNotAuthorizedError as auth_err:
                        raise ConfigEntryAuthFailed(str(auth_err)) from auth_err
                    except NexecurSessionError as probe_err:
                        # A refused token is not a rejected password: retry.
                        _LOGGER.debug(
                            "Ma Protection device-authorization probe failed: %s",
                            probe_err,
                        )
                    except NexecurAuthError as auth_err:
                        raise ConfigEntryAuthFailed(str(auth_err)) from auth_err
                    except NexecurError as probe_err:
                        _LOGGER.debug(
                            "Ma Protection device-authorization probe failed: %s",
                            probe_err,
                        )
            raise UpdateFailed(str(err)) from err
        except NexecurSessionError as err:
            # Ma Protection refused a token, not the password: the next poll
            # logs in again, and only a rejected login opens re-authentication.
            raise UpdateFailed(str(err)) from err
        except (NexecurAccountLockedError, HikvisionAccountLockedError) as err:
            # Back off: the polls of the next minutes fail without a request.
            raise UpdateFailed(_locked_backoff_message(entry, err)) from err
        except (NexecurAuthError, HikvisionAuthError) as err:
            # The login itself was rejected. Polling on would replay the same
            # credentials every 30 seconds and can get the account locked:
            # stop and ask the user to sign in again.
            raise ConfigEntryAuthFailed(str(err)) from err
        except (NexecurError, HikvisionError) as err:
            raise UpdateFailed(str(err)) from err

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=async_update,
        update_interval=SCAN_INTERVAL,
    )
    await coordinator.async_config_entry_first_refresh()

    hass.data[DOMAIN][entry.entry_id] = {
        "client": client,
        "coordinator": coordinator,
        "alarm_version": alarm_version,
        "reload_signature": _reload_signature(entry),
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when its configuration is updated from the options flow.

    Skipped when only the stored session rotated: that happens on every session
    refresh, and reloading there would refresh again and loop forever.
    """
    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if stored is not None:
        signature = _reload_signature(entry)
        if stored.get("reload_signature") == signature:
            return
        stored["reload_signature"] = signature

    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        _MP_EMPTY_SINCE.pop(entry.entry_id, None)
        _LOCKED_UNTIL.pop(entry.entry_id, None)
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a sub-device the alarm no longer reports.

    When a detector is replaced or removed from the alarm, its device stays in
    Home Assistant with every entity unavailable. This enables the "Delete"
    button for such devices only; the panel, cameras and sub-devices that are
    still reported cannot be deleted.
    """
    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not stored or stored.get("alarm_version") != ALARM_VERSION_HIKVISION:
        return False

    # Same main device identifier as the sensor and binary_sensor platforms.
    account = entry.data.get(CONF_ACCOUNT) or entry.data.get(CONF_PHONE, "unknown")
    return is_stale_sub_device(
        device_entry.identifiers,
        DOMAIN,
        f"hikvision_{account}",
        stored["coordinator"].data,
    )


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old entry to new version."""
    _LOGGER.debug("Migrating from version %s", config_entry.version)

    new_data = {**config_entry.data}
    version = config_entry.version

    if version == 1:
        # Migration from version 1 to 2: add alarm_version field
        if CONF_ALARM_VERSION not in new_data:
            # Existing entries are Videofied
            new_data[CONF_ALARM_VERSION] = ALARM_VERSION_VIDEOFIED
        version = 2

    if version == 2:
        # Version 3 maps the documented NEXECUR statuses (1 = full arming,
        # 2 = partial 1, 3 = partial 2), which is what "invert status" used to
        # produce by hand. Sites that needed the option are now the default.
        if new_data.get(CONF_INVERT_STATUS):
            new_data[CONF_INVERT_STATUS] = False
        version = 3

    if version != config_entry.version:
        hass.config_entries.async_update_entry(
            config_entry, data=new_data, version=version
        )
        _LOGGER.info("Migration to version %s successful", version)

    return True
