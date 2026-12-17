"""Load service account credentials without placing keys in config entries."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from annotatedyaml import YAMLException
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from homeassistant.components.google_assistant.const import (
    CONF_CLIENT_EMAIL,
    CONF_PRIVATE_KEY,
    CONF_PROJECT_ID,
    CONF_SECURE_DEVICES_PIN,
    CONF_SERVICE_ACCOUNT,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.yaml import Secrets

from .const import (
    CONF_CREDENTIAL_ID,
    CONF_CREDENTIAL_SOURCE,
    CONF_SECRET_NAME,
    DOMAIN,
    SOURCE_SECRETS,
)


class InvalidCredentials(ValueError):
    """Credentials are missing or could not be validated."""


def normalize_credentials(
    raw: str | Mapping[str, Any],
    expected_project_id: str | None,
    pin: str | None = None,
) -> dict[str, Any]:
    """Keep only the service account fields Home Assistant needs."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as err:
            raise InvalidCredentials("invalid_service_account") from err

    if not isinstance(raw, Mapping):
        raise InvalidCredentials("invalid_service_account")

    if raw.get("type", "service_account") != "service_account":
        raise InvalidCredentials("invalid_service_account")
    if (
        expected_project_id is not None
        and raw.get(CONF_PROJECT_ID, expected_project_id) != expected_project_id
    ):
        raise InvalidCredentials("project_mismatch")

    email = raw.get(CONF_CLIENT_EMAIL)
    key = raw.get(CONF_PRIVATE_KEY)
    if (
        not isinstance(email, str)
        or not email.endswith(".gserviceaccount.com")
        or "@" not in email
        or not isinstance(key, str)
    ):
        raise InvalidCredentials("invalid_service_account")

    try:
        rsa_key = load_pem_private_key(key.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as err:
        raise InvalidCredentials("invalid_service_account") from err
    if not isinstance(rsa_key, RSAPrivateKey) or rsa_key.key_size < 2048:
        raise InvalidCredentials("invalid_service_account")

    credentials = {
        CONF_SERVICE_ACCOUNT: {CONF_CLIENT_EMAIL: email, CONF_PRIVATE_KEY: key}
    }
    pin = pin or raw.get(CONF_SECURE_DEVICES_PIN)
    if pin is not None:
        if not isinstance(pin, str) or not pin.isascii() or not pin.isdecimal():
            raise InvalidCredentials("invalid_pin")
        credentials[CONF_SECURE_DEVICES_PIN] = pin
    return credentials


def credentials_store(hass: HomeAssistant, credential_id: str) -> Store[dict[str, Any]]:
    """Use an owner-only, atomically written Home Assistant storage file."""
    path = f"{DOMAIN}.credentials.{credential_id}"
    return Store(hass, 1, path, private=True, atomic_writes=True)


def load_yaml_credentials(
    config_file: str, secret_name: str, project_id: str
) -> dict[str, Any]:
    """Resolve a key in Home Assistant's secrets.yaml."""
    try:
        value = Secrets(Path(config_file).parent).get(config_file, secret_name)
    except (YAMLException, OSError) as err:
        raise InvalidCredentials("secret_unavailable") from err
    return normalize_credentials(value, project_id)


async def async_load_credentials(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> dict[str, Any]:
    """Resolve the selected credential source."""
    if data[CONF_CREDENTIAL_SOURCE] == SOURCE_SECRETS:
        return await hass.async_add_executor_job(
            load_yaml_credentials,
            hass.config.path("configuration.yaml"),
            data[CONF_SECRET_NAME],
            data[CONF_PROJECT_ID],
        )

    if (
        credentials := await credentials_store(
            hass, data[CONF_CREDENTIAL_ID]
        ).async_load()
    ) is None:
        raise InvalidCredentials("secret_unavailable")
    return credentials


async def async_save_credentials(
    hass: HomeAssistant, credentials: dict[str, Any]
) -> str:
    """Write the replacement key before a config entry starts using it."""
    credential_id = uuid4().hex
    store = credentials_store(hass, credential_id)
    await store.async_save(credentials)
    # Store can log a write failure without raising. Verify the saved data.
    if await store.async_load() != credentials:
        raise InvalidCredentials("cannot_save_credentials")
    return credential_id
