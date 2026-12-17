"""Set up the Google Home Bridge integration."""

from http import HTTPStatus

from homeassistant.components.google_assistant.const import (
    CONF_ENTITY_CONFIG,
    CONF_EXPOSE,
    CONF_EXPOSE_BY_DEFAULT,
    CONF_EXPOSED_DOMAINS,
    CONF_PROJECT_ID,
    CONF_REPORT_STATE,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryError, ServiceValidationError
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .bridge import BridgeConfig, LinkedUsers
from .const import (
    CONF_CREDENTIAL_ID,
    CONF_EXCLUDED_ENTITIES,
    CONF_INCLUDED_ENTITIES,
    DOMAIN,
    GOOGLE_CLIENT_ID_PREFIX,
)
from .credentials import InvalidCredentials, async_load_credentials, credentials_store
from .http import DATA_BRIDGE, GoogleBridgeView

PLATFORMS = (Platform.BUTTON, Platform.SENSOR)


async def async_setup(hass: HomeAssistant, _config: ConfigType) -> bool:
    """Register one stable endpoint and one administrator-only sync action."""
    hass.http.register_view(GoogleBridgeView)

    async def request_sync(_call: ServiceCall) -> None:
        if (runtime := hass.data.get(DATA_BRIDGE)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_loaded"
            )
        config, _ = runtime
        if not config.async_get_agent_users():
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_linked"
            )
        status = await config.async_sync_entities_all()
        if status >= HTTPStatus.BAD_REQUEST:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="sync_failed",
                translation_placeholders={"status": str(status)},
            )

    async_register_admin_service(hass, DOMAIN, "request_sync", request_sync)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry[BridgeConfig]
) -> bool:
    """Start the bridge using the UI configuration and resolved credentials."""
    try:
        credentials = await async_load_credentials(hass, entry.data)
    except InvalidCredentials as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="credentials_unavailable"
        ) from err

    entity_config = {
        entity_id: dict(settings)
        for entity_id, settings in entry.options.get(CONF_ENTITY_CONFIG, {}).items()
    }
    for entity_id in entry.options.get(CONF_INCLUDED_ENTITIES, []):
        entity_config.setdefault(entity_id, {})[CONF_EXPOSE] = True
    for entity_id in entry.options.get(CONF_EXCLUDED_ENTITIES, []):
        entity_config.setdefault(entity_id, {})[CONF_EXPOSE] = False

    project_id = entry.data[CONF_PROJECT_ID]
    config = BridgeConfig(
        hass,
        {
            CONF_PROJECT_ID: project_id,
            CONF_EXPOSE_BY_DEFAULT: True,
            CONF_EXPOSED_DOMAINS: entry.options.get(CONF_EXPOSED_DOMAINS, []),
            CONF_REPORT_STATE: entry.options.get(CONF_REPORT_STATE, False),
            CONF_ENTITY_CONFIG: entity_config,
            **credentials,
        },
    )
    await config.async_initialize()
    entry.runtime_data = config
    hass.data[DATA_BRIDGE] = (config, f"{GOOGLE_CLIENT_ID_PREFIX}{project_id}")
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data.pop(DATA_BRIDGE, None)
        config.async_deinitialize()
        raise
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: ConfigEntry[BridgeConfig]
) -> bool:
    """Stop serving fulfillment while the configuration is being reloaded."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    hass.data.pop(DATA_BRIDGE, None)
    entry.runtime_data.async_deinitialize()
    await entry.runtime_data.async_flush()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the credentials and linked users owned by this integration."""
    if credential_id := entry.data.get(CONF_CREDENTIAL_ID):
        await credentials_store(hass, credential_id).async_remove()
    await LinkedUsers(hass).async_remove()
