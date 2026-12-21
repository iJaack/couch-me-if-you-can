# Live TV catalog for the Mini

`live_catalog.py` is the daily catalog job for LIVE-01 and LIVE-02. Use this standalone command for catalog checks in a disposable directory. Use an existing private, persistent data directory with separate paths for the client feed, the report and the allowlist. The job creates the files but expects their parent directories to exist.

```sh
python3 -B daily/live_catalog.py \
  --feed /path/to/private/feed/live.json \
  --report /path/to/private/owner/live-candidates.json \
  --allowlist /path/to/private/owner/live-allowlist.json
```

For a dry run, create disposable output paths and omit `--allowlist`. This contacts the five iptv-org metadata endpoints and lists eligible sources in the candidate report without contacting their hosts. The feed contains zero channels. To retain an empty selection in the scheduled job, use `[]` in the allowlist.

## Review and publish a channel

1. Open `live_review.html` in a browser and load the private candidate report using **Candidate report**. Optionally import the previous allowlist to restore approvals with the same exact URLs. The page works offline and displays source and logo URLs as text.
2. Search by channel name or country, choose a source and confirm that it is authorized to carry the channel for free. iptv-org membership and a playable URL are insufficient to establish this. Skip subscription channels and sources whose rights or ownership you cannot verify. Tick the channel and choose its free access type. A display number and a reviewed logo are optional.
3. Choose **Download allowlist** and replace the old allowlist atomically, so a scheduled run sees one complete selection. The resulting file contains one entry per selected channel. The accepted access values are `free-to-air`, `broadcaster-run`, and `free-ad-supported`. For manual review, use this format and copy the exact ID and URL from the chosen row.

   ```json
   [
     {
       "id": "Example.it",
       "stream": "https://tv.broadcaster.example/live/index.m3u8",
       "access": "free-to-air",
       "number": "42",
       "logo": "https://images.broadcaster.example/logo.png"
     }
   ]
   ```
4. Check the next run. `passed` means the approved HLS playlist and first media segment passed the check. `failed` rows are excluded from the client feed. `missing_approvals` lists approved IDs with no eligible exact matching URL. Review any alternate URL before changing the allowlist.

The publication filter limits the catalog to Italian channels and international sports and excludes closed, NSFW, blocklisted, upstream-labelled, custom-header, plain HTTP and raw-IP sources. The probe checks DNS for public unicast addresses and uses TLS with the original hostname. It follows HLS playlist and segment references on the validated HTTPS hostname. The two verified Sportitalia and SoloCalcio distribution URLs may return one initial HTTP 302 to either `origin-001.streamup.eu` or `origin-003.b-cdn.net` with the exact same path and no port, query, or fragment in the redirect URL. The feed keeps the approved distribution URL, and the probe resolves subsequent HLS references on the validated origin. Other redirects, cross-host references on the probed path, encrypted streams and ended playlists fail the check. The checked playlist and first segment establish availability at probe time. The report remains private and may contain sources the owner has yet to review.

The client feed has `schema: 1`, a UTC ISO 8601 `generated_at` timestamp and a `channels` array. Each entry has `id`, `name`, `country`, `categories`, `stream`, `quality`, `guide_key`, `guide_site`, `logo` and `number`. Guide keys are XMLTV site IDs. Logo, quality, guide key, guide site and number can be null. Use the site and key together for programme lookups. The bundled Mini job runs `live_feed.py` when `live.enabled` and `live-allowlist.json` exist in its private data directory. Activation requires owner approval. It refreshes daily or on the next run after selection changes. After a failed stream probe, the job waits at least one hour before retrying unless the selection changes. A successful refresh restores the daily interval. The job builds the feed locally, keeping `live-candidates.json` private and publishing `live.json` atomically after schedule collection. No additional service is required.

The server uses the iptv-org guide mappings for TV.blue.ch and Xumo with their JSON listings. Numbered channels use the existing Tivù guide. Missing listings leave a playable channel without programme text. Both feeds recheck approvals and omit streams after 36 hours. Remove `live.enabled` and refresh the Home feed to disable streams. Previously cached feeds expire at the supplied `expiresAt` Unix timestamp.

If the upstream fetch or schema validation fails, the job exits nonzero and keeps the previous feed and report timestamps. It still applies local allowlist removals and changed stream approvals to the previous feed. A successful fetch drops sources removed or changed upstream. Stop the job and remove the feed to roll back publication.

Run the fixture suite with `python3 -B -m unittest discover -s daily -p test_live_catalog.py`.
