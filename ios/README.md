# TV Hub for iPhone, iPad and Mac

TV Hub shares Trakt activity with the TVs through the paired Mini. Stream compatible MP4 files, download a movie or episode to iPhone, or resume a title from another device. A Mini without the activity service still supports local saves and downloads.

On the Duo in tabletop mode, Home keeps the Tailscale button at the upper left beside the system status indicators. Tap it to check the connection. The title and playback controls stay above the hinge and the shelves or live guide stay below.

## Player

Tap the picture to show or hide controls. Double-tap the left or right side to move 10 seconds back or forward, even while paused. The center stays neutral. The same actions are available from the transport buttons and VoiceOver. On the Duo cover the lower controls use the full clear width. The top actions avoid the clock, and controls stay on one side of a fold.

Choose Picture in Picture to keep a stream or download playing while browsing. Automatic background entry depends on the system setting, active video and output. Restore from the floating window to return to the same player. Closing it saves progress. If PiP is unavailable, the player remains usable inline.

Open the ellipsis for audio, subtitles, AirPlay and the next playable episode. The app remembers available tracks per series. The native player handles embedded tracks. Separate Italian and English WebVTT subtitles from the Mini render in the foreground player and are copied with new downloads when available. They do not appear in the system PiP window.

## Additional Mini features

The app works with an earlier companion. Updating the mobile companion enables the live guide, release shelf, Italy provider lookup, separate subtitle files, and the Keep on Mini switch when the underlying data is available. The switch changes retention in the Mini cache. A new play releases the switch and removes the Mini copy. Turning it on for a movie you have already watched keeps it for a rewatch until its next play. Downloading and removing a local copy remain separate. Provider actions distinguish a title link from a service homepage. Cached availability can be stale.

With `extras.enabled` present, the guide reads the same `extras.json` schedule that the TV feed uses. The companion displays current programmes and leaves refreshes to the existing TV job. The guide works without a configured TV.

TV controls are optional. No targets are configured by default. To enable them, an operator can put a private `mobile-rooms.json` beside `daily.json` on the Mini. Use an existing webOS CLI configuration for that user. The example uses a fictitious alias. Supply the absolute path to the installed `ares-launch`, registered aliases, installed apps, valid ports and actual tuner channel IDs. Omit unsupported actions.

```json
{
  "launcher": "/absolute/path/to/ares-launch",
  "rooms": {
    "example": {
      "name": "Example TV",
      "apps": ["netflix", "apple"],
      "hdmi": [1],
      "channels": { "1": "TV_1" }
    }
  }
}
```

The user selects a room and action. The companion checks reachability before the phone asks for confirmation. A confirmation lasts 30 seconds, belongs to one paired client and can be used once. A successful response means the launcher accepted the request. It cannot verify the picture on the TV. Remove the configuration to withdraw all room actions.

## Watch YouTube subscriptions

Enable YouTube Data API v3 and create an OAuth client of type **TVs and Limited Input devices** for the household installation. Configure access for the intended Google test account before running the flow. Place `youtube-client.json` in the companion data directory (beside `daily.json` on the Mini) with the `client_id` and `client_secret` fields from that client. Keep permissions at `0600`. Add `youtube` to each supported room’s `apps` in `mobile-rooms.json`. This feature requires the updated mobile companion, cache server and clients.

On a paired iPhone, choose **Connection → YouTube** or **Connect YouTube** on Home. Choose **Continue with Google**, enter the displayed code on Google, and allow read-only access. Return to the app to finish. Home on the phone and TVs shows recent uploads from subscriptions. Select a video to open YouTube on the device or send it to a configured TV. Each TV’s **YouTube Home** button opens YouTube’s own Home.

