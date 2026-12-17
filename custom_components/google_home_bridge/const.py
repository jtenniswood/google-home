"""Constants for Google Home."""

from enum import StrEnum

from homeassistant.components.google_assistant.const import (
    DEFAULT_EXPOSED_DOMAINS,
    DOMAIN_TO_GOOGLE_TYPES,
)

DOMAIN = "google_home_bridge"
FULFILLMENT_PATH = "/api/google_home"
PREVIOUS_FULFILLMENT_PATH = "/api/google_home_bridge"
GOOGLE_CLIENT_ID_PREFIX = "https://oauth-redirect.googleusercontent.com/r/"

CONF_EXTERNAL_URL = "external_url"
CONF_CREDENTIAL_ID = "credential_id"
CONF_CREDENTIAL_SOURCE = "credential_source"
CONF_SECRET_NAME = "secret_name"
CONF_SERVICE_ACCOUNT_JSON = "service_account_json"
CONF_INCLUDED_ENTITIES = "included_entities"
CONF_ORIGINAL_PROJECT_ID = "original_project_id"
CONF_IMPORT_YAML_LINKS = "import_yaml_links"
CONF_EXCLUDED_ENTITIES = "excluded_entities"

SOURCE_KEEP = "keep"
SOURCE_PASTE = "paste"
SOURCE_SECRETS = "secrets_yaml"

SUPPORTED_DOMAINS = sorted(set(DOMAIN_TO_GOOGLE_TYPES) | set(DEFAULT_EXPOSED_DOMAINS))

SIGNAL_STATUS_UPDATED = f"{DOMAIN}_status_updated"


class ConnectionStatus(StrEnum):
    """Visible connection states for the bridge."""

    WAITING_FOR_LINK = "waiting_for_link"
    LINKED = "linked"
    SYNC_FAILED = "sync_failed"
