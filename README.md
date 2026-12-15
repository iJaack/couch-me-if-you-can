# TV Hub

TV Hub brings Trakt Up Next, watchlists, streaming search, and Italian live TV into a remote-friendly interface for LG webOS. Its companion service manages local playback, cache retention, and subtitle preferences.

This is the development baseline. The backend tests run from a clean checkout. The TV interface still needs portable build inputs before a fresh checkout can produce an installable package.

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

1. Confirm the license for TV Hub’s new code. The launcher inherits code from webOS Vibehack, and the original MIT and font notices are included. [webOS Vibehack](https://github.com/iJaack/webos-vibehack) · [MIT notice](LICENSES/webos-vibehack-MIT.txt) · [Outfit font license](daily/app/fonts/OFL.txt)
2. Provide neutral demo data, a default app list, and artwork with clear redistribution rights. Add a portable webOS build and test installation on a clean setup. Document which features work in LG Developer Mode and which rely on rooted webOS or the companion service. [LG webOS CLI developer guide](https://webostv.developer.lge.com/develop/tools/cli-dev-guide)
3. Give users a setup path for their own Trakt authorization, cache directory, and optional source adapters. Review provider permissions before enabling or documenting any source adapter for public use. Keep cached media, account credentials, and household data private.
4. Verify the release from a clean checkout. Review the full Git history for secrets and private data, then tag the verified revision in the public repository.
