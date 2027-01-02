# `server.automaticUpdates`

Default: `true`, which differs from upstream's. Decided in [#3249](https://github.com/scuttletoby/t3code/issues/3249).

A server installed as a boot service (`t3 service install`) updates itself to the newest fork release
when no agent or terminal command is running, and never on a machine whose updates another tool runs
([`server.updateCommand`](server.updateCommand.md)). Existing installs upgraded from before #3249
keep `false` unless they had turned it on. Off: it updates only when someone runs `t3 update` or
presses **Update**.

Switch off or on: **Settings → Fork**, section Automatic updates, "Update automatically", or in `settings.json`:
`"automaticUpdates": true`. An
admin policy with updates `"off"` still wins. Details: [updates.md](../updates.md).
