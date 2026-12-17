"""Display linking and device sync diagnostics in Home Assistant."""

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge import BridgeConfig
from .const import SIGNAL_STATUS_UPDATED, ConnectionStatus


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: ConfigEntry[BridgeConfig],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the connection and last Google sync sensors."""
    async_add_entities([ConnectionStatusSensor(entry), LastGoogleSyncSensor(entry)])


class BridgeDiagnosticSensor(SensorEntity):
    """A diagnostic sensor updated by the bridge's cloud activity."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry[BridgeConfig]) -> None:
        self._bridge = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_{self.translation_key}"
        self._attr_device_info = self._bridge.device_info

    async def async_added_to_hass(self) -> None:
        """Subscribe to changes from Google Home Bridge."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_STATUS_UPDATED, self.async_write_ha_state
            )
        )


class ConnectionStatusSensor(BridgeDiagnosticSensor):
    """Show whether Google has linked and whether its last sync failed."""

    _attr_translation_key = "connection_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(ConnectionStatus)

    @property
    def native_value(self) -> ConnectionStatus:
        """Return the bridge's current known connection status."""
        return self._bridge.connection_status

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Include a Google error code when the sync request failed."""
        if (status := self._bridge.sync_error) is not None:
            return {"sync_http_status": status}
        return None


class LastGoogleSyncSensor(BridgeDiagnosticSensor):
    """Show when the bridge last answered a Google request for the device list."""

    _attr_translation_key = "last_google_sync"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """Return the last successful device discovery response time."""
        return self._bridge.last_google_sync
