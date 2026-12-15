# TV Hub

TV Hub brings Trakt Up Next, watchlists, streaming search, and Italian live TV into a remote-friendly interface for LG webOS. Its companion service manages local playback, cache retention, and subtitle preferences.

## Build and install on LG webOS

Install Python 3 and the LG webOS TV CLI, then run this from the checkout. The builder uses the bundled starter catalogue, app shortcuts, and artwork. It works before you configure a companion server. [LG webOS TV CLI installation](https://webostv.developer.lge.com/develop/tools/webos-tv-cli-installation)

```sh
python3 webos/build.py
```

By default the builder puts both IPKs in `dist/`. Use `--output` to choose another directory. If the LG CLI is installed outside your PATH, set `ARES_PACKAGE` to the path to `ares-package`.

### Rooted TVs over SSH

Use the TV’s existing root SSH connection. The `/dev/install` endpoint is the webOS package installer for sideloaded IPKs, including this SSH route. [webOS Homebrew manual installation](https://github.com/webosbrew/webos-homebrew-channel/blob/main/README.md#manual)

Replace `root@tv.example` with your SSH login or host alias and use the exact Home IPK filename printed by the build. Upload it to a temporary directory on the TV.

```sh
tv=root@tv.example
ipk=dist/io.github.ijaack.tvhub_1.2.20_all.ipk
remote_dir=$(ssh "$tv" 'mktemp -d /tmp/tvhub.XXXXXXXX') &&
  ssh "$tv" "cat > '$remote_dir/tvhub.ipk'" < "$ipk"
```

Once the upload succeeds, subscribe to installation progress.

```sh
ssh -t "$tv" "luna-send -i luna://com.webos.appInstallService/dev/install '{\"id\":\"io.github.ijaack.tvhub\",\"ipkUrl\":\"$remote_dir/tvhub.ipk\",\"subscribe\":true}'"
```

Wait until the installer reports `details.state` as `installed`. Press Ctrl+C to close the subscription if it stays open. Then remove the uploaded file and open **TV Hub** from LG Home.

```sh
ssh "$tv" "rm '$remote_dir/tvhub.ipk' && rmdir '$remote_dir'"
```

### Stock TVs with LG Developer Mode

Enable the Developer Mode app on the TV and register the TV with `ares-setup-device`. Substitute your device name for `my-tv` and use the exact Home IPK filename printed by the build. [LG Developer Mode setup](https://webostv.developer.lge.com/develop/getting-started/developer-mode-app)

```sh
ares-install -d my-tv dist/io.github.ijaack.tvhub_1.2.20_all.ipk
ares-launch -d my-tv io.github.ijaack.tvhub
```

### Use TV Hub

Open **Library** for the demo shelves or **Apps** for the starter shortcuts. The shortcuts open streaming apps already installed on the TV. App IDs and availability can vary by region and webOS version. To customize them, edit [the starter app list](webos/apps.json) and rebuild. Remove the app from LG Home, or use `ares-install -d my-tv --remove io.github.ijaack.tvhub` for a CLI-registered TV.

The second IPK, `io.github.ijaack.tvhub.corner`, is optional. Its Canale 5 overlay needs a configured LAN companion service and webOS support for an overlay window. Trakt Up Next, cross-service search, and cached playback also use the companion setup. Replacing the default launcher or intercepting the Home button requires a separate integration on rooted webOS.

The public packages use their own app IDs, so they can be installed alongside the household build. Each has separate app data. Existing feed-delivery scripts targeting the household app ID need separate configuration to deliver to this build.

## Run the backend tests

Use Python 3 and Pillow. The tests use fixtures and temporary files.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install Pillow
python -m unittest discover -s daily
```

## Configure a local installation

Use [the settings example](daily/settings.example.json) to create `daily/settings.local.json` in the same directory as the companion scripts. A running installation needs the file in its own script directory. Keep it private.

- Set `trakt_username` to the account that should pass OAuth verification. The optional Trakt browser fallback also needs `trakt_display_name`.
- Set `streaming_profile` and, where needed, `blocked_streaming_profile` if you use the optional browser reader.
- For an existing SSH feed installation, set `tv_ssh_target` to the user and hostname approved for feed delivery. Set `tv_ssh_host_key_alias` if the pinned key uses a different name.

## Before the first public release

1. Verify installation and launch on hardware via root SSH and LG Developer Mode.
2. Give users a setup path for their own Trakt authorization, cache directory, and optional source adapters. Review provider permissions before enabling or documenting any source adapter for public use. Keep cached media, account credentials, and household data private.
3. Review the full Git history for secrets and private data, then tag the verified revision in the public repository.

## License

TV Hub is licensed under the [MIT License](LICENSE). The launcher builds on [webOS Vibehack](https://github.com/iJaack/webos-vibehack). The [upstream MIT notice](LICENSES/webos-vibehack-MIT.txt) and the [Outfit font license](daily/app/fonts/OFL.txt) are included.
