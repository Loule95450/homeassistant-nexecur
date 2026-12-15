from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    DOMAIN,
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
    CONF_SMS_CODE,
    CONF_LOGIN_METHOD,
    CONF_DISARM_CODE,
    CONF_ARM_CODE,
    CONF_INVERT_STATUS,
    CONF_USERNAME,
    CONF_SITE_ID,
    CONF_CLIENT_SECRET,
    CONF_PHONE_ID,
    CONF_REFRESH_TOKEN,
    CONF_FCM_CREDENTIALS,
    ALARM_VERSION_VIDEOFIED,
    ALARM_VERSION_HIKVISION,
    ALARM_VERSION_MAPROTECTION,
    LOGIN_METHOD_PHONE,
    LOGIN_METHOD_EMAIL,
)
from .code_options import apply_code_options
from .nexecur_api import (
    NexecurClient,
    NexecurAuthError,
    NexecurAccountLockedError,
    NexecurError,
    NexecurUnavailableError,
)
from .nexecur_api_maprotection import (
    NexecurMaProtectionClient,
    NexecurDeviceNotAuthorizedError,
    async_mint_fcm_token,
)

# Masked input: secrets must not show in clear text while typed or in screenshots.
SECRET = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)

# Step 1: Choose alarm version
VERSION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ALARM_VERSION, default=ALARM_VERSION_VIDEOFIED): vol.In(
            {
                ALARM_VERSION_VIDEOFIED: "Mon Nexecur (Videofied)",
                ALARM_VERSION_HIKVISION: "Nexecur Protection (Hikvision)",
                ALARM_VERSION_MAPROTECTION: "Ma Protection Maison",
            }
        ),
    }
)

# Step 2a: Videofied credentials
VIDEOFIED_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ID_SITE): str,
        vol.Required(CONF_PASSWORD): SECRET,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
        vol.Optional(CONF_DISARM_CODE): SECRET,
        vol.Optional(CONF_ARM_CODE): SECRET,
        vol.Optional(CONF_INVERT_STATUS, default=False): bool,
    }
)

# Step 2b: Hikvision - Choose login method
HIKVISION_METHOD_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LOGIN_METHOD, default=LOGIN_METHOD_PHONE): vol.In(
            {
                LOGIN_METHOD_PHONE: "Téléphone",
                LOGIN_METHOD_EMAIL: "Email",
            }
        ),
    }
)

# Step 3a: Hikvision - Phone credentials
HIKVISION_PHONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): str,
        vol.Required(CONF_PASSWORD): SECRET,
        vol.Optional(CONF_COUNTRY_CODE, default="33"): str,
        vol.Optional(CONF_SSID, default=""): str,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
    }
)

# Step 3b: Hikvision - Email credentials
HIKVISION_EMAIL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): SECRET,
        vol.Optional(CONF_SSID, default=""): str,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
    }
)

# Step 2c: Ma Protection credentials
MAPROTECTION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): SECRET,
        vol.Optional(CONF_CLIENT_SECRET, default=""): SECRET,
        vol.Optional(CONF_DEVICE_NAME, default="Home Assistant"): str,
        vol.Optional(CONF_DISARM_CODE): SECRET,
        vol.Optional(CONF_ARM_CODE): SECRET,
    }
)

# Re-auth: Videofied site code, checked against the stored site id
REAUTH_VIDEOFIED_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): SECRET,
    }
)

# Re-auth: Hikvision account and password (empty password = keep the stored one)
REAUTH_HIKVISION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ACCOUNT): str,
        vol.Optional(CONF_PASSWORD): SECRET,
    }
)

# Re-auth: Ma Protection username and password (empty password = keep the stored one)
REAUTH_MAPROTECTION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Optional(CONF_PASSWORD): SECRET,
    }
)

# Re-auth: enrol this terminal with the code received by SMS
REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SMS_CODE): str,
    }
)


