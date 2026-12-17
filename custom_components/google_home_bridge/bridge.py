"""Adapt Home Assistant's Google Home engine to UI-managed configuration."""

from datetime import datetime
from http import HTTPStatus
from time import time
from typing import Any

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.google_assistant.const import CONF_PROJECT_ID
from homeassistant.components.google_assistant.const import (
    DATA_CONFIG as CORE_YAML_CONFIG,
)
from homeassistant.components.google_assistant.helpers import AbstractConfig
from homeassistant.components.google_assistant.http import (
    GoogleConfig,
    GoogleConfigStore,
    async_get_users,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    GOOGLE_CLIENT_ID_PREFIX,
    SIGNAL_STATUS_UPDATED,
    ConnectionStatus,
)


class LinkedUsers(GoogleConfigStore):
    """Keep this integration's linking records separate from YAML Google Home."""

    _STORAGE_KEY = f"{DOMAIN}.linked_users"

    async def async_initialize_for_project(
        self, project_id: str, original_project_id: str
    ) -> None:
        """Keep link status scoped to the currently configured Google project."""
        await self.async_initialize()
        stored_project_id = self._data.get(CONF_PROJECT_ID)
        if stored_project_id == project_id:
            return
        if (stored_project_id or original_project_id) != project_id:
            self.agent_user_ids.clear()
            for key in ("sync_error", "last_google_sync", "yaml_links_migrated"):
                self._data.pop(key, None)
        self._data[CONF_PROJECT_ID] = project_id
        await self.async_flush()

    @property
    def last_google_sync(self) -> datetime | None:
        """Read the last successful Google discovery response time."""
        if timestamp := self._data.get("last_google_sync"):
            return dt_util.parse_datetime(timestamp)
        return None

    @property
    def sync_error(self) -> int | None:
        """Read the latest sync failure if one is still outstanding."""
        return self._data.get("sync_error")

    async def async_import_yaml_links(self, client_id: str) -> None:
        """Recover existing links with an active OAuth grant for this project."""
        if self._data.get("yaml_links_migrated") or self.last_google_sync is not None:
            return
        if not (agent_user_ids := await async_get_users(self._hass)):
            return

        now = time()
        for agent_user_id in agent_user_ids:
            user = await self._hass.auth.async_get_user(agent_user_id)
            if (
                user is not None
                and user.is_active
                and any(
                    token.client_id == client_id
                    and (token.expire_at is None or token.expire_at > now)
                    for token in user.refresh_tokens.values()
                )
            ):
                self.add_agent_user_id(agent_user_id)
        self._data["yaml_links_migrated"] = True
        await self.async_flush()

    @callback
    def async_update_sync_status(
        self, error: int | None, *, discovery: bool = False
    ) -> None:
        """Save the sync result with the existing link records."""
        if error == self.sync_error and not discovery:
            return
        self._data["sync_error"] = error
        if discovery:
            self._data["last_google_sync"] = dt_util.utcnow().isoformat()
        self._store.async_delay_save(lambda: self._data, 1.0)

    async def async_flush(self) -> None:
        """Persist any pending changes before reloading."""
        await self._store.async_save(self._data)

    async def async_remove(self) -> None:
        """Remove this integration's linking records."""
        await self._store.async_remove()


class BridgeConfig(GoogleConfig):
    """Use Core's device traits and HomeGraph client."""

    _store: LinkedUsers

    def __init__(
        self, hass: HomeAssistant, config: ConfigType, *, original_project_id: str
    ) -> None:
        """Describe the bridge service in the integration's device list."""
        super().__init__(hass, config)
        self._active = True
        self._original_project_id = original_project_id
        self.client_id = f"{GOOGLE_CLIENT_ID_PREFIX}{config[CONF_PROJECT_ID]}"
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, original_project_id)},
            name="Google Home",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_initialize(self, *, import_yaml_links: bool) -> None:
        """Start cloud fulfillment without registering Core's local webhooks."""
        self._store = LinkedUsers(self.hass)
        await self._store.async_initialize_for_project(
            self._config[CONF_PROJECT_ID], self._original_project_id
        )
        if import_yaml_links and CORE_YAML_CONFIG not in self.hass.data:
            await self._store.async_import_yaml_links(self.client_id)
        await AbstractConfig.async_initialize(self)
        self.async_update_report_state()

    @callback
    def async_deinitialize(self) -> None:
        """Stop state reporting and detach startup listeners."""
        self._active = False
        self.async_disable_report_state()
        super().async_deinitialize()

    async def async_flush(self) -> None:
        """Save linked users before a new runtime instance reads the store."""
        await self._store.async_flush()

    @property
    def last_google_sync(self) -> datetime | None:
        """Time of the last successful response to Google's device discovery."""
        return self._store.last_google_sync

    @property
    def sync_error(self) -> int | None:
        """Most recent unresolved Google sync error."""
        return self._store.sync_error

    @property
    def connection_status(self) -> ConnectionStatus:
        """Show a sync failure, a known link, or that Google still needs linking."""
        if self.sync_error is not None:
            return ConnectionStatus.SYNC_FAILED
        if self.async_get_agent_users():
            return ConnectionStatus.LINKED
        return ConnectionStatus.WAITING_FOR_LINK

    def should_expose(self, entity_id: str) -> bool:
        """Keep the bridge's controls and diagnostics out of device discovery."""
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is not None and entry.platform == DOMAIN:
            return False
        return super().should_expose(entity_id)

    async def async_sync_entities_all(self) -> int:
        """Record the outcome of manual and automatic HomeGraph sync requests."""
        had_link = bool(self.async_get_agent_users())
        status = await super().async_sync_entities_all()
        if had_link and self._active:
            self._store.async_update_sync_status(
                status if status >= HTTPStatus.BAD_REQUEST else None
            )
            async_dispatcher_send(self.hass, SIGNAL_STATUS_UPDATED)
        return status

    @callback
    def async_record_google_sync(self) -> None:
        """Record a completed discovery response to Google's SYNC intent."""
        if self._active:
            self._store.async_update_sync_status(None, discovery=True)
            async_dispatcher_send(self.hass, SIGNAL_STATUS_UPDATED)

    async def async_connect_agent_user(self, agent_user_id: str) -> None:
        """Record discoveries for the active project instance."""
        if self._active:
            await super().async_connect_agent_user(agent_user_id)

    async def async_disconnect_agent_user(self, agent_user_id: str) -> None:
        """Refresh status when a Google link is removed or rejected by HomeGraph."""
        if not self._active:
            return
        await super().async_disconnect_agent_user(agent_user_id)
        if not self.async_get_agent_users():
            self._store.async_update_sync_status(None)
        async_dispatcher_send(self.hass, SIGNAL_STATUS_UPDATED)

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
