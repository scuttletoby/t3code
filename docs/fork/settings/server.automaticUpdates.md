# `server.automaticUpdates`

Default: `false`, which leaves the machine as upstream's. Decided in [#41](https://github.com/scuttletoby/t3code/issues/41).

A server installed as a boot service (`t3 service install`) updates itself to the newest fork release
while agents work: every run pauses between two steps, T3 restarts on the new
build, and the runs go on. A step is never cut off; a run still busy after 10 minutes is waited for with
nobody paused, and the update tries again when that step ends. Meanwhile
the threads of that machine show a banner; **Not now** in it ends the pause, and automatic updates then wait one
hour (a restart of T3 forgets that wait). Off: it updates only when someone runs `t3 update` or presses **Update**.
Upstream has a setting of this name pending (not on its `main` yet); the fork keeps `false` through every sync.

Switch on: **Settings → Fork**, section Automatic updates, "Update automatically", or in `settings.json`:
`"automaticUpdates": true`. An
admin policy with updates `"off"` still wins. Details: [updates.md](../updates.md).
