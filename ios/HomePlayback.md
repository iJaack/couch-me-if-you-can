# Paired home playback

Jaack approved automatic home playback on 28 December 2026. A paired iPhone,
iPad or MacBook finds TV Hub on Wi-Fi or Ethernet and uses the paired HTTPS
identity to stream the existing cache. No new pairing or TV interaction.
Discovery is only a hint. Denied permission, missing service or failed TLS
returns to the existing private route where permitted. Never replay an
ambiguous write or retry an authorization denial. Recheck after network changes.

Verify with isolated certificates, tokens and media, client builds, denial and
cross-route lease tests and the webOS suite. Before release, independently play
on all three devices with Tailscale off, switch networks during playback, deny
local permission and check both TVs. The Apple 1.3 rollout requires these checks. Preserve the old
loopback route, device store and TV settings throughout migration and rollback.

## Operator prerequisites for a separately approved rollout

The feature stays off on the Mini until configured. In the mobile service's
private state directory (the existing --root), provision home.crt (PEM chain)
and home.key (matching PEM key, owner only) for the exact existing paired
.ts.net hostname. Use a publicly trusted certificate issued for the Mini,
with renewal and a service restart before expiry. Never put keys in the app,
repository or shared cache. The client uses normal platform trust and SNI.
No new trust roots or exceptions are required.

Write the Mini's reserved private IPv4 address to home-ip last. The listener
binds that address on TCP 19191 and accepts its home /24 only. Confirm the
home subnet and guest isolation before enabling. Allow Bonjour on the home
network and grant Local Network permission to the clients. The companion
registers TV Hub._tvhub._tcp.local. via macOS dns-sd. Check for name conflicts
and confirm the service resolves on Wi-Fi and Ethernet. The existing remote
listener still requires Serve identity. Pairing is unavailable on the LAN.

Restart the companion only at an approved idle window. Check both listeners,
certificate expiry and the device matrix above. Missing or invalid setup
leaves remote access available. To disable, remove home-ip and restart the
companion. Preserve devices.json, the cache and TV services. Older clients
continue to use their existing route.
