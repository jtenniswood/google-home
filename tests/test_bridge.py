"""Run the config and fulfillment flows against Home Assistant Core."""

import json
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from homeassistant import loader
from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.components.http.server import HomeAssistantHTTP
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er

DOMAIN = "google_home_bridge"
PROJECT = "bridge-test"
ORIGIN = "https://example.com"
GOOGLE_CLIENT = f"https://oauth-redirect.googleusercontent.com/r/{PROJECT}"
PATH = f"/api/{DOMAIN}"
CONFIG_DIR = Path(__file__).resolve().parents[1]
LAMP = "light.kitchen"
BLOCKED = "light.private"
SWITCH = "switch.hall"


class TestBridge(IsolatedAsyncioTestCase):
    """Verify migration and device-level access through the real HTTP endpoint."""

    async def asyncSetUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config_dir = Path(directory.name)
        shutil.copytree(
            CONFIG_DIR / "custom_components",
            self.config_dir / "custom_components",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        self.hass = HomeAssistant(directory.name)
        loader.async_setup(self.hass)
        self.hass.config.skip_pip = True
        self.addAsyncCleanup(self.hass.async_stop, force=True)
        self.key = {
            "type": "service_account",
            "project_id": PROJECT,
            "client_email": f"test@{PROJECT}.iam.gserviceaccount.com",
            "private_key": rsa.generate_private_key(
                public_exponent=65537, key_size=2048
            )
            .private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            .decode(),
        }

    async def start_core(self, yaml_config=None) -> TestClient:
        config = {"http": {}}
        if yaml_config is not None:
            config["google_assistant"] = yaml_config
        # TestServer provides an ephemeral localhost listener for Home Assistant's app.
        with patch.object(HomeAssistantHTTP, "async_bind", new_callable=AsyncMock):
            self.assertIs(await async_from_config_dict(config, self.hass), self.hass)
        client = TestClient(TestServer(self.hass.http.app))
        self.addAsyncCleanup(client.close)
        return client

    async def bearer(self, client_id: str = GOOGLE_CLIENT) -> dict[str, str]:
        user = await self.hass.auth.async_create_user("Tester")
        token = await self.hass.auth.async_create_refresh_token(user, client_id)
        return {
            "Authorization": f"Bearer {self.hass.auth.async_create_access_token(token)}"
        }

    async def configure(self, source: str, project_id: str | None = PROJECT) -> dict:
        manager = self.hass.config_entries.flow
        result = await manager.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual(result["step_id"], "user")
        inputs = {"external_url": ORIGIN, "credential_source": source}
        if project_id is not None:
            inputs["project_id"] = project_id
        return await manager.async_configure(result["flow_id"], inputs)

    async def test_migration_and_http_permissions(self) -> None:
        client = await self.start_core(
            {
                "project_id": PROJECT,
                "service_account": {**self.key, "project_id": "legacy-key-project"},
                "exposed_domains": ["light"],
                "entity_config": {
                    LAMP: {"name": "Kitchen lamp", "aliases": ["Kitchen"]},
                    BLOCKED: {"expose": False},
                    SWITCH: {"expose": True},
                },
            }
        )
        for entity_id in (LAMP, BLOCKED, SWITCH):
            self.hass.states.async_set(entity_id, "off")

        called = []

        async def turn_on(call: ServiceCall) -> None:
            called.append(call.data["entity_id"])

        self.hass.services.async_register("light", "turn_on", turn_on)
        result = await self.configure("existing_yaml", project_id=None)
        self.assertEqual(result.get("step_id"), "exposure", result.get("reason"))
        self.assertEqual(result["data_schema"]({})["excluded_entities"], [BLOCKED])
        manager = self.hass.config_entries.flow
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["description_placeholders"]["client_id"], GOOGLE_CLIENT)
        self.assertEqual(
            result["description_placeholders"]["fulfillment_url"], ORIGIN + PATH
        )
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        entry = result["result"]
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.data["project_id"], PROJECT)
        self.assertNotIn("private_key", json.dumps(dict(entry.data)))
        credential_file = (
            self.config_dir
            / ".storage"
            / (f"{DOMAIN}.credentials.{entry.data['credential_id']}")
        )
        self.assertEqual(stat.S_IMODE(credential_file.stat().st_mode), 0o600)

        await client.start_server()
        headers = await self.bearer()
        wrong_headers = await self.bearer("https://wrong.example")
        sync = {"requestId": "test", "inputs": [{"intent": "action.devices.SYNC"}]}
        self.assertEqual((await client.post(PATH, json=sync)).status, 401)
        self.assertEqual(
            (await client.post(PATH, json=sync, headers=wrong_headers)).status, 403
        )
        response = await client.post(PATH, json=sync, headers=headers)
        self.assertEqual(response.status, 200)
        devices = {
            device["id"]: device
            for device in (await response.json())["payload"]["devices"]
        }
        self.assertEqual(set(devices), {LAMP, SWITCH})
        self.assertEqual(devices[LAMP]["name"]["name"], "Kitchen lamp")

        targets = [{"id": LAMP}, {"id": BLOCKED}, {"id": "unknown-id"}]
        response = await client.post(
            PATH,
            headers=headers,
            json={
                "requestId": "test",
                "inputs": [
                    {
                        "intent": "action.devices.QUERY",
                        "payload": {"devices": targets},
                    }
                ],
            },
        )
        states = (await response.json())["payload"]["devices"]
        self.assertEqual(states[BLOCKED], {"online": False})
        self.assertEqual(states["unknown-id"], {"online": False})
        self.assertFalse(states[LAMP]["on"])

        response = await client.post(
            PATH,
            headers=headers,
            json={
                "requestId": "test",
                "inputs": [
                    {
                        "intent": "action.devices.EXECUTE",
                        "payload": {
                            "commands": [
                                {
                                    "devices": targets,
                                    "execution": [
                                        {
                                            "command": "action.devices.commands.OnOff",
                                            "params": {"on": True},
                                        }
                                    ],
                                }
                            ]
                        },
                    }
                ],
            },
        )
        statuses = {
            item["ids"][0]: item["status"]
            for item in (await response.json())["payload"]["commands"]
        }
        self.assertEqual(
            statuses, {LAMP: "SUCCESS", BLOCKED: "ERROR", "unknown-id": "ERROR"}
        )
        self.assertEqual(called, [LAMP])

        options = self.hass.config_entries.options
        result = await options.async_init(entry.entry_id)
        with patch.object(
            type(entry.runtime_data),
            "async_sync_entities_all",
            new_callable=AsyncMock,
            return_value=204,
        ) as request_sync:
            result = await options.async_configure(
                result["flow_id"],
                {
                    "exposed_domains": ["light"],
                    "included_entities": [LAMP, SWITCH],
                    "excluded_entities": [LAMP, BLOCKED],
                    "report_state": False,
                },
            )
            self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
            await self.hass.async_block_till_done()
            self.assertFalse(entry.runtime_data.should_expose(LAMP))
            self.assertTrue(entry.runtime_data.should_expose(SWITCH))
            await self.hass.services.async_call(DOMAIN, "request_sync", blocking=True)
            request_sync.assert_awaited()

        result = await manager.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await manager.async_configure(
            result["flow_id"],
            {
                "project_id": PROJECT,
                "external_url": "https://new.example.com",
                "credential_source": "keep",
            },
        )
        self.assertEqual(result["step_id"], "link")
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(entry.data["external_url"], "https://new.example.com")
        self.assertTrue(credential_file.exists())

    async def test_secrets_yaml_is_resolved_without_copying_key(self) -> None:
        await self.start_core()
        secrets_file = self.config_dir / "secrets.yaml"
        secrets_file.write_text(
            json.dumps(
                {
                    "bridge_key": self.key,
                    "wrong_project": {**self.key, "project_id": "another-project"},
                }
            )
        )

        result = await self.configure("secrets_yaml")
        manager = self.hass.config_entries.flow
        result = await manager.async_configure(
            result["flow_id"], {"secret_name": "missing"}
        )
        self.assertEqual(result["errors"]["base"], "secret_unavailable")
        result = await manager.async_configure(
            result["flow_id"], {"secret_name": "wrong_project"}
        )
        self.assertEqual(result["errors"]["base"], "project_mismatch")
        result = await manager.async_configure(
            result["flow_id"], {"secret_name": "bridge_key"}
        )
        self.assertEqual(result["step_id"], "exposure")
        result = await manager.async_configure(result["flow_id"], {})
        result = await manager.async_configure(result["flow_id"], {})
        entry = result["result"]
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.data["secret_name"], "bridge_key")
        self.assertFalse(
            list((self.config_dir / ".storage").glob(f"{DOMAIN}.credentials.*"))
        )

    async def test_connection_status_and_sync_button(self) -> None:
        client = await self.start_core(
            {"project_id": PROJECT, "service_account": self.key}
        )
        flow = await self.configure("existing_yaml")
        manager = self.hass.config_entries.flow
        await manager.async_configure(flow["flow_id"], {})
        result = await manager.async_configure(flow["flow_id"], {})
        entry = result["result"]
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        await self.hass.async_block_till_done()

        registry = er.async_get(self.hass)
        button = registry.async_get_entity_id(
            "button", DOMAIN, f"{entry.entry_id}_sync_devices"
        )
        connection = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_connection_status"
        )
        last_sync = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_last_google_sync"
        )
        self.assertEqual(
            registry.async_get(button).device_id,
            registry.async_get(connection).device_id,
        )
        self.assertEqual(self.hass.states.get(connection).state, "waiting_for_link")
        self.assertEqual(self.hass.states.get(last_sync).state, STATE_UNKNOWN)

        async def press(context: Context | None = None) -> None:
            await self.hass.services.async_call(
                "button", "press", {"entity_id": button}, blocking=True, context=context
            )

        with self.assertRaises(ServiceValidationError) as raised:
            await press()
        self.assertEqual(raised.exception.translation_key, "not_linked")

        await client.start_server()
        headers = await self.bearer()
        sync = {"requestId": "discovery", "inputs": [{"intent": "action.devices.SYNC"}]}
        response = await client.post(PATH, json=sync, headers=headers)
        self.assertEqual(response.status, 200)
        await self.hass.async_block_till_done()
        timestamp = self.hass.states.get(last_sync).state
        self.assertNotEqual(timestamp, STATE_UNKNOWN)
        self.assertEqual(self.hass.states.get(connection).state, "linked")
        user = await self.hass.auth.async_create_user(
            "Normal user", group_ids=[GROUP_ID_USER]
        )

        with patch.object(
            type(entry.runtime_data),
            "_async_request_sync_devices",
            new_callable=AsyncMock,
            side_effect=[403, 200],
        ) as sync_request:
            with self.assertRaises(Unauthorized):
                await press(Context(user_id=user.id))
            sync_request.assert_not_called()

            with self.assertRaises(ServiceValidationError) as raised:
                await press()
            self.assertEqual(raised.exception.translation_key, "sync_failed")
            await self.hass.async_block_till_done()
            failure = self.hass.states.get(connection)
            self.assertEqual(failure.state, "sync_failed")
            self.assertEqual(failure.attributes["sync_http_status"], 403)

            await press()
            await self.hass.async_block_till_done()
            self.assertEqual(sync_request.await_count, 2)
            self.assertEqual(self.hass.states.get(connection).state, "linked")
            self.assertEqual(self.hass.states.get(last_sync).state, timestamp)

        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get(connection).state, "linked")
        self.assertEqual(self.hass.states.get(last_sync).state, timestamp)

        unlink = {
            "requestId": "unlink",
            "inputs": [{"intent": "action.devices.DISCONNECT"}],
        }
        self.assertEqual(
            (await client.post(PATH, json=unlink, headers=headers)).status, 200
        )
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get(connection).state, "waiting_for_link")