class NexecurOptionsFlow(config_entries.OptionsFlow):
    """Manage the alarm codes and the Videofied status mapping."""

    def __init__(self, entry):
        self.entry = entry

    async def async_step_init(self, user_input=None):
        entry_data = dict(self.entry.data or {})

        if user_input is not None:
            self.hass.config_entries.async_update_entry(
                self.entry, data=apply_code_options(entry_data, user_input)
            )
            return self.async_create_entry(title="", data={})

        schema = {}
        # Once set, the disarm code is locked: only offer it while unset.
        if not entry_data.get(CONF_DISARM_CODE):
            schema[vol.Optional(CONF_DISARM_CODE)] = SECRET
        schema[
            vol.Optional(
                CONF_ARM_CODE,
                description={"suggested_value": entry_data.get(CONF_ARM_CODE)},
            )
        ] = SECRET
        if entry_data.get(CONF_ALARM_VERSION, ALARM_VERSION_VIDEOFIED) == ALARM_VERSION_VIDEOFIED:
            schema[
                vol.Required(
                    CONF_INVERT_STATUS,
                    default=entry_data.get(CONF_INVERT_STATUS, False),
                )
            ] = bool

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))


class NexecurConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    # One-shot guard: only request an enrolment code once per reauth flow.
    _enrolment_code_sent = False

    VERSION = 3

    def __init__(self):
        self._alarm_version: str = ""
        self._login_method: str = ""
        self._data: dict = {}
        self._sites: dict = {}
        self._auth_num_tel: str = ""
        # One-shot guard: only request a Ma Protection authorization SMS once
        # per re-authentication flow.
        self._auth_sms_sent = False
        # Credentials typed during re-authentication; stored on the entry only
        # once the whole flow has succeeded.
        self._reauth_data: dict = {}

    async def async_step_user(self, user_input=None):
        """Step 1: Choose alarm version."""
        errors = {}
        if user_input is not None:
            self._alarm_version = user_input[CONF_ALARM_VERSION]
            self._data[CONF_ALARM_VERSION] = self._alarm_version

            if self._alarm_version == ALARM_VERSION_VIDEOFIED:
                return await self.async_step_videofied()
            elif self._alarm_version == ALARM_VERSION_MAPROTECTION:
                return await self.async_step_maprotection()
            else:
                return await self.async_step_hikvision_method()

        return self.async_show_form(
            step_id="user",
            data_schema=VERSION_SCHEMA,
            errors=errors,
        )

    async def async_step_videofied(self, user_input=None):
        """Step 2a: Configure Videofied alarm."""
        errors = {}
        if user_input is not None:
            client = NexecurClient(
                session=async_get_clientsession(self.hass),
                id_site=user_input[CONF_ID_SITE],
                password=user_input[CONF_PASSWORD],
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except NexecurAccountLockedError:
                errors["base"] = "account_locked"
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurUnavailableError:
                # Nothing proves the PIN is wrong: the service or the panel is down.
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._data.update(user_input)
                await self.async_set_unique_id(f"videofied_{user_input[CONF_ID_SITE]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nexecur Videofied {user_input[CONF_ID_SITE]}",
                    data=self._data,
                )

        return self.async_show_form(
            step_id="videofied",
            data_schema=VIDEOFIED_SCHEMA,
            errors=errors,
        )

    async def async_step_hikvision_method(self, user_input=None):
        """Step 2b: Choose Hikvision login method (phone or email)."""
        errors = {}
        if user_input is not None:
            self._login_method = user_input[CONF_LOGIN_METHOD]
            self._data[CONF_LOGIN_METHOD] = self._login_method

            if self._login_method == LOGIN_METHOD_PHONE:
                return await self.async_step_hikvision_phone()
            else:
                return await self.async_step_hikvision_email()

        return self.async_show_form(
            step_id="hikvision_method",
            data_schema=HIKVISION_METHOD_SCHEMA,
            errors=errors,
        )

    async def async_step_hikvision_phone(self, user_input=None):
        """Step 3a: Configure Hikvision with phone number."""
        errors = {}
        if user_input is not None:
            from .nexecur_api_hikvision import (
                NexecurHikvisionClient,
                NexecurAccountLockedError as HikLockedError,
                NexecurAuthError as HikAuthError,
                NexecurError as HikError,
                NexecurUnknownAccountError as HikUnknownAccountError,
            )

            client = NexecurHikvisionClient(
                session=async_get_clientsession(self.hass),
                phone=user_input[CONF_PHONE],
                password=user_input[CONF_PASSWORD],
                country_code=user_input.get(CONF_COUNTRY_CODE, "33"),
                ssid=user_input.get(CONF_SSID, ""),
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except HikUnknownAccountError:
                # The two clouds hold different accounts: this is nearly always
                # a Videofied user who picked the Hikvision version.
                errors["base"] = "unknown_account"
            except HikLockedError:
                errors["base"] = "account_locked"
            except HikAuthError:
                errors["base"] = "auth"
            except HikError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._data.update(user_input)
                # Store account for unified access
                self._data[CONF_ACCOUNT] = user_input[CONF_PHONE]
                # Keep the session the cloud just handed us: re-logging in from
                # this terminal later would trigger the enrolment challenge.
                from . import hikvision_session_data

                self._data.update(hikvision_session_data(client))
                await self.async_set_unique_id(f"hikvision_{user_input[CONF_PHONE]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nexecur Hikvision {user_input[CONF_PHONE]}",
                    data=self._data,
                )
            finally:
                await client.async_close()

        return self.async_show_form(
            step_id="hikvision_phone",
            data_schema=HIKVISION_PHONE_SCHEMA,
            errors=errors,
        )

    async def async_step_hikvision_email(self, user_input=None):
        """Step 3b: Configure Hikvision with email."""
        errors = {}
        if user_input is not None:
            from .nexecur_api_hikvision import (
                NexecurHikvisionClient,
                NexecurAccountLockedError as HikLockedError,
                NexecurAuthError as HikAuthError,
                NexecurError as HikError,
                NexecurUnknownAccountError as HikUnknownAccountError,
            )

            client = NexecurHikvisionClient(
                session=async_get_clientsession(self.hass),
                phone=user_input[CONF_EMAIL],  # API uses same param
                password=user_input[CONF_PASSWORD],
                country_code="",  # Not needed for email
                ssid=user_input.get(CONF_SSID, ""),
                device_name=user_input.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except HikUnknownAccountError:
                # The two clouds hold different accounts: this is nearly always
                # a Videofied user who picked the Hikvision version.
                errors["base"] = "unknown_account"
            except HikLockedError:
                errors["base"] = "account_locked"
            except HikAuthError:
                errors["base"] = "auth"
            except HikError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                self._data.update(user_input)
                # Store account for unified access
                self._data[CONF_ACCOUNT] = user_input[CONF_EMAIL]
                # Keep the session the cloud just handed us: re-logging in from
                # this terminal later would trigger the enrolment challenge.
                from . import hikvision_session_data

                self._data.update(hikvision_session_data(client))
                await self.async_set_unique_id(f"hikvision_{user_input[CONF_EMAIL]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Nexecur Hikvision {user_input[CONF_EMAIL]}",
                    data=self._data,
                )
            finally:
                await client.async_close()

        return self.async_show_form(
            step_id="hikvision_email",
            data_schema=HIKVISION_EMAIL_SCHEMA,
            errors=errors,
        )

    async def async_step_maprotection(self, user_input=None):
        """Step 2c: Configure a Ma Protection account."""
        errors = {}
        if user_input is not None:
            # The device identity is a native-Android FCM token: mint it once so
            # every request matches the Android app. A hex fallback would be the
            # very record the backend purges nightly, so fail instead of using one.
            if not self._data.get(CONF_PHONE_ID):
                minted = await async_mint_fcm_token(
                    async_get_clientsession(self.hass)
                )
                if not minted:
                    errors["base"] = "service_unavailable"
                    return self.async_show_form(
                        step_id="maprotection",
                        data_schema=MAPROTECTION_SCHEMA,
                        errors=errors,
                    )
                self._data[CONF_PHONE_ID] = minted["token"]
                self._data[CONF_FCM_CREDENTIALS] = minted
            # Keep the credentials and the minted phoneId so the device-
            # authorization retry step can reconnect without re-asking.
            self._data.update(
                {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_ACCOUNT: user_input[CONF_USERNAME],
                    CONF_CLIENT_SECRET: user_input.get(CONF_CLIENT_SECRET, ""),
                    CONF_DEVICE_NAME: user_input.get(
                        CONF_DEVICE_NAME, "Home Assistant"
                    ),
                }
            )
            if user_input.get(CONF_DISARM_CODE):
                self._data[CONF_DISARM_CODE] = user_input[CONF_DISARM_CODE]
            if user_input.get(CONF_ARM_CODE):
                self._data[CONF_ARM_CODE] = user_input[CONF_ARM_CODE]

            try:
                sites = await self._maprotection_connect()
            except NexecurDeviceNotAuthorizedError as err:
                self._auth_num_tel = err.num_tel
                return await self.async_step_maprotection_authorize()
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                result = await self._maprotection_finish(sites)
                if result is not None:
                    return result
                errors["base"] = "no_sites"

        return self.async_show_form(
            step_id="maprotection",
            data_schema=MAPROTECTION_SCHEMA,
            errors=errors,
        )

    async def async_step_maprotection_authorize(self, user_input=None):
        """Wait for the user to authorize this device by SMS, then continue.

        The backend sent an SMS to the account's phone; approval happens there,
        not here. The user validates this form once done, and we retry.
        """
        errors = {}
        if user_input is not None:
            try:
                sites = await self._maprotection_connect()
            except NexecurDeviceNotAuthorizedError as err:
                self._auth_num_tel = err.num_tel
                errors["base"] = "device_pending"
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                result = await self._maprotection_finish(sites)
                if result is not None:
                    return result
                errors["base"] = "no_sites"

        return self.async_show_form(
            step_id="maprotection_authorize",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"num_tel": self._auth_num_tel or ""},
        )

    async def _maprotection_connect(self):
        """Log in, authorize this device, and return the account's sites.

        Raises NexecurDeviceNotAuthorizedError while the phone is not yet
        approved. Stores a fresh refresh token on success.
        """
        client = NexecurMaProtectionClient(
            username=self._data[CONF_USERNAME],
            password=self._data[CONF_PASSWORD],
            phone_id=self._data[CONF_PHONE_ID],
            client_secret=self._data.get(CONF_CLIENT_SECRET, ""),
            device_name=self._data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=async_get_clientsession(self.hass),
        )
        await client.async_login()
        await client.async_request_device_authorization()
        sites = await client.async_get_sites()
        self._data[CONF_REFRESH_TOKEN] = client.refresh_token
        return sites

    async def _maprotection_finish(self, sites):
        """Route to site selection or entry creation; None means no sites."""
        if not sites:
            return None
        self._sites = {
            site["siteId"]: site.get("name") or site["siteId"]
            for site in sites
            if site.get("siteId")
        }
        if len(self._sites) == 1:
            return await self._create_maprotection_entry(next(iter(self._sites)))
        return await self.async_step_maprotection_site()

    async def async_step_maprotection_site(self, user_input=None):
        """Pick which site to control when the account has several."""
        if user_input is not None:
            return await self._create_maprotection_entry(user_input[CONF_SITE_ID])

        return self.async_show_form(
            step_id="maprotection_site",
            data_schema=vol.Schema(
                {vol.Required(CONF_SITE_ID): vol.In(self._sites)}
            ),
        )

    async def _create_maprotection_entry(self, site_id: str):
        """Finalise a Ma Protection entry for the chosen site."""
        self._data[CONF_SITE_ID] = site_id
        await self.async_set_unique_id(f"maprotection_{site_id}")
        self._abort_if_unique_id_configured()
        name = self._sites.get(site_id, site_id)
        return self.async_create_entry(
            title=f"Nexecur Ma Protection {name}",
            data=self._data,
        )

    async def async_step_reauth(self, entry_data):
        """Handle re-authentication triggered by ConfigEntryAuthFailed."""
        self._enrolment_code_sent = False
        self._auth_sms_sent = False
        self._reauth_data = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        version = (
            entry.data.get(CONF_ALARM_VERSION, ALARM_VERSION_VIDEOFIED)
            if entry is not None
            else ALARM_VERSION_HIKVISION
        )
        # Always ask for the credentials first: the flow cannot tell why the
        # login was refused, and replaying the stored ones by itself is what
        # gets an account locked. Each app then continues with its own step
        # (SMS link for Ma Protection, enrolment code for Hikvision).
        if version == ALARM_VERSION_MAPROTECTION:
            return await self.async_step_reauth_maprotection_credentials()
        if version == ALARM_VERSION_VIDEOFIED:
            return await self.async_step_reauth_videofied()
        return await self.async_step_reauth_hikvision()

    async def _async_save_and_reload(self, entry, data) -> None:
        """Store re-entered credentials on the entry and reload it once.

        A loaded entry already reloads itself when its configuration changes
        (see _async_update_listener); reloading here too would log in twice.
        """
        from . import _reload_signature

        before = _reload_signature(entry)
        loaded = entry.state is config_entries.ConfigEntryState.LOADED
        self.hass.config_entries.async_update_entry(entry, data=data)
        if not (loaded and _reload_signature(entry) != before):
            await self.hass.config_entries.async_reload(entry.entry_id)

    async def async_step_reauth_videofied(self, user_input=None):
        """Ask again for the Videofied site code, for the stored site id."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors = {}
        if user_input is not None:
            client = NexecurClient(
                session=async_get_clientsession(self.hass),
                id_site=entry.data[CONF_ID_SITE],
                password=user_input[CONF_PASSWORD],
                device_name=entry.data.get(CONF_DEVICE_NAME, "Home Assistant"),
            )
            try:
                await client.async_login()
            except NexecurAccountLockedError:
                errors["base"] = "account_locked"
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurUnavailableError:
                # Nothing proves the code is wrong: the service or the panel is down.
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                await self._async_save_and_reload(
                    entry,
                    {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_videofied",
            data_schema=REAUTH_VIDEOFIED_SCHEMA,
            errors=errors,
            description_placeholders={"id_site": str(entry.data.get(CONF_ID_SITE, ""))},
        )

    def _reauth_hikvision_client(self, entry):
        """Build a Hikvision client from the entry and the re-entered password."""
        from .nexecur_api_hikvision import NexecurHikvisionClient

        data = {**entry.data, **self._reauth_data}
        return NexecurHikvisionClient(
            session=async_get_clientsession(self.hass),
            phone=data.get(CONF_ACCOUNT)
            or data.get(CONF_PHONE)
            or data.get(CONF_EMAIL, ""),
            password=data[CONF_PASSWORD],
            country_code=data.get(CONF_COUNTRY_CODE, "33"),
            ssid=data.get(CONF_SSID, ""),
            device_name=data.get(CONF_DEVICE_NAME, "Home Assistant"),
            # Enrol the very feature code the code was issued for.
            feature_code=data.get(CONF_FEATURE_CODE),
        )

    async def async_step_reauth_hikvision(self, user_input=None):
        """Ask again for the Hikvision account and password, then sign in.

        The account identifies the entry and its entities, so it is only
        confirmed here. When the cloud then wants this terminal enrolled, the
        flow continues with the SMS code step.
        """
        from .nexecur_api_hikvision import (
            NexecurAccountLockedError as HikLockedError,
            NexecurAuthError as HikAuthError,
            NexecurError as HikError,
            NexecurMfaRequired,
        )

        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        account = (
            entry.data.get(CONF_ACCOUNT)
            or entry.data.get(CONF_PHONE)
            or entry.data.get(CONF_EMAIL, "")
        )
        errors = {}
        if user_input is not None:
            if user_input[CONF_ACCOUNT].strip() != account:
                errors["base"] = "wrong_account"
            else:
                self._reauth_data = {}
                if user_input.get(CONF_PASSWORD):
                    self._reauth_data[CONF_PASSWORD] = user_input[CONF_PASSWORD]
                client = self._reauth_hikvision_client(entry)
                try:
                    await client.async_login()
                except NexecurMfaRequired:
                    return await self.async_step_reauth_confirm()
                except HikLockedError:
                    errors["base"] = "account_locked"
                except HikAuthError:
                    errors["base"] = "auth"
                except HikError:
                    errors["base"] = "service_unavailable"
                except Exception:
                    errors["base"] = "unknown"
                else:
                    from . import hikvision_session_data

                    await self._async_save_and_reload(
                        entry,
                        {
                            **entry.data,
                            **self._reauth_data,
                            **hikvision_session_data(client),
                        },
                    )
                    return self.async_abort(reason="reauth_successful")
                finally:
                    await client.async_close()

        return self.async_show_form(
            step_id="reauth_hikvision",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_HIKVISION_SCHEMA, {CONF_ACCOUNT: account}
            ),
            errors=errors,
        )

    def _reauth_maprotection_client(self, entry):
        """Build a Ma Protection client from the entry and the re-entered credentials."""
        data = {**entry.data, **self._reauth_data}
        return NexecurMaProtectionClient(
            username=data[CONF_USERNAME],
            password=data[CONF_PASSWORD],
            phone_id=data[CONF_PHONE_ID],
            site_id=data.get(CONF_SITE_ID, ""),
            client_secret=data.get(CONF_CLIENT_SECRET, ""),
            device_name=data.get(CONF_DEVICE_NAME, "Home Assistant"),
            session=async_get_clientsession(self.hass),
            refresh_token=data.get(CONF_REFRESH_TOKEN, ""),
        )

    async def async_step_reauth_maprotection_credentials(self, user_input=None):
        """Ask again for the Ma Protection username and password.

        Once they are accepted, the flow continues with the device
        authorization step (SMS link), which also covers a lost authorization.
        """
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            changed = bool(user_input.get(CONF_PASSWORD)) or (
                username != entry.data.get(CONF_USERNAME)
            )
            self._reauth_data = {CONF_USERNAME: username}
            if user_input.get(CONF_PASSWORD):
                self._reauth_data[CONF_PASSWORD] = user_input[CONF_PASSWORD]
            client = self._reauth_maprotection_client(entry)
            try:
                if changed:
                    # A still-valid refresh token would hide a wrong password:
                    # have the typed credentials checked for real.
                    await client.async_force_password_login()
                else:
                    await client.async_login()
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                if client.refresh_token:
                    self._reauth_data[CONF_REFRESH_TOKEN] = client.refresh_token
                return await self.async_step_reauth_maprotection()
            finally:
                await client.async_close()

        return self.async_show_form(
            step_id="reauth_maprotection_credentials",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_MAPROTECTION_SCHEMA,
                {CONF_USERNAME: entry.data.get(CONF_USERNAME, "")},
            ),
            errors=errors,
        )

    async def _reauth_maprotection_connect(self, entry):
        """Log in, authorize this device, and return the account's sites.

        Same phoneId as the stored entry, so entities and history survive.
        Stores a fresh refresh token on the entry when it rotates.
        """
        client = self._reauth_maprotection_client(entry)
        try:
            await client.async_login()
            await client.async_request_device_authorization()
            sites = await client.async_get_sites()
        finally:
            await client.async_close()
        if client.refresh_token:
            # Saved with the re-entered credentials once the flow succeeds.
            self._reauth_data[CONF_REFRESH_TOKEN] = client.refresh_token
        return sites

    async def async_step_reauth_maprotection(self, user_input=None):
        """Re-authorize a Ma Protection device whose authorization was lost.

        The backend lost this phoneId, so the site list comes back empty and
        the integration stays unavailable. Ask the backend to send a new SMS
        link, then reload with the same phoneId: entities and history are
        preserved, no delete/re-add needed.
        """
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors = {}
        if user_input is None:
            # First time the form is shown: request the authorization SMS once.
            if not self._auth_sms_sent:
                client = self._reauth_maprotection_client(entry)
                try:
                    await client.async_login()
                    await client.async_request_device_authorization()
                except NexecurDeviceNotAuthorizedError as err:
                    self._auth_num_tel = err.num_tel
                    self._auth_sms_sent = True
                except NexecurAuthError:
                    errors["base"] = "auth"
                except NexecurError:
                    errors["base"] = "service_unavailable"
                except Exception:
                    errors["base"] = "unknown"
                else:
                    # Already authorized (204): nothing to approve, just reload.
                    await self._async_save_and_reload(
                        entry, {**entry.data, **self._reauth_data}
                    )
                    return self.async_abort(reason="reauth_successful")
                finally:
                    await client.async_close()
        else:
            # The user followed the SMS link: retry the connection.
            try:
                sites = await self._reauth_maprotection_connect(entry)
            except NexecurDeviceNotAuthorizedError as err:
                self._auth_num_tel = err.num_tel
                errors["base"] = "device_pending"
            except NexecurAuthError:
                errors["base"] = "auth"
            except NexecurError:
                errors["base"] = "service_unavailable"
            except Exception:
                errors["base"] = "unknown"
            else:
                if any(
                    site.get("siteId") == entry.data.get(CONF_SITE_ID)
                    for site in sites
                ):
                    await self._async_save_and_reload(
                        entry, {**entry.data, **self._reauth_data}
                    )
                    return self.async_abort(reason="reauth_successful")
                errors["base"] = "no_sites"

        return self.async_show_form(
            step_id="reauth_maprotection",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"num_tel": self._auth_num_tel or ""},
        )

    async def async_step_reauth_confirm(self, user_input=None):
        """Enrol this terminal by confirming the code sent by SMS.

        Updates the existing entry: the unique ID, entities and their history
        are preserved, so nothing has to be set up again.
        """
        from .nexecur_api_hikvision import (
            NexecurAuthError as HikAuthError,
            NexecurMfaRequired,
        )

        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors = {}
        client = self._reauth_hikvision_client(entry)

        try:
            if user_input is None:
                # First time the form is shown: request exactly one code, so the
                # one the user is about to read stays the valid one.
                if not self._enrolment_code_sent:
                    try:
                        await client.async_send_mfa_code()
                    except HikAuthError:
                        errors["base"] = "code_request_failed"
                    else:
                        self._enrolment_code_sent = True
            else:
                try:
                    await client.async_login(sms_code=user_input[CONF_SMS_CODE].strip())
                except NexecurMfaRequired:
                    errors["base"] = "invalid_sms_code"
                except HikAuthError:
                    errors["base"] = "auth"
                except Exception:
                    errors["base"] = "unknown"
                else:
                    from . import hikvision_session_data

                    await self._async_save_and_reload(
                        entry,
                        {
                            **entry.data,
                            **self._reauth_data,
                            **hikvision_session_data(client),
                        },
                    )
                    return self.async_abort(reason="reauth_successful")
        finally:
            await client.async_close()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NexecurOptionsFlow(config_entry)
