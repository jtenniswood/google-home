"""Set up Google Home account linking and entity exposure in Home Assistant."""

import re
import secrets
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import probatio
from homeassistant.components.google_assistant.const import (
    CONF_EXPOSED_DOMAINS,
    CONF_PROJECT_ID,
    CONF_REPORT_STATE,
    CONF_SECURE_DEVICES_PIN,
)
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_CREDENTIAL_ID,
    CONF_CREDENTIAL_SOURCE,
    CONF_EXCLUDED_ENTITIES,
    CONF_EXTERNAL_URL,
    CONF_IMPORT_YAML_LINKS,
    CONF_INCLUDED_ENTITIES,
    CONF_ORIGINAL_PROJECT_ID,
    CONF_SECRET_NAME,
    CONF_SERVICE_ACCOUNT_JSON,
    DOMAIN,
    FULFILLMENT_PATH,
    GOOGLE_CLIENT_ID_PREFIX,
    SOURCE_KEEP,
    SOURCE_PASTE,
    SOURCE_SECRETS,
    SUPPORTED_DOMAINS,
)
from .credentials import (
    InvalidCredentials,
    async_load_credentials,
    async_save_credentials,
    credentials_store,
    load_yaml_credentials,
    normalize_credentials,
)

PROJECT_ID = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
SECRET_NAME = re.compile(r"[\w.-]+")


def external_origin(value: str) -> str:
    """Accept the HTTPS origin Google will use for account linking."""
    url = urlsplit(value.strip())
    # Accessing port checks that a supplied port is a number within range.
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.port == 0
        or url.path not in ("", "/")
        or url.query
        or url.fragment
        or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", url.netloc)
    ):
        raise ValueError("Expected the public HTTPS origin")
    return f"https://{url.netloc}"


def exposure_schema(settings: Mapping[str, Any]) -> probatio.Schema:
    """Build native Home Assistant selectors for the exposure rules."""
    entities = EntitySelector(
        EntitySelectorConfig(multiple=True, filter={"domain": SUPPORTED_DOMAINS})
    )
    return probatio.Schema(
        {
            probatio.Required(
                CONF_EXPOSED_DOMAINS, default=settings.get(CONF_EXPOSED_DOMAINS, [])
            ): SelectSelector(
                SelectSelectorConfig(
                    options=SUPPORTED_DOMAINS,
                    multiple=True,
                    mode="dropdown",
                    translation_key="domains",
                )
            ),
            probatio.Required(
                CONF_INCLUDED_ENTITIES, default=settings.get(CONF_INCLUDED_ENTITIES, [])
            ): entities,
            probatio.Required(
                CONF_EXCLUDED_ENTITIES, default=settings.get(CONF_EXCLUDED_ENTITIES, [])
            ): entities,
            probatio.Required(
                CONF_REPORT_STATE, default=settings.get(CONF_REPORT_STATE, False)
            ): BooleanSelector(),
        }
    )


