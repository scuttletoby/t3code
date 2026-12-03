# `server.automaticUpdatesQuietCommand`

Default: `""`, which leaves the machine as upstream's. Decided in [#5](https://github.com/scuttletoby/t3code/issues/5).

An optional program asked before each automatic update; a non-zero exit means "not now". Used only
while `automaticUpdates` is on. Empty: no program is asked.

Set: **Settings → Fork**, section Automatic updates, under Advanced, "Ask a program before updating", or in `settings.json`:
`"automaticUpdatesQuietCommand": "/path/to/quiet-check"`. Details:
[updates.md](../updates.md).
