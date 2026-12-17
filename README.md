# Google Home Bridge

Connect Home Assistant to Google Assistant through your own Google Cloud project. Set up account linking from Home Assistant and choose what Google Home can see and control using Home Assistant's entity pickers.

## Install

Requires Home Assistant **2026.12.2** or later.

- **HACS** — Open **Custom repositories**, add this repository as an **Integration**, and download **Google Home Bridge**. Restart Home Assistant.
- **Manual installation** — Copy `custom_components/google_home_bridge` into the `custom_components` directory of your Home Assistant configuration and restart.

## Connect Google Home

1. Make sure Google can reach your public Home Assistant HTTPS address. Create or reuse a **Cloud-to-Cloud** integration in the [Google Home Developer Console](https://console.home.google.com/).
2. Enable the **HomeGraph API** in the same Google Cloud project. Create a service account and download a JSON key. Follow the project and service account steps in the [Home Assistant manual Google Home guide](https://www.home-assistant.io/integrations/google_assistant/#manual-setup-if-you-dont-have-home-assistant-link).
3. In Home Assistant, go to **Settings → Devices & services → Add integration → Google Home Bridge**. Enter the project ID and public HTTPS address, then choose how to provide your credentials.
4. Choose the entity types to expose, such as **Covers and blinds**, **Switches**, **Climate devices**, and **Lights**. Add exceptions under **Never expose**. Use **Always expose** to add individual entities from other categories. Exclusions take priority. New setups start with empty selections.
5. Copy the OAuth client ID, authorization URL, token URL, and cloud fulfillment URL shown in Home Assistant into the Google Console. Add the scopes `email` and `name`, set an alphanumeric client secret in Google's console, and leave HTTP Basic authentication off. Save the project and enable testing, then finish the Home Assistant form.
6. In the Google Home app, go to **Works with Google Home**, choose your test integration, and sign in to Home Assistant. Google manages the test integration and Home Assistant manages your sign-in.

## Switch from Google Home YAML

Keep your existing `google_assistant:` configuration in place while setting up the bridge. Choose **Import the current Google Home YAML setup** to use the project ID from your existing configuration. If Home Assistant has loaded your YAML, the form copies the service account, state reporting setting, exposed categories, and individual exclusions. It also preserves custom names, aliases, and room hints.

Review the entity selections, then update the cloud fulfillment URL in your existing Google project to the URL shown in the wizard. Its path is `/api/google_home_bridge`. Ask Google to sync devices or relink the test integration in the Google Home app if needed. Once you confirm the bridge works, remove the old `google_assistant:` block and restart Home Assistant.

If you need to roll back, restore the YAML and set the Google fulfillment URL back to `/api/google_assistant`.

## Manage exposure and credentials

- **Change which devices Google can use** from **Settings → Devices & services → Google Home Bridge → Configure**. The bridge requests a sync for linked accounts when settings change. You can also run **Google Home Bridge: Sync devices with Google Home** in Home Assistant's **Developer tools → Actions**.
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

Changes merged to `main` are published as versioned GitHub releases. HACS lists the releases when you download or upgrade Google Home Bridge. Each release increases the patch version and carries the same version in the Home Assistant manifest. To start a new minor or major version, set a higher version in the manifest before merging.
