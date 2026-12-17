"""Adapt Home Assistant's Google Home engine to UI-managed configuration."""

from http import HTTPStatus
from typing import Any

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.google_assistant.helpers import AbstractConfig
from homeassistant.components.google_assistant.http import (
    GoogleConfig,
    GoogleConfigStore,
)
from homeassistant.core import callback

from .const import DOMAIN


class LinkedUsers(GoogleConfigStore):
    """Keep this integration's linking records separate from YAML Google Home."""

    _STORAGE_KEY = f"{DOMAIN}.linked_users"

    async def async_flush(self) -> None:
        """Persist any pending changes before reloading."""
        await self._store.async_save(self._data)

    async def async_remove(self) -> None:
        """Remove this integration's linking records."""
        await self._store.async_remove()


class BridgeConfig(GoogleConfig):
    """Use Core's device traits and HomeGraph client."""

    _store: LinkedUsers

    async def async_initialize(self) -> None:
        """Start cloud fulfillment without registering Core's local webhooks."""
        self._store = LinkedUsers(self.hass)
        await self._store.async_initialize()
        await AbstractConfig.async_initialize(self)
        self.async_update_report_state()

    @callback
    def async_deinitialize(self) -> None:
        """Stop state reporting and detach startup listeners."""
        self.async_disable_report_state()
        super().async_deinitialize()

    async def async_flush(self) -> None:
        """Save linked users before a new runtime instance reads the store."""
        await self._store.async_flush()

    async def async_report_state(
        self, message: dict[str, Any], agent_user_id: str, event_id: str | None = None
    ) -> HTTPStatus:
        """Respect the linked user's Home Assistant read permissions."""
        user = await self.hass.auth.async_get_user(agent_user_id)
        if user is None or not user.is_active:
            return HTTPStatus.NO_CONTENT

        devices = {
            kind: {
                entity_id: value
                for entity_id, value in entities.items()
                if self.should_expose(entity_id)
                and user.permissions.check_entity(entity_id, POLICY_READ)
            }
            for kind, entities in message["devices"].items()
        }
        if not any(devices.values()):
            return HTTPStatus.NO_CONTENT
        return await super().async_report_state(
            {"devices": devices}, agent_user_id, event_id
        )
