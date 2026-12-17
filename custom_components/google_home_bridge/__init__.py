"""Set up the Google Home integration."""

from http import HTTPStatus

from homeassistant.components.google_assistant.const import (
    CONF_ENTITY_CONFIG,
    CONF_EXPOSE,
    CONF_EXPOSE_BY_DEFAULT,
    CONF_EXPOSED_DOMAINS,
    CONF_PROJECT_ID,
    CONF_REPORT_STATE,
)
from homeassistant.components.google_assistant.const import (
    DATA_CONFIG as CORE_YAML_CONFIG,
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
    CONF_IMPORT_YAML_LINKS,
    CONF_INCLUDED_ENTITIES,
    CONF_ORIGINAL_PROJECT_ID,
    DOMAIN,
)
from .credentials import InvalidCredentials, async_load_credentials, credentials_store
from .http import DATA_BRIDGE, GoogleBridgeView

PLATFORMS = (Platform.BUTTON, Platform.SENSOR)


async def async_setup(hass: HomeAssistant, _config: ConfigType) -> bool:
    """Register fulfillment routes and the administrator-only sync action."""
    hass.http.register_view(
        GoogleBridgeView(serve_legacy_endpoint=CORE_YAML_CONFIG not in hass.data)
    )

    async def request_sync(_call: ServiceCall) -> None:
        if (config := hass.data.get(DATA_BRIDGE)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_loaded"
            )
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

    config = BridgeConfig(
        hass,
        {
            CONF_PROJECT_ID: entry.data[CONF_PROJECT_ID],
            CONF_EXPOSE_BY_DEFAULT: True,
            CONF_EXPOSED_DOMAINS: entry.options.get(CONF_EXPOSED_DOMAINS, []),
            CONF_REPORT_STATE: entry.options.get(CONF_REPORT_STATE, False),
            CONF_ENTITY_CONFIG: entity_config,
            **credentials,
        },
        original_project_id=entry.data.get(
            CONF_ORIGINAL_PROJECT_ID, entry.data[CONF_PROJECT_ID]
        ),
    )
    await config.async_initialize(
        import_yaml_links=entry.data.get(CONF_IMPORT_YAML_LINKS, True)
    )
    entry.runtime_data = config
    hass.data[DATA_BRIDGE] = config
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