class GoogleHomeBridgeFlow(ConfigFlow, domain=DOMAIN):
    """Collect project details, credentials, exposure rules and linking URLs."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._options: dict[str, Any] = {}
        self._credentials: dict[str, Any] | None = None
        self._keep_credentials = False
        self._client_secret = secrets.token_hex(16)

    @staticmethod
    @callback
    def async_get_options_flow(_entry: ConfigEntry) -> OptionsFlow:
        """Open the entity exposure settings."""
        return ExposureOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect the Google project and public Home Assistant address."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self._async_project("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the project, linked address, or service account key."""
        return await self._async_project("reconfigure", user_input)

    async def _async_project(
        self, step: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        reconfigure = step == "reconfigure"
        defaults = self._get_reconfigure_entry().data if reconfigure else {}

        errors = {}
        if user_input is not None:
            source = user_input[CONF_CREDENTIAL_SOURCE] if reconfigure else SOURCE_PASTE
            project_id = user_input[CONF_PROJECT_ID].strip()

            if not PROJECT_ID.fullmatch(project_id):
                errors[CONF_PROJECT_ID] = "invalid_project_id"
            try:
                origin = external_origin(user_input[CONF_EXTERNAL_URL])
            except ValueError:
                errors[CONF_EXTERNAL_URL] = "invalid_external_url"

            if (
                not errors
                and source == SOURCE_KEEP
                and project_id != defaults[CONF_PROJECT_ID]
            ):
                try:
                    await async_load_credentials(
                        self.hass, {**defaults, CONF_PROJECT_ID: project_id}
                    )
                except InvalidCredentials as err:
                    errors["base"] = str(err)

            if not errors:
                self._data = {
                    CONF_PROJECT_ID: project_id,
                    CONF_EXTERNAL_URL: origin,
                }
                self._keep_credentials = source == SOURCE_KEEP
                if not self._keep_credentials:
                    self._data[CONF_CREDENTIAL_SOURCE] = source
                return await self.async_step_link()

        fields = {
            probatio.Required(CONF_PROJECT_ID): TextSelector(),
            probatio.Required(CONF_EXTERNAL_URL): TextSelector(
                TextSelectorConfig(type=TextSelectorType.URL)
            ),
        }
        if reconfigure:
            fields[probatio.Required(CONF_CREDENTIAL_SOURCE, default=SOURCE_KEEP)] = (
                SelectSelector(
                    SelectSelectorConfig(
                        options=[SOURCE_KEEP, SOURCE_PASTE, SOURCE_SECRETS],
                        translation_key="credential_source",
                    )
                )
            )
        suggested = {
            key: defaults[key]
            for key in (CONF_PROJECT_ID, CONF_EXTERNAL_URL)
            if key in defaults
        }
        if CONF_EXTERNAL_URL not in suggested:
            try:
                suggested[CONF_EXTERNAL_URL] = get_url(
                    self.hass, require_ssl=True, allow_internal=False, allow_cloud=False
                )
            except NoURLAvailableError:
                pass

        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(fields), user_input or suggested
            ),
            errors=errors,
        )

    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Get the key from the selected source and validate its format."""
        source = self._data[CONF_CREDENTIAL_SOURCE]
        project_id = self._data[CONF_PROJECT_ID]
        errors = {}
        if user_input is not None:
            try:
                if source == SOURCE_SECRETS:
                    secret_name = user_input[CONF_SECRET_NAME].strip()
                    if not SECRET_NAME.fullmatch(secret_name):
                        raise InvalidCredentials("secret_unavailable")
                    await self.hass.async_add_executor_job(
                        load_yaml_credentials,
                        self.hass.config.path("configuration.yaml"),
                        secret_name,
                        project_id,
                    )
                    self._data[CONF_SECRET_NAME] = secret_name
                else:
                    self._credentials = await self.hass.async_add_executor_job(
                        normalize_credentials,
                        user_input[CONF_SERVICE_ACCOUNT_JSON],
                        project_id,
                        user_input.get(CONF_SECURE_DEVICES_PIN),
                    )
                if self.source == SOURCE_RECONFIGURE:
                    return await self._async_finish()
            except InvalidCredentials as err:
                errors["base"] = str(err)
            else:
                return await self.async_step_exposure()

        if source == SOURCE_SECRETS:
            schema = probatio.Schema(
                {probatio.Required(CONF_SECRET_NAME): TextSelector()}
            )
            if self.source == SOURCE_RECONFIGURE:
                schema = self.add_suggested_values_to_schema(
                    schema, self._get_reconfigure_entry().data
                )
        else:
            schema = probatio.Schema(
                {
                    probatio.Required(CONF_SERVICE_ACCOUNT_JSON): TextSelector(
                        TextSelectorConfig(multiline=True)
                    ),
                    probatio.Optional(CONF_SECURE_DEVICES_PIN): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            )
        return self.async_show_form(
            step_id="credentials",
            data_schema=schema,
            errors=errors,
            description_placeholders={"project_id": project_id},
        )

    async def async_step_exposure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Review what Google will be able to see and control."""
        errors = {}
        if user_input is not None:
            self._options.update(user_input)
            try:
                return await self._async_finish()
            except InvalidCredentials as err:
                errors["base"] = str(err)
        return self.async_show_form(
            step_id="exposure",
            data_schema=exposure_schema(self._options),
            errors=errors,
        )

    async def async_step_link(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the Google Console settings before collecting credentials."""
        if user_input is not None:
            if self._keep_credentials:
                return await self._async_finish()
            return await self.async_step_credentials()

        project_id = self._data[CONF_PROJECT_ID]
        origin = self._data[CONF_EXTERNAL_URL]
        return self.async_show_form(
            step_id="link",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "client_id": f"{GOOGLE_CLIENT_ID_PREFIX}{project_id}",
                "client_secret": self._client_secret,
                "authorize_url": f"{origin}/auth/authorize",
                "token_url": f"{origin}/auth/token",
                "fulfillment_url": f"{origin}{FULFILLMENT_PATH}",
            },
        )

    async def _async_finish(self) -> ConfigFlowResult:
        """Save the credentials and create or update the integration."""
        project_id = self._data[CONF_PROJECT_ID]
        if self._credentials is not None:
            self._data[CONF_CREDENTIAL_ID] = await async_save_credentials(
                self.hass, self._credentials
            )
        if self.source != SOURCE_RECONFIGURE:
            self._data[CONF_IMPORT_YAML_LINKS] = False
            return self.async_create_entry(
                title=project_id, data=self._data, options=self._options
            )

        entry = self._get_reconfigure_entry()
        previous_project_id = entry.data[CONF_PROJECT_ID]
        self._data[CONF_ORIGINAL_PROJECT_ID] = entry.data.get(
            CONF_ORIGINAL_PROJECT_ID, previous_project_id
        )
        title = project_id if entry.title == previous_project_id else entry.title
        if self._keep_credentials:
            return self.async_update_reload_and_abort(
                entry, title=title, data_updates=self._data
            )
        self._data[CONF_IMPORT_YAML_LINKS] = entry.data.get(CONF_IMPORT_YAML_LINKS, True)
        previous_id = entry.data.get(CONF_CREDENTIAL_ID)
        result = self.async_update_reload_and_abort(entry, title=title, data=self._data)
        if previous_id and previous_id != self._data.get(CONF_CREDENTIAL_ID):
            await credentials_store(self.hass, previous_id).async_remove()
        return result


class ExposureOptionsFlow(OptionsFlowWithReload):
    """Edit domain and entity rules with Home Assistant's own pickers."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Save and apply device exposure and state reporting settings."""
        options = self.config_entry.options
        if user_input is not None:
            return self.async_create_entry(data={**options, **user_input})
        return self.async_show_form(
            step_id="init", data_schema=exposure_schema(options)
        )
