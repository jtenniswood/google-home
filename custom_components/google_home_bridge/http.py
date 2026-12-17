"""Authenticated Google Home fulfillment using Home Assistant OAuth."""

from collections.abc import Callable
from typing import Any

from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components.google_assistant.const import (
    ERR_DEVICE_OFFLINE,
    GOOGLE_ASSISTANT_API_ENDPOINT,
    SOURCE_CLOUD,
)
from homeassistant.components.google_assistant.smart_home import async_handle_message
from homeassistant.components.http import (
    KEY_HASS,
    KEY_HASS_REFRESH_TOKEN_ID,
    KEY_HASS_USER,
    HomeAssistantView,
)
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.util.hass_dict import HassKey

from .bridge import BridgeConfig
from .const import DOMAIN, FULFILLMENT_PATH, PREVIOUS_FULFILLMENT_PATH

DATA_BRIDGE: HassKey[BridgeConfig] = HassKey(DOMAIN)


def filter_targets(
    request: dict[str, Any], allowed: Callable[[str, str], bool]
) -> list[str]:
    """Remove unexposed or unauthorized targets before dispatching to Core."""
    if request["intent"] not in ("action.devices.QUERY", "action.devices.EXECUTE"):
        return []

    payload = request.get("payload")
    if not isinstance(payload, dict):
        raise web.HTTPBadRequest
    is_query = request["intent"] == "action.devices.QUERY"
    targets = [payload] if is_query else payload.get("commands")
    if not isinstance(targets, list):
        raise web.HTTPBadRequest

    withheld: list[str] = []
    for target in targets:
        if not isinstance(target, dict) or not isinstance(target.get("devices"), list):
            raise web.HTTPBadRequest
        accepted = []
        for device in target["devices"]:
            if not isinstance(device, dict) or not isinstance(
                entity_id := device.get(CONF_ID), str
            ):
                raise web.HTTPBadRequest
            if allowed(entity_id, POLICY_READ if is_query else POLICY_CONTROL):
                accepted.append(device)
            else:
                withheld.append(entity_id)
        target["devices"] = accepted
    return list(dict.fromkeys(withheld))


class GoogleBridgeView(HomeAssistantView):
    """Accept requests authenticated for the configured Google project."""

    url = FULFILLMENT_PATH
    name = f"api:{DOMAIN}"
    requires_auth = True

    def __init__(self, *, serve_legacy_endpoint: bool) -> None:
        """Keep both previously supported fulfillment URLs available."""
        self.extra_urls = [PREVIOUS_FULFILLMENT_PATH]
        if serve_legacy_endpoint:
            self.extra_urls.append(GOOGLE_ASSISTANT_API_ENDPOINT)

    async def post(self, request: web.Request) -> web.Response:
        """Dispatch Google intents to Core, honoring the bridge's exposure policy."""
        hass: HomeAssistant = request.app[KEY_HASS]
        if (config := hass.data.get(DATA_BRIDGE)) is None:
            raise web.HTTPServiceUnavailable
        token_id = request.get(KEY_HASS_REFRESH_TOKEN_ID)
        token = hass.auth.async_get_refresh_token(token_id) if token_id else None
        if token is None or token.client_id != config.client_id:
            raise web.HTTPForbidden
        user = request[KEY_HASS_USER]

        try:
            message = await request.json()
        except ValueError as err:
            raise web.HTTPBadRequest from err
        if (
            not isinstance(message, dict)
            or not isinstance(message.get("requestId"), str)
            or not isinstance(inputs := message.get("inputs"), list)
            or len(inputs) != 1
            or not isinstance(intent := inputs[0], dict)
            or intent.get("intent")
            not in (
                "action.devices.SYNC",
                "action.devices.QUERY",
                "action.devices.EXECUTE",
                "action.devices.DISCONNECT",
            )
        ):
            raise web.HTTPBadRequest

        def allowed(entity_id: str, policy: str) -> bool:
            return (
                valid_entity_id(entity_id)
                and config.should_expose(entity_id)
                and user.permissions.check_entity(entity_id, policy)
            )

        withheld = filter_targets(intent, allowed)
        response = await async_handle_message(
            hass, config, user.id, user.id, message, SOURCE_CLOUD
        )
        if response is not None:
            payload = response["payload"]
            match intent["intent"]:
                case "action.devices.SYNC" if "devices" in payload:
                    payload["devices"] = [
                        device
                        for device in payload["devices"]
                        if allowed(device["id"], POLICY_READ)
                    ]
                    config.async_record_google_sync()
                case "action.devices.QUERY" if "devices" in payload:
                    payload["devices"].update(
                        (entity_id, {"online": False}) for entity_id in withheld
                    )
                case "action.devices.EXECUTE" if "commands" in payload:
                    payload["commands"].extend(
                        {
                            "ids": [entity_id],
                            "status": "ERROR",
                            "errorCode": ERR_DEVICE_OFFLINE,
                        }
                        for entity_id in withheld
                    )
        return self.json(response)
