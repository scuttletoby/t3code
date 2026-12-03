# `server.automaticUpdates`

Default: `false`, which leaves the machine as upstream's. Decided in [#41](https://github.com/scuttletoby/t3code/issues/41).

A server installed as a boot service (`t3 service install`) updates itself to the newest fork release
once no thread is working. Off: it updates only when someone runs `t3 update` or presses **Update**.
Upstream has a setting of this name pending (not on its `main` yet); the fork keeps `false` through every sync.

Switch on: **Settings → Fork**, section Automatic updates, "Update automatically", or in `settings.json`:
`"automaticUpdates": true`. An
admin policy with updates `"off"` still wins. Details: [updates.md](../updates.md).
