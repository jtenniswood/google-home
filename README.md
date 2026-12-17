<img src="custom_components/google_home_bridge/brand/icon.png" alt="Google Home logo" width="112" height="112">

# Google Home

Connect Home Assistant to Google Assistant through your own Google Cloud project. Set up account linking from Home Assistant and choose what Google Home can see and control using Home Assistant's entity pickers.

<!-- ha-marketplace:exclude-start -->

## Install in Home Assistant

Requires Home Assistant **2026.12.2** or later.

[![Open Google Home in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=jtenniswood&repository=google-home&category=integration)

1. Open the Marketplace link above. Connect GitHub if prompted, then add **Google Home**.
2. Select **Install** and confirm. If Home Assistant asks you to restart, follow the prompt.
3. When the setup wizard opens, follow [Connect Google Home](#connect-google-home) below.

You can also open **Settings → Marketplace → Add from link** in Home Assistant and enter `jtenniswood/google-home`.

<details>
<summary>Manual installation</summary>

Download and extract the **Source code (zip)** from the [latest release](https://github.com/jtenniswood/google-home/releases/latest). Copy the `custom_components/google_home_bridge` folder into your Home Assistant configuration's `custom_components` folder and restart Home Assistant.

</details>

<!-- ha-marketplace:exclude-end -->

## Connect Google Home

1. Make sure Google can reach your public Home Assistant HTTPS address. Create or reuse a **Cloud-to-Cloud** integration in the [Google Home Developer Console](https://console.home.google.com/).
2. Enable the **HomeGraph API** in the same Google Cloud project. Create a service account and download a JSON key. Follow the project and service account steps in the [Home Assistant manual Google Home guide](https://www.home-assistant.io/integrations/google_assistant/#manual-setup-if-you-dont-have-home-assistant-link).
3. If the setup wizard is closed, use [Open Google Home setup](https://my.home-assistant.io/redirect/config_flow_start/?domain=google_home_bridge) to open this integration. Enter the project ID and public HTTPS address, then choose how to provide your credentials.
4. Choose the entity types to expose, such as **Covers and blinds**, **Switches**, **Climate devices**, and **Lights**. Add exceptions under **Never expose**. Use **Always expose** to add individual entities from other categories. Exclusions take priority. New setups start with empty selections.
5. Copy the OAuth client ID, authorization URL, token URL, and cloud fulfillment URL shown in Home Assistant into the Google Console. Add the scopes `email` and `name`, set an alphanumeric client secret in Google's console, and leave HTTP Basic authentication off. Save the project and enable testing, then finish the Home Assistant form.
6. In the Google Home app, go to **Works with Google Home**, choose your test integration, and sign in to Home Assistant. Google manages the test integration and Home Assistant manages your sign-in.

### Setup screenshots

This example shows the wizard importing an existing Google Home YAML setup.

**Project and credentials**

![Home Assistant setup showing the demo Google Cloud project, public URL, and the option to import an existing YAML setup](docs/setup/setup-project.png)

**Device exposure**

![Home Assistant setup showing climate devices, covers, lights, and switches selected, with the Workbench switch excluded](docs/setup/setup-exposure.png)

**Google account linking**

![Home Assistant setup showing the example OAuth client ID, authorization URL, token URL, and cloud fulfillment URL](docs/setup/setup-google-linking.png)

## Switch from Google Home YAML

Keep your existing `google_assistant:` configuration in place while setting up the bridge. Choose **Import the current Google Home YAML setup** to use the project ID from your existing configuration. If Home Assistant has loaded your YAML, the form copies the service account, state reporting setting, exposed categories, and individual exclusions. It also preserves custom names, aliases, and room hints.

Review the entity selections and finish the wizard. Keep the same Google project and Home Assistant address. You can leave the cloud fulfillment URL ending in `/api/google_assistant`. If you've already switched it to `/api/google_home_bridge`, that URL also works.

Remove the old `google_assistant:` block and restart Home Assistant. The bridge picks up the original URL and any active account link for the same project. Open the bridge's device page and check **Connection status**, then press **Sync devices** to refresh the device list. If the status shows **Waiting for Google Home to link**, link the integration from the Google Home app. [Step-by-step YAML migration guide](https://github.com/jtenniswood/google-home/wiki/Manage-and-troubleshoot#migrate-an-existing-yaml-setup)

If you need to roll back, restore the YAML and set the Google fulfillment URL back to `/api/google_assistant`.

## Check the connection and sync devices

Under **Settings → Devices & services → Google Home**, open its device page. **Connection status** shows whether Google Home has linked or whether a sync request failed. **Last Google device sync** records when Home Assistant last sent its device list in response to a Google request.

Press **Sync devices** to ask Google Home to refresh the list. It also runs as the `google_home_bridge.request_sync` action in **Developer tools → Actions** and in automations. Google accepting the request and Home Assistant answering its device-list request are separate events. The **Last Google device sync** time updates when the second step happens.

## Manage exposure and credentials

- **Change which devices Google can use** from **Settings → Devices & services → Google Home → Configure**. The bridge requests a sync for linked accounts when settings change.
- **Correct the Google Cloud project ID** under **Reconfigure**. Use the ID after `/r/` in the test integration's OAuth Client ID. Your device selections stay in place. After saving, check **Connection status** and reconnect the test integration in the Google Home app if it shows **Waiting for Google Home to link**.
- **Rotate credentials or change the public URL** from the integration's **Reconfigure** menu. If the URL changes, update Google's console with the new endpoints shown in the wizard.
- **Paste a JSON key** to save it in an owner-only Home Assistant storage file. The key and optional secure-device PIN stay out of the integration's config entry and are never shown again in setup.
- **Use `secrets.yaml`** to keep the key in Home Assistant's YAML secrets file. Add a named mapping like the one below, then select **Use an existing secrets.yaml key** and enter its name. You can also store the entire JSON as a YAML block string. The bridge reads the named entry when it loads. After updating the file, reload the integration.

```yaml
google_home_bridge:
  client_email: your-service-account@your-project.iam.gserviceaccount.com
  private_key: |
    -----BEGIN PRIVATE KEY-----
    ...
    -----END PRIVATE KEY-----
  secure_devices_pin: "1234"  # Optional
```

Both credential storage choices use files on your Home Assistant instance. Anyone with access to those files or unencrypted backups can read them.

The bridge supports cloud fulfillment and uses its own **Configure** screen for Google exposure. Home Assistant's global **Voice assistants → Expose** screen manages supported built-in voice assistants separately.

## Run the integration tests

In a Python 3.14 virtual environment, install the following versions and run the tests from the repository root.

```sh
pip install homeassistant==2026.12.2 aiohttp-cors==0.8.1 numpy==2.3.2 av==19.0.2 PyTurboJPEG==1.8.3
python -m unittest discover -s tests -v
```

The tests run against a temporary Home Assistant configuration and use generated credentials and a local HTTP listener.

## Releases

Changes merged to `main` are published as versioned GitHub releases. The Marketplace offers new versions under **Settings → Updates**. Each release increases the patch version and carries the same version in the Home Assistant manifest. To start a new minor or major version, set a higher version in the manifest before merging.
