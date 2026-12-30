# Couch Me If You Can

Couch Me If You Can is an independent home screen project for LG webOS. It brings Trakt Up Next, profile-specific Watchlists, streaming search, and Italian live TV into a remote-friendly interface. Its companion service manages local playback, cache retention, and subtitle preferences.

Download the latest webOS packages from [GitHub Releases](https://github.com/iJaack/couch-me-if-you-can/releases/latest). Read how the project came together in [English](https://jaack.me/tv-hub/) or [Italian](https://jaack.me/tv-hub-it/).

## What’s new in 2.5.0

Open **On the Mini** from a title on LG, iPhone or Mac to check its status, retry preparation or look for a 4K copy. The current playable copy stays available while the Mini checks for improvements.

- Request **Italian**, **English** or **Original language** subtitles separately from audio. When the original language is known, the label shows it.
- Review up to four upcoming aired episodes and confirm which missing episodes the Mini should prepare.
- Turn on ready alerts for a title. LG and Mac check while the app is running. On iPhone, background delivery depends on when iOS allows a refresh.

Update the [Mini service and companion](ios/README.md#update-an-adopted-mini) alongside the clients for these [title controls](docs/stream-selection/mini-actions.md). The public webOS packages use the starter configuration. Apple builds are distributed separately.

## Watch on iPhone

The [iPhone app and Mac mini companion](ios/README.md) support private streaming and offline downloads. Paired Apple devices can use [home playback](ios/HomePlayback.md) when configured on the Mini or use Tailscale. **Stream** reads the Mini copy. **Play** opens a verified iPhone download. See the [build instructions](ios/README.md#build-and-test) to run the SwiftUI app from source. TestFlight access is limited to internal testers.

## Build and install on LG webOS

Download both IPKs and `SHA256SUMS.txt` from the same GitHub release. On macOS, run `shasum -a 256 -c SHA256SUMS.txt` with both IPKs in the same directory.

To build from source, install Python 3 and the LG webOS TV CLI, then run this from the checkout. The builder uses the bundled starter catalogue, app shortcuts, and artwork. It works before you configure a companion server. [LG webOS TV CLI installation](https://webostv.developer.lge.com/develop/tools/webos-tv-cli-installation)

```sh
python3 webos/build.py
```

By default the builder puts both IPKs in `dist/`. Use `--output` to choose another directory. If the LG CLI is installed outside your PATH, set `ARES_PACKAGE` to the path to `ares-package`.

### Rooted TVs over SSH

Use the TV’s existing root SSH connection. The `/dev/install` endpoint is the webOS package installer for sideloaded IPKs, including this SSH route. [webOS Homebrew manual installation](https://github.com/webosbrew/webos-homebrew-channel/blob/main/README.md#manual)

Replace `root@tv.example` with your SSH login or host alias and use the Home IPK filename from your download or build. Upload it to a temporary directory on the TV.

```sh
tv=root@tv.example
ipk=dist/io.github.ijaack.tvhub_2.5.0_all.ipk
remote_dir=$(ssh "$tv" 'mktemp -d /tmp/tvhub.XXXXXXXX') &&
  ssh "$tv" "cat > '$remote_dir/tvhub.ipk'" < "$ipk"
```

Once the upload succeeds, subscribe to installation progress.

```sh
ssh -t "$tv" "luna-send -i luna://com.webos.appInstallService/dev/install '{\"id\":\"io.github.ijaack.tvhub\",\"ipkUrl\":\"$remote_dir/tvhub.ipk\",\"subscribe\":true}'"
```

Wait until the installer reports `details.state` as `installed`. Press Ctrl+C to close the subscription if it stays open. Then remove the uploaded file and open the app from LG Home. The current build is called **Couch Me If You Can**.

```sh
ssh "$tv" "rm '$remote_dir/tvhub.ipk' && rmdir '$remote_dir'"
```

### Stock TVs with LG Developer Mode

Enable the Developer Mode app on the TV and register the TV with `ares-setup-device`. Substitute your device name for `my-tv` and use the Home IPK filename from your download or build. [LG Developer Mode setup](https://webostv.developer.lge.com/develop/getting-started/developer-mode-app)

```sh
ares-install -d my-tv dist/io.github.ijaack.tvhub_2.5.0_all.ipk
ares-launch -d my-tv io.github.ijaack.tvhub
```

### Use the app

Open **Library** for the demo shelves or **Apps** for the starter shortcuts. The shortcuts open streaming apps already installed on the TV. App IDs and availability can vary by region and webOS version. To customize them, edit [the starter app list](webos/apps.json) and rebuild. Remove the app from LG Home, or use `ares-install -d my-tv --remove io.github.ijaack.tvhub` for a CLI-registered TV.

The second IPK, `io.github.ijaack.tvhub.corner`, is optional. Its Canale 5 overlay needs a configured LAN companion service and webOS support for an overlay window. Trakt Up Next, cross-service search, and cached playback also use the companion setup. Replacing the default launcher or intercepting the Home button requires a separate integration on rooted webOS.

The public packages use their own app IDs, so they can be installed alongside the household build. Each has separate app data. Existing feed-delivery scripts targeting the household app ID need separate configuration to deliver to this build.

## Watch across devices

The TV asks who's watching on a fresh wake. Jaack starts in Home and Alexa in Apps. Switch Profile changes viewer without a new pairing. The phone remembers the viewer after pairing. Each viewer has separate activity, resume positions, cache requests and Trakt linkage. Household members share a remote and pairing credentials. The picker is a preference, not an access PIN. The Library has a Watchlist, dated plays and personal ratings. Downloads stay on the phone. Select the saves to import on the phone or leave them there. Custom lists are outside this integration.

Start a cached movie or episode on one device and resume on another. An interrupted video keeps its position. An episode counts as watched in the last ten seconds of playback and a movie at its natural end. A manual mark adds one play. Removing a play targets just that date, even after a rewatch. A new play from any device also removes the cached copy from the Mini and the download from the iPhone at their next sync. In Details, choose a rating from 1 to 10 for the movie, series or individual episode.

During series playback the Mini prioritizes the next aired episode and can queue up to four more after it. After playback stops, a refresh can rebuild that queue from a recent local playback session. Prefetch stays behind Up Next and respects cache limits.

On an adopted Mini, [update the Mac app bundle](ios/README.md#update-an-adopted-mini) to update its bundled services together. For a standalone installation, update the cache worker, including `trakt_sync.py`, and the mobile companion together. Keep the existing private settings, pairing records and media cache. The worker stores pending changes and the last confirmed activity in `media-cache/activity-v1.json`. Back up this file alongside `state.json` before an upgrade. For room names in Resume, map known TV client addresses to short display names under `tv_rooms` in the private `settings.local.json`. Unmapped clients appear as TV. If a service goes offline, changes wait for the same account. Review any competing offline positions on the phone before replacing the one on the Mini. Keep pending work during rollback and never replay it against a different account.

### Household upgrade and rollback

1. Stop the worker and companion. Back up the private settings, sessions and cache metadata. Upgrade the worker, its generated Caddy configuration and the companion together before updating clients. Existing unscoped clients and the original files remain assigned to Jaack. The first run copies legacy metadata to `media-cache/before-profiles` and writes `profiles-v1.json` last. Alexa starts empty with separate `alexa-state.json` and `alexa-activity-v1.json`. Both viewers use the same physical files and share one 75 GB budget with a 30 GB free-space floor.
2. To link Alexa, set a distinct `alexa_trakt_username` in the private settings. From the worker directory run `python3 trakt_api.py connect alexa` with the Trakt client ID on standard input and approve the matching account. Leave `alexa-trakt-session.json` separate. Without a verified account, Alexa cannot sync to Trakt.
3. Before downgrading, stop both services and run the following from the worker directory. Replace the destination with a new private sibling on the same volume, outside all served folders.

```sh
python3 -c "from pathlib import Path; from cache_policy import snapshot_for_rollback; snapshot_for_rollback(Path('media-cache'), Path('household-rollback'))"
```

Check for `complete.json` before starting legacy services. The snapshot keeps current metadata and moves media outside Jaack's inventory out of reach of legacy file serving. Leave separate sessions and profile files intact. Keep the current Jaack files for the downgrade. Restoring the first-run backup would lose later writes. When upgrading again, reconcile any partial snapshot first and restore moved media only where the destination is absent.

### Streaming shelves

Set `streaming_services` as in the example settings to choose enabled services. Suggestions use the viewer's Trakt recommendations. Netflix Top 10 Movies and TV Shows preserve the original Italy rankings for each category’s latest available week, up to 14 days old. Cards retain small artwork when available. If a category has no chart for the selected service, Popular shows Trakt popularity filtered by Italian offers. New Releases needs an optional local `provider-additions-it.json` array of sourced Italian additions. Each entry needs `name`, `type` (movie or show), numeric `trakt` and `tmdb` IDs, a `provider` service code, `added` (YYYY-MM-DD) and a `source` reference. Only recent additions within 30 days with a matching Italian offer qualify. There is no automatic supplier for this file. Missing data leaves the shelf empty.

## Run the backend tests

Use Python 3 and Pillow. The tests use fixtures and temporary files.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install Pillow==11.3.0
python -B -m unittest discover -s daily
python -B -m unittest discover -s ios/Companion -p test_mobile.py
```

## Configure a local installation

Copy [the settings example](daily/settings.example.json) to `settings.local.json` in the worker’s data directory. This defaults to `daily/` in a source checkout. When `TVHUB_DATA` is set, use that directory instead. On an adopted Mini, keep the existing private file outside the signed app bundle.

- Set `trakt_username` to the account that should pass OAuth verification. The optional Trakt browser fallback also needs `trakt_display_name`.
- For an existing SSH feed installation, set `tv_ssh_target` to the user and hostname approved for feed delivery. Set `tv_ssh_host_key_alias` if the pinned key uses a different name.

## Companion setup

A general-purpose companion setup guide for Trakt authorization, the cache directory, and optional source adapters is still in development.

On Apple silicon, the cache worker can verify subtitle timing against dialogue in the final MP4. Install MLX Whisper at `/opt/homebrew/bin/mlx_whisper` and set `LETTO_CAPTION_MODEL` in the worker's environment to the absolute path of a local Whisper model directory. With verification enabled, captions need enough matching dialogue at multiple points in the episode. The worker tries alternate captions when a candidate fails and keeps the video playable without captions if it cannot verify a match. Audio samples and transcripts are temporary and stay on the Mini.

## Rolling out the household launcher

Run each approved household install through the rollout wrapper. Use the root
SSH alias for the TV with its pinned host key and the `appinfo.json` extracted
from the verified `com.gathin.tvhome` candidate IPK. Pass the guarded installer
and its usual arguments after the manifest.

```sh
webos/rollout-household.sh my-household-tv candidate/appinfo.json ./guarded-install.sh --apply
```

The wrapper checks the feed receiver before the installer runs. After the
installer succeeds, it verifies the installed manifest and registers the
version in both receiver checks. It reports the receiver backup directory if
it made a change. The existing installer still verifies package contents and
handles app rollback. The receiver retains previously registered versions for
rollback. After rollout, use the Mini's normal feed publisher and verify the
TV's acknowledgment. If registration fails after a successful install, verify
the installed manifest and receiver before retrying with the guarded
installer's verification-only command.

## Publishing a release

GitHub Actions runs the backend and mobile companion tests, checks JavaScript syntax, and builds the two public IPKs on pull requests and pushes to `main`. To publish an approved build, set the version in `daily/app/appinfo.json` and tag the tested commit with the matching version, such as `v2.5.0`. The tag workflow verifies the version, rebuilds the public Home and Corner IPKs, and publishes them with `SHA256SUMS.txt` as the latest GitHub release. Household TV rollout, the Mac app, and the internal TestFlight build follow separate procedures.

## License

TV Hub is licensed under the [MIT License](LICENSE). The launcher builds on [webOS Vibehack](https://github.com/iJaack/webos-vibehack). The [upstream MIT notice](LICENSES/webos-vibehack-MIT.txt) and the [Outfit font license](daily/app/fonts/OFL.txt) are included.
