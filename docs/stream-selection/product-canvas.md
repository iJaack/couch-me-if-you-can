# Playable cache and native 4K upgrades

Jaack approved these playback rules on 23 December 2026 after the Game of Thrones
S01E03 and S01E04 cache attempts.

- Prefer a verified HD fallback for the current and upcoming episodes while native UHD is pending. Protect it through UHD verification and active playback.
- Publish a verified episode with the requested audio even when its matching captions are pending. Keep searching and generating validated captions independently. Show the pending language in episode details.
- Stage a verified native UHD picture beside its playable fallback. Keep the episode timeline, audio tracks, caption timing and resume point. Offer a Switch to 4K control in active webOS playback. Start new TV sessions on the verified higher-quality copy.
- Recover from UHD startup, seek or playback failures at the saved position. Retire the fallback after UHD playback and seeking succeed on the TV and all leases are idle, including leases from other household profiles.

The Mini can reuse an existing local export placed in the owner-managed
`media-cache/native-uhd/<episode-id>.mp4` inbox. The worker applies the same
cut, audio and decode checks before publication and leaves the input alone.

Test the shared Mini worker and webOS player with isolated media, existing state and two viewers. Cover catalogue and local source intake, missing captions, actual seeking and resume, failure recovery, eviction and restart. Keep the cache cap and disk floor. The cache uses its existing alternate MP4 and lease formats with optional metadata. Appliance deployment and physical Letto and Divano checks require a separate release. For rollback, retain the compatible copy until verification passes and use a cache snapshot for any older worker that needs it.

On 24 December Jaack requested the same policy for existing episodes and movies.
Scan retained, owned HD files after the foreground queue without changing pins,
watch state or expiry. Recheck existing UHD alternates like inbox files. Never
let legacy upscaling replace these fallbacks. Test retained episode and movie
selection, retirement, readiness and failure in isolation. Keep the prior signed
Mini bundle and state for rollback. Existing playback and lease checks still apply.

### Recovery for background UHD downloads

Prefer well-seeded video when keeping the cached audio. Allow large transfers
more time under the shared rate limit, while retaining stall, storage and
preemption checks. Retry incomplete transfers after the source cooldown within
the existing attempt cap. Distinguish missing sources and validation failures
in worker logs. Preserve HD until the existing TV playback and seek gate passes.
Keep at most one paused UHD transfer in private scratch space when interrupted.
Resume only the same title, torrent, file index and size. Never reuse failed
trials. Validate the complete result before offering it to the player.

### Language replacement retries

The Mini can publish a verified episode with the requested audio while matching
captions are pending, including when replacing another language. Preserve lease,
signature, movie and language checks. Remove captions from the old cut on a
successful swap. If the same replacement is interrupted while still eligible,
defer it so background upgrades can proceed. Test both outcomes and restart
in isolation. Use the existing retry and language records without migration.
Retain the signed predecessor and verify idle playback before restarting.

### 24 December 2026 · Recover stalled transfers and check frame timing

On the Mini, retry a timed-out loopback transfer once from its existing byte
offset only after meaningful progress, within the original time and space budget.
Use the same source and keep cancellation and alternate sources available.
For a near-zero UHD match, recheck all eight scenes at the shared native
frame rate. Retain the 50 ms limit and require a distinct consistent peak. Reject ambiguous, shifted
or different cuts. Check with isolated transfers and paired video fixtures.
No change to missing sources, playback, leases, HD retirement or stored formats.
Keep the previous signed worker for rollback and switch only when idle.

A local UHD inbox file can be checked even after network attempts are exhausted.
Keep its retry budget separate and bounded, with no network fallback from this
check. A local probe timeout must not spend a network attempt. Cover cooldown,
changed file signatures and the original playback protections in isolated tests.

### 24 December 2026 · Keep retained UHD upgrades moving

Retry retained HD titles hourly even after three attempts. Keep shorter transient
delays and give interrupted transfers a minute. Prioritize a saved partial and
its exact eligible source before fresh UHD transfers, behind foreground jobs.
Do not reset exclusions, change SD repairs, relax validation or retire HD early.
Check restart from old timers, source reorder, isolation and playback precedence
with fixtures, then verify the saved offset on the idle Mini. Retain the signed
predecessor and existing retry row format for rollback.
