"""A device sync control on the Google Home Bridge device page."""

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge import BridgeConfig
from .const import DOMAIN


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: ConfigEntry[BridgeConfig],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a button to the bridge's service device."""
    async_add_entities([SyncDevicesButton(entry)])


class SyncDevicesButton(ButtonEntity):
    """Request a device refresh from Google Home."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "sync_devices"
    _attr_icon = "mdi:sync"

    def __init__(self, entry: ConfigEntry[BridgeConfig]) -> None:
        self._attr_unique_id = f"{entry.entry_id}_sync_devices"
        self._attr_device_info = entry.runtime_data.device_info

    async def async_press(self) -> None:
        """Use the existing action and preserve its administrator check."""
        await self.hass.services.async_call(
            DOMAIN, "request_sync", blocking=True, context=self._context
        )
