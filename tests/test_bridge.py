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
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

DOMAIN = "google_home_bridge"
PROJECT = "bridge-test"
ORIGIN = "https://example.com"
GOOGLE_CLIENT = f"https://oauth-redirect.googleusercontent.com/r/{PROJECT}"
PATH = "/api/google_home"
PREVIOUS_PATH = "/api/google_home_bridge"
LEGACY_PATH = "/api/google_assistant"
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
        self.new_hass()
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

    def new_hass(self) -> None:
        self.hass = HomeAssistant(str(self.config_dir))
        loader.async_setup(self.hass)
        self.hass.config.skip_pip = True
        self.addAsyncCleanup(self.hass.async_stop, force=True)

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

    async def configure(self) -> dict:
        manager = self.hass.config_entries.flow
        result = await manager.async_init(DOMAIN, context={"source": "user"})
        self.assertEqual(result["step_id"], "user")
        self.assertEqual(
            set(result["data_schema"].schema), {"project_id", "external_url"}
        )
        return await manager.async_configure(
            result["flow_id"], {"project_id": PROJECT, "external_url": ORIGIN}
        )

    async def finish_setup(self, options: dict | None = None) -> dict:
        result = await self.configure()
        manager = self.hass.config_entries.flow
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["step_id"], "credentials")
        result = await manager.async_configure(
            result["flow_id"], {"service_account_json": json.dumps(self.key)}
        )
        self.assertEqual(result["step_id"], "exposure")
        result = await manager.async_configure(result["flow_id"], options or {})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        return result["result"]

    async def test_fresh_setup_and_http_permissions(self) -> None:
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
        result = await self.configure()
        self.assertEqual(result.get("step_id"), "link", result.get("reason"))
        manager = self.hass.config_entries.flow
        self.assertEqual(result["description_placeholders"]["client_id"], GOOGLE_CLIENT)
        self.assertEqual(
            result["description_placeholders"]["fulfillment_url"], ORIGIN + PATH
        )
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["step_id"], "credentials")
        result = await manager.async_configure(
            result["flow_id"], {"service_account_json": json.dumps(self.key)}
        )
        self.assertEqual(result["step_id"], "exposure")
        self.assertEqual(
            result["data_schema"]({}),
            {
                "exposed_domains": [],
                "included_entities": [],
                "excluded_entities": [],
                "report_state": False,
            },
        )
        result = await manager.async_configure(
            result["flow_id"],
            {
                "exposed_domains": ["light"],
                "included_entities": [SWITCH],
                "excluded_entities": [BLOCKED],
            },
        )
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
        previous_response = await client.post(PREVIOUS_PATH, json=sync, headers=headers)
        self.assertEqual(previous_response.status, 200)
        previous_devices = (await previous_response.json())["payload"]["devices"]
        self.assertEqual({device["id"] for device in previous_devices}, set(devices))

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

    async def test_linking_details_before_pasted_credentials(self) -> None:
        await self.start_core()
        result = await self.configure()
        manager = self.hass.config_entries.flow
        self.assertEqual(result["step_id"], "link")
        self.assertEqual(result["description_placeholders"]["client_id"], GOOGLE_CLIENT)
        client_secret = result["description_placeholders"]["client_secret"]
        self.assertRegex(client_secret, r"^[a-zA-Z0-9]{32}$")
        self.assertEqual(
            result["description_placeholders"]["authorize_url"], ORIGIN + "/auth/authorize"
        )
        self.assertEqual(
            result["description_placeholders"]["token_url"], ORIGIN + "/auth/token"
        )

        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["step_id"], "credentials")
        result = await manager.async_configure(
            result["flow_id"], {"service_account_json": "invalid JSON"}
        )
        self.assertEqual(result["errors"]["base"], "invalid_service_account")
        result = await manager.async_configure(
            result["flow_id"], {"service_account_json": json.dumps(self.key)}
        )
        self.assertEqual(result["step_id"], "exposure")
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        entry = result["result"]
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertNotIn("client_secret", entry.data)

        result = await manager.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await manager.async_configure(
            result["flow_id"],
            {"project_id": PROJECT, "external_url": ORIGIN, "credential_source": "keep"},
        )
        self.assertEqual(result["step_id"], "link")
        self.assertNotEqual(
            result["description_placeholders"]["client_secret"], client_secret
        )

    async def test_reconfigure_resolves_secrets_yaml_without_copying_key(self) -> None:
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

        entry = await self.finish_setup()
        manager = self.hass.config_entries.flow
        result = await manager.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        result = await manager.async_configure(
            result["flow_id"],
            {
                "project_id": PROJECT,
                "external_url": ORIGIN,
                "credential_source": "secrets_yaml",
            },
        )
        self.assertEqual(result["step_id"], "link")
        result = await manager.async_configure(result["flow_id"], {})
        self.assertEqual(result["step_id"], "credentials")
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
        self.assertEqual(result["reason"], "reconfigure_successful")
        await self.hass.async_block_till_done()
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.data["secret_name"], "bridge_key")
        self.assertIs(entry.data["import_yaml_links"], False)
        self.assertFalse(
            list((self.config_dir / ".storage").glob(f"{DOMAIN}.credentials.*"))
        )
        repair = await manager.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        repair = await manager.async_configure(
            repair["flow_id"],
            {
                "project_id": "another-project",
                "external_url": ORIGIN,
                "credential_source": "keep",
            },
        )
        self.assertEqual(repair["errors"]["base"], "project_mismatch")
        self.assertEqual(entry.data["project_id"], PROJECT)

    async def test_connection_status_and_sync_button(self) -> None:
        client = await self.start_core()
        entry = await self.finish_setup()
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

    async def test_yaml_cutover_keeps_endpoint_and_existing_google_link(self) -> None:
        client = await self.start_core(
            {
                "project_id": PROJECT,
                "service_account": self.key,
                "report_state": False,
                "exposed_domains": ["cover", "switch", "climate", "light"],
                "entity_config": {BLOCKED: {"expose": False}},
            }
        )
        self.hass.states.async_set(LAMP, "off")
        self.hass.states.async_set(BLOCKED, "off")
        await self.hass.async_block_till_done()

        entry = await self.finish_setup(
            {"exposed_domains": ["light"], "excluded_entities": [BLOCKED]}
        )
        entry_id = entry.entry_id
        await client.start_server()

        user = await self.hass.auth.async_create_user("Existing Google Home user")
        token = await self.hass.auth.async_create_refresh_token(user, GOOGLE_CLIENT)
        headers = {
            "Authorization": f"Bearer {self.hass.auth.async_create_access_token(token)}"
        }
        sync = {"requestId": "before", "inputs": [{"intent": "action.devices.SYNC"}]}
        response = await client.post(LEGACY_PATH, json=sync, headers=headers)
        self.assertEqual(response.status, 200)
        previous = (await response.json())["payload"]
        agent_user = previous["agentUserId"]
        self.assertEqual([device["id"] for device in previous["devices"]], [LAMP])
        self.assertFalse(entry.runtime_data.async_get_agent_users())

        other_headers = await self.bearer(
            "https://oauth-redirect.googleusercontent.com/r/another-project"
        )
        response = await client.post(LEGACY_PATH, json=sync, headers=other_headers)
        self.assertEqual(response.status, 200)
        other_user = (await response.json())["payload"]["agentUserId"]

        # Cut over with the YAML block removed, the bridge entry and auth kept,
        # and no new SYNC from Google yet.
        await client.close()
        await self.hass.async_stop(force=True)
        self.new_hass()
        client = await self.start_core()
        await client.start_server()
        self.hass.states.async_set(LAMP, "off")
        self.hass.states.async_set(BLOCKED, "off")
        entry = self.hass.config_entries.async_get_known_entry(entry_id)
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertFalse(entry.runtime_data.async_get_agent_users())

        # Older entries have no setup flag and can still recover their existing links.
        self.hass.config_entries.async_update_entry(
            entry,
            data={
                key: value
                for key, value in entry.data.items()
                if key != "import_yaml_links"
            },
        )
        self.assertTrue(await self.hass.config_entries.async_reload(entry_id))

        query = {
            "requestId": "after",
            "inputs": [
                {
                    "intent": "action.devices.QUERY",
                    "payload": {"devices": [{"id": LAMP}, {"id": BLOCKED}]},
                }
            ],
        }
        response = await client.post(LEGACY_PATH, json=query, headers=headers)
        linked_users = entry.runtime_data.async_get_agent_users()
        self.assertEqual((response.status, set(linked_users)), (200, {agent_user}))
        self.assertNotIn(other_user, linked_users)
        states = (await response.json())["payload"]["devices"]
        self.assertEqual(states[BLOCKED], {"online": False})
        self.assertFalse(states[LAMP]["on"])
        self.assertEqual(
            (await client.post(LEGACY_PATH, json=query, headers=other_headers)).status,
            403,
        )

        refreshed = await client.post(
            "/auth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": token.token,
                "client_id": GOOGLE_CLIENT,
            },
        )
        self.assertEqual(refreshed.status, 200)
        access_token = (await refreshed.json())["access_token"]
        self.assertEqual(
            (
                await client.post(
                    PATH,
                    json=query,
                    headers={"Authorization": f"Bearer {access_token}"},
                )
            ).status,
            200,
        )
        with patch.object(
            type(entry.runtime_data),
            "_async_request_sync_devices",
            new_callable=AsyncMock,
            return_value=200,
        ) as request_sync:
            await self.hass.services.async_call(DOMAIN, "request_sync", blocking=True)
            request_sync.assert_awaited_once_with(agent_user)

        # Once migrated, an unlink stays unlinked even though the old native
        # Google Home store still contains the agent ID.
        disconnect = {
            "requestId": "unlink",
            "inputs": [{"intent": "action.devices.DISCONNECT"}],
        }
        response = await client.post(LEGACY_PATH, json=disconnect, headers=headers)
        self.assertEqual(response.status, 200)
        self.assertTrue(await self.hass.config_entries.async_reload(entry_id))
        self.assertFalse(entry.runtime_data.async_get_agent_users())

    async def test_reconfigure_corrects_project_and_keeps_exposure(self) -> None:
        client = await self.start_core()
        self.hass.states.async_set(LAMP, "off")
        self.hass.states.async_set(BLOCKED, "off")
        entry = await self.finish_setup(
            {"exposed_domains": ["light"], "excluded_entities": [BLOCKED]}
        )
        flows = self.hass.config_entries.flow
        stored_key = entry.data["credential_id"]
        devices = dr.async_get(self.hass)
        original_device_ids = [
            device.id
            for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
        ]
        self.assertEqual(len(original_device_ids), 1)
        await client.start_server()

        target_project = "bridge-corrected"
        target_client_id = (
            f"https://oauth-redirect.googleusercontent.com/r/{target_project}"
        )
        original_headers = await self.bearer()
        sync = {"requestId": "sync", "inputs": [{"intent": "action.devices.SYNC"}]}
        previous = await client.post(PATH, json=sync, headers=original_headers)
        self.assertEqual(previous.status, 200)
        previous_payload = (await previous.json())["payload"]
        self.assertEqual(
            [device["id"] for device in previous_payload["devices"]], [LAMP]
        )
        user = await self.hass.auth.async_get_user(previous_payload["agentUserId"])
        token = await self.hass.auth.async_create_refresh_token(user, target_client_id)
        access_token = self.hass.auth.async_create_access_token(token)
        corrected_headers = {"Authorization": f"Bearer {access_token}"}
        self.assertIsNotNone(entry.runtime_data.last_google_sync)
        self.assertEqual(
            (await client.post(PATH, json=sync, headers=corrected_headers)).status, 403
        )

        repair = await flows.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
        repair = await flows.async_configure(
            repair["flow_id"],
            {
                "project_id": target_project,
                "external_url": ORIGIN,
                "credential_source": "keep",
            },
        )
        self.assertEqual(repair["step_id"], "link", repair.get("errors"))
        self.assertEqual(
            repair["description_placeholders"]["client_id"], target_client_id
        )
        result = await flows.async_configure(repair["flow_id"], {})
        self.assertEqual(result["reason"], "reconfigure_successful")
        await self.hass.async_block_till_done()
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.data["project_id"], target_project)
        self.assertEqual(entry.data["credential_id"], stored_key)
        self.assertEqual(entry.options["excluded_entities"], [BLOCKED])
        self.assertEqual(
            [
                device.id
                for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
            ],
            original_device_ids,
        )
        self.assertFalse(entry.runtime_data.async_get_agent_users())
        self.assertIsNone(entry.runtime_data.last_google_sync)
        self.assertEqual(
            (await client.post(PATH, json=sync, headers=original_headers)).status, 403
        )

        current = await client.post(PATH, json=sync, headers=corrected_headers)
        self.assertEqual(current.status, 200)
        payload = (await current.json())["payload"]
        self.assertEqual([device["id"] for device in payload["devices"]], [LAMP])
        self.assertEqual(entry.runtime_data.connection_status, "linked")