The Mini stores the Google grant and recent video titles, channel names and IDs for the shelf. It refreshes the shelf periodically and hides expired feed data. No YouTube video is downloaded or added to viewing history. In YouTube settings, **Disconnect** removes the local grant and shelf data and requests revocation from Google. If revocation cannot reach Google, remove access in your Google Account. The [YouTube terms](https://www.youtube.com/t/terms) and [Google Privacy Policy](https://policies.google.com/privacy) apply.

## Watch with Trakt

Use the bookmark for the shared Watchlist. In Library, open History to remove a single dated play or Ratings to review a score. A series and an episode can have separate ratings. Once Trakt confirms a play from any device, the next sync removes the iPhone copy of that movie or episode. The app must be open and connected. A title that is playing stays until you close it. Download it again after watching to keep it for a rewatch until its next play.

Review existing iPhone saves before importing them. Only selected titles move to the Watchlist after confirmation. Playing offline keeps changes on the phone for the same account. If another device has a newer position, choose which one to resume when you reconnect. Keep the Mini's cache worker and the mobile companion up to date together.

## Watch on iPhone

- Choose **Stream** to watch the copy on the Mini. Leave Tailscale connected. A title with no playable source shows its availability.
- Choose **Download** to save this movie or episode. Keep the app open. On cellular or a restricted connection, check the size and wait for Wi-Fi or allow data for this transfer. That permission ends at cancellation, completion or a new app launch. Catalog requests, size checks and streaming can use mobile data separately.
- Tap the percentage to pause or cancel. An unapproved move from Wi-Fi to cellular stops the transfer. With no connection, reconnect to restart. After relaunch, resume explicitly. The Mini does not provide a stable file validator, so interrupted transfers restart from the beginning. A partial file cannot play.
- Once TV Hub has checked the size, video track and duration and saved a checksum, **Play** opens the iPhone copy even offline. **Library → Downloads** lists your copies. A missing Mini video leaves the phone copy playable. Without either copy, choose **View Downloads** to find something else.
- Choose **Downloaded → Remove from iPhone** to free space. This keeps your Mini copy and watch position. After a failed integrity check, repair the copy or explicitly choose to stream when connected. TV Hub never silently switches local playback to the network.
- If pairing expires, **Pair again** with the same Mini to keep your downloads. **Disconnect** removes the local library, downloads and pairing. Revoking a phone on the server prevents future server requests. It cannot remove videos that phone already holds offline.

## Pair an iPhone

1. If you belong to the internal TestFlight group, install **Couch Me If You Can** on iOS 26 or later. To build from source, see [Build and test](#build-and-test). On your Home Screen, look for the orange running sofa on purple labeled **TV Hub**. Duo posture support requires iOS 27.1 or later.
2. Connect Tailscale on the phone as the same user as the Mini to pair. Keep it connected for remote access. A paired device on the home network can use [home playback](HomePlayback.md) when the Mini is configured and Local Network access is allowed. Cellular playback uses mobile data.
3. On the Mac with the configured `mac-mini` SSH alias, open [pair.command](pair.command). In TV Hub, tap **Scan Mac QR**, allow the camera and point it at the Mac. Check the displayed Mini name and port against the Mac, then tap **Pair this device**. Nothing is sent to the Mini until you confirm.
4. If the camera is unavailable, choose **Enter manually** and enter the private address and 12-character code from the same window. For a terminal-only display, run `./pair.command --text`. Issuing another code replaces the old one. Each code works once and expires in ten minutes.
5. Choose a cached title and tap **Stream**. After downloading, tap **Play** to watch the iPhone copy. Tap the connection indicator to check the Mini or disconnect.

If the Mini cannot be found, check the Tailscale connection and DNS on the phone. For a timeout, check that the Mini is awake. Tap **Try again** while the code is valid. For an invalid or expired code, reopen the command and scan the new QR.

The credential stays in this device’s Keychain and expires after 180 days. The remote route uses a private HTTPS address ending in `.ts.net:10443` for shelves, search, leases and media. It can fetch artwork from MetaHub by IMDb ID and from Trakt’s media host. Artwork requests carry no pairing credentials.

## Companion on the Mini

The companion reads the existing Letto configuration and forwards selected operations to the local TV service. Tailscale Serve proxies the private mobile port to loopback port 19189. The mobile service checks the Serve user identity and a per-device pairing before returning private data. Keep the loopback binding for remote access and pairing. For paired devices at home, see [Home playback](HomePlayback.md). Keep Funnel off and preserve the household listener.

### Build the Mac app

From `ios/`, use the Xcode and XcodeGen setup in [Build and test](#build-and-test). Build the `TVHubMac` scheme for My Mac in Release configuration with the signing identity approved for the Mini. The build bundles the Python service scripts and the server LaunchAgent alongside the Mac app.

```sh
xcodegen generate
xcodebuild -project TVHub.xcodeproj -scheme TVHubMac -configuration Release -destination 'platform=macOS' -derivedDataPath build/mac build
codesign --verify --deep --strict 'build/mac/Build/Products/Release/Couch Me If You Can.app'
```

Stage the complete signed bundle before installing it on the Mini. The Apple version and build number come from [project.yml](project.yml). Build and install the Mac app separately from the public webOS IPKs.

### Adopt an existing Mini into the Mac app

The app registers one per-user LaunchAgent, `me.jaack.tvhub.server`. It runs the cache, companion, daily job, and configured feed copies and TV watchers from the app bundle. The old cache and pairing data stay under `~/Library/Application Support/Letto` and `TV Hub Mobile`. The app keeps its private configuration, interpreter, watcher keys, status and backups under `~/Library/Application Support/Couch Me If You Can`. Keep that directory private. The Mac pairing command reads the configured companion root and uses the bundled script after adoption.

**Prerequisites.** Use the Mini owner’s logged-in session on macOS 26 or later. Stage the signed Mac app separately from the installed copy. Keep the standalone cache, daily and companion agents installed and loaded. Wait until playback and transfers are idle. Back up household data separately. The migration backup covers code and configuration, and does not snapshot media or later database writes.

**Runtime dependencies.** Keep Homebrew Python 3.14 and Pillow available. Adoption creates a Python environment with system packages and installs `aiowebostv==1.1.1`. The cache still uses Caddy, FFmpeg, FFprobe and the installed Stremio engine. Caption generation can also require Swift, MLX Whisper and the configured model. Keep Tailscale Serve, the Mac’s SSH alias, paired TV keys, feed delivery SSH keys and existing service credentials. Verify the app’s background activity.

**Privacy.** With `trakt-api.enabled` in the Letto data folder, the daily job reads Trakt through its API. The Mac app no longer reads Continue Watching from streaming sites or captures the screen. You can revoke grants made for those readers, including Accessibility, Screen Recording and the protection override for Ardia. Without the API flag, the separate Trakt browser fallback still uses Ardia.

Run from this directory on the authorized Mini. Set `app` to the staged bundle. If household settings need additions, append `--settings /path/to/private.json` to **both** commands. The patch is a JSON object and cannot replace conflicting values. An active second-TV feed requires `feed_copies`.

```sh
app="/path/to/Couch Me If You Can.app"
python3 -B Server/adopt-server.py check "$app"
```

Review the job summary. The check leaves launch agents untouched. When authorized to switch, run `python3 -B Server/adopt-server.py apply "$app"`. This installs the app under `~/Applications`, registers the server and checks the continuous services and the companion’s unauthenticated response. Scheduled jobs can start immediately. Verify the server dashboard, existing phone access, playback, daily refresh, feed delivery and each enabled watcher. Confirm the services return after a fresh login before retiring old code.

**Retirement and recovery.** Run `python3 -B Server/adopt-server.py retire` only after those checks pass. This moves the old Letto scripts, standalone helper apps and watcher directory into the backup. Keep the backup and `adoption.json` for recovery. On a failed switch the installer attempts recovery. For an interrupted switch or a later rollback, wait for idle playback and run `python3 -B Server/adopt-server.py rollback`. This restores the saved app, files and previously loaded agents. If a restore conflict or agent startup fails, retain the record, resolve the reported problem and retry **rollback**. Check the original companion and cache before resuming playback. The prepared Python environment and copied keys remain private on disk.

### Update an adopted Mini

Build and verify the replacement bundle, then stage it separately on the Mini. Compare the installed and staged server scripts first so that an upgrade does not silently discard local changes. Use an idle window with no playback, download, conversion or feed job in progress. Quit the app, unregister its bundled LaunchAgent, and confirm the server has stopped. Retain the previous signed bundle for recovery. Install the new bundle at `~/Applications/Couch Me If You Can.app` and register its server in the Mini owner’s logged-in session. Keep the existing private support directories and pairing state. The adoption script is for the initial migration.

```sh
app="$HOME/Applications/Couch Me If You Can.app"
"$app/Contents/MacOS/Couch Me If You Can" --status-server
launchctl print "gui/$(id -u)/me.jaack.tvhub.server"
```

Use the executable above with `--unregister-server` before replacing the bundle and `--register-server` after replacement. Confirm `enabled` after registration, check that `launchctl` reports the agent running, and check the dashboard for fresh service status. Verify an existing pairing can stream, the queue refreshes after stopping an episode, and the feed reaches each configured TV. For a bundle rollback, unregister the new app’s server, restore the previous bundle at the same path and register its server. The adoption rollback restores the original standalone agents.

### Standalone companion only

The following installation and removal steps apply to the legacy `me.jaack.tvhub.mobile` agent. On an adopted Mini, use the app’s server and recovery steps above.

For a **new** installation only, place [mobile.py](Companion/mobile.py), [catalogue.py](Companion/catalogue.py), [living_room.py](Companion/living_room.py), [youtube.py](Companion/youtube.py) and [install.sh](Companion/install.sh) in the Mini owner’s private `~/Library/Application Support/TV Hub Mobile` directory. Run `./install.sh` there once after the TV service and Tailscale are running. The installer refuses an occupied port or a previous setup. Check `tailscale serve status` and `launchctl print "gui/$(id -u)/me.jaack.tvhub.mobile"` on the Mini.

If a phone is lost or disconnected while offline, the operator can invalidate **all** mobile pairings and any outstanding code by running `/opt/homebrew/bin/python3 mobile.py revoke-all` in the companion directory. All phones must pair again. To retire mobile access, remove only the mobile listener with `tailscale serve --https=10443 off`, unload the mobile agent with `launchctl bootout "gui/$(id -u)/me.jaack.tvhub.mobile"`, and move its plist out of LaunchAgents. Verify the other listeners remain active. Preserve the shared TV configuration and cache.

The included companion adds optional byte counts for ready videos and distinguishes missing files from busy playback sessions. Downloads also work with the previous media contract. TV Hub acquires a separate lease, checks the size with HEAD, performs a single authenticated GET and renews the lease during longer downloads. iPhone copies live in Application Support, excluded from backup. The app verifies the checksum before local playback.

## Mac cache dashboard

Open the Mac app on the cache host and choose **Open Server Dashboard** in Settings. It shows the live queue, current download or conversion, recent cached items, and the media-cache space in use. A waiting item with a scheduled retry can be sent back to the worker queue with **Retry now**. During series playback the worker prioritizes the next aired episode. It can prefetch up to four more after that and rebuild the queue on refresh after local playback stops.

The dashboard uses an owner-only Unix socket beside the cache state. The unified Mac app includes the worker and companion. For standalone installations only, install `daily/cache_server.py`, `daily/cache_media.py`, `daily/cache_dashboard.py`, and `daily/youtube_discovery.py` together under the same account as the Mac app. Keep a copy of the previous app and worker files, then restart the cache worker and companion when playback and downloads are idle. Verify cache reads and playback after the restart. To roll back, restore the previous files and app and restart the two agents. Cache media and pairing data stay in their existing locations.

## Search and Discover

Search matches your on-device shelves and saved titles. The updated companion adds paged Trakt results and an optional personal IMDb index. Use a title, an alternate title, a year, a title with a year, or an IMDb title ID. The All, Movies and Series filters apply to both local and remote results. Search loads each active source in pages of 25. When one source is unavailable the other stays usable. The previous iPhone build can still request the original unpaged search.

The companion reads Trakt through Letto’s installed `trakt_api.py` and `local_settings.py` under the same lock used by the TV service for session renewal. It sends search terms to Trakt. IMDb lookups run locally. Discover shows at most ten personal rows from related titles in the viewing queue and Trakt’s movie and series recommendations. The release calendar and general charts are excluded. Existing saves remain readable. Stream and Download require the exact cached movie or episode. Play requires a completed local copy. The app checks visible poster lettering with on-device Vision and uses a logo or readable title over unlettered artwork.

### Build or refresh a personal index

Use the [IMDb non-commercial datasets](https://developer.imdb.com/non-commercial-datasets/) only for personal use under [IMDb’s terms](https://help.imdb.com/article/imdb/general-information/can-i-use-imdb-data-in-my-software/G5JTRESSHJBBHTGX). The files contain a subset of IMDb. The index includes non-adult films, shorts, TV movies, specials, videos, series and miniseries with available translated names. Individual episodes, games and people are outside this search. Keep both source files and the database private and out of the app, repository and distribution packages.

On the authorized host, run the following in the private companion directory with Python 3 and SQLite FTS5. Allow several GB of temporary space for the downloads, import and any previous index.

```sh
(
  set -eu
  umask 077
  input="$(mktemp -d)"
  trap 'rm -f "$input/title.basics.tsv.gz" "$input/title.akas.tsv.gz" && rmdir "$input"' EXIT
  for dataset in title.basics title.akas; do
    curl -q --fail --location --retry 2 --output "$input/$dataset.tsv.gz" \
      "https://datasets.imdbws.com/$dataset.tsv.gz"
  done
  /opt/homebrew/bin/python3 -B catalogue.py "$input" --target "$PWD/catalogue.db"
)
```

The importer replaces the previous database atomically after reading both gzip streams and checking the text index. Repeat to refresh. Information courtesy of IMDb (https://www.imdb.com). Used with permission.

For an authorized standalone mobile companion upgrade, retain the previous companion source, replace the four companion Python modules together and restart the mobile agent. Keep the existing pairing state, owner and listener. Check the original library and search, then a paged search with a known ID. The YouTube shelf on TV also requires the matching cache server and TV clients. To roll back the mobile companion, restore the previous source and app build and restart the mobile agent. The database is independent of pairing and playback state. No installer rerun is needed.

## Build and test

Use Xcode 27.3 with the iOS 27 SDK, XcodeGen, Python 3 and FFmpeg. Run from this directory. XcodeGen uses [project.yml](project.yml), the local [TVHubGlass](Packages/TVHubGlass/Package.swift) package and Nuke 13.0.0.

```sh
xcodegen generate
python3 -m unittest discover -s Companion
python3 -B -m unittest discover -s Server
work="$(mktemp -d)"
ffmpeg -v error -f lavfi -i testsrc2=size=960x540:rate=24 -t 42 -c:v libx264 -pix_fmt yuv420p -movflags +faststart "$work/test.mp4"
python3 Fixtures/fixture.py "$work/test.mp4" --downloads
```

Add `--trakt` to exercise a synthetic account with two plays of the same episode, separate ratings, shared progress and a Watchlist. Restart without that flag for the original unlinked download and pairing scenarios. The synthetic account is held in memory and never connects to Trakt.

For playback tests, generate two audio tracks and start the extended fixture in place of the simple one above.

```sh
ffmpeg -v error -f lavfi -i testsrc2=size=960x540:rate=24 -f lavfi -i sine=frequency=440 -f lavfi -i sine=frequency=330 -t 42 -map 0:v -map 1:a -map 2:a -metadata:s:a:0 language=eng -metadata:s:a:1 language=ita -c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart "$work/tracks.mp4"
python3 Fixtures/fixture.py "$work/tracks.mp4" --downloads --parity
```

The extended fixture adds local examples of guide, storage, captions and simulated TV controls. Only the Study target succeeds. Separately run the paired Trakt recovery and compatibility tests with `--downloads --trakt` and no `--parity`. Validate PiP start, background, restoration, interruption, close, external routing and downloaded playback on a physical iPhone before wider distribution.

Leave the fixture running in that terminal while testing. Only a simulator Debug build accepts `http://127.0.0.1:19190` with the fixture code `012345ABCDEF`. Use a fresh, isolated Duo simulator. Never pair a UI test with a household library.

- Run `./pair.command --check` on the Mac to generate and decode a synthetic QR locally without issuing a real code. The normal window reads the address and code through a pipe and closes after ten minutes.
- Run the TVHub test scheme for URL checks, shelf ordering, persistence, search cancellation, media playback, seeking, resume and revocation.
- Use the fixture’s `--downloads` mode for the DownloadTests in both schemes. It paces full transfers and simulates missing media for Klaus, a denied request for Silo and an expired session for Blade Runner 2049. Range requests to the ordinary sample stay fast. Follow each `DOWNLOAD_POSE` line within five seconds on the isolated Duo. At `DOWNLOAD_FRAME` capture the indicated display at native resolution. Simulator Debug builds accept `TVHUB_TEST_PATH` values `wifi`, `cellular`, `both` and `off`. These simulate route decisions. They cannot verify carrier behavior.
- Run TVHubDuo’s PairFlowTests on an isolated simulator to cover mock scanner input, approval, manual pairing and recovery with the loopback fixture. Run testConfirmationLayout again on the open display and in both half-open orientations. On a real phone also check the camera permission prompt, QR focus, cancellation and successful scan.
- Run `DuoTests/testTabletopHomeConnection` in the TVHubDuo scheme with the isolated Duo half-open in portrait. Check that the connection sheet opens and closes without moving Up Next across the hinge.
- Run `DuoTests/testCatalogue` in the TVHubDuo scheme on the open portrait display to check the status row, search, typed filters, paging, source actions, availability and recovery. The synthetic Dune search uses small pages so the test exercises continuation. The fixture accepts `--catalogue /path/to/catalogue.db` for additional local queries.
- Run `DuoTests/testDuo` in the TVHubDuo scheme with the simulator initially closed in portrait. Follow the `DUO_POSE` lines in the test log, moving the hinge within six seconds. Apply the requested orientation within five seconds at each `DUO_ORIENTATION` line. At `DUO_FRAME`, capture the active display at native resolution. The cover and inner screens have different display IDs. Use the book frame for half-open landscape and the laptop frame for half-open portrait in Frames CLI.
- Stop the fixture with Control-C and remove its temporary video after testing. Test data and the loopback address are excluded from the Release app.

## Internal beta

Git ignores `Config/Local.xcconfig`, so every new checkout or worktree needs its own copy. On the Mini, restore the household file before generating the project.

```sh
cp "$HOME/Library/Application Support/Couch Me If You Can/ios-Local.xcconfig" Config/Local.xcconfig
```

Archiving fails if the direct route is missing. After export, check that `TVHubDirectHost` and `TVHubDirectAddress` in the app’s Info.plist are filled in.

Archive the TVHub Release scheme for iOS. Use a matching App Store distribution profile for `me.jaack.tvhub` and export with `testFlightInternalTestingOnly=true`. Verify the signature, version, build, distribution entitlements and exported internal-only flag. Use the authorized asc profile to confirm the exact App Store Connect record and upload. Verify processing and internal group membership before calling the build available.

On a physical Duo, test Wi-Fi only, cellular only, both enabled and both disabled. With both enabled start a Wi-Fi download and turn Wi-Fi off. Verify no video bytes on cellular until permission is granted. Recheck the size, pause, wait, cancel, and try a fresh transfer. With both off, relaunch, play and seek a completed copy, remove it and verify recovery. Then turn on cellular alone and use Tailscale. Check search, cached playback, seeking, an interruption and retry, and resume after relaunch. Check both panels, rotation, Split View, VoiceOver and larger text. Simulator captures and Mac access to the private endpoint cover separate parts of this path.
