# Remove watched titles everywhere

On 25 December 2026 Jaack asked that an episode or movie watched anywhere be
removed from everywhere. There is no project `AGENTS.md`.

| ID | Behavior | Check |
| --- | --- | --- |
| US-01 | A confirmed play from any device removes the iPhone copy, or its unfinished transfer, at the next sync. | `TraktTests` |
| US-02 | A new play releases "Keep on Mini" for movies as it already does for episodes. | `daily/test_cache.py` |
| US-03 | Downloading or pinning a title after watching it keeps it for a rewatch until its next play. | Both suites |

- Titles that are playing stay until playback ends. A play removed from history
  does not count. A failed delete retries at the next sync.
- Each household profile keeps its own references. A shared Mini file goes when
  neither profile needs it.
- No new screens or controls. `requested` and `pin_plays` are optional fields, so
  older records and state files load unchanged, and rollback needs no migration.
- The Mini server and a new iPhone build ship separately and need release approval.
- Owner-made files in `Letto/Exports` are outside the cache and out of scope.
