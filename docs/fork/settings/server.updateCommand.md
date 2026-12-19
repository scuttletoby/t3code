# `server.updateCommand`

Default: `""`, which leaves the machine as upstream's. Decided in [#1656](https://github.com/scuttletoby/t3code/issues/1656).

A program (its full path) that installs every update of this server instead of T3: the Update
button, a client's request and automatic updates. A stage-only download stays T3's. T3 runs it with
no arguments and `T3CODE_UPDATE_TARGET_VERSION`, `T3CODE_UPDATE_CURRENT_VERSION` and
`T3CODE_UPDATE_ORIGIN` (`manual` or `automatic`) set, and waits up to two minutes. Exit 0: it took
the update over and restarts T3 itself. Any other exit refuses, and its first output line is what T3
shows. A golive-managed machine names the kit's `bin/t3-golive-update`, so every update is a
`t3-golive switch`. Empty: T3 installs updates itself.

Set: **Settings → Fork**, section Automatic updates, under Advanced, "Run updates with a program", or
in `settings.json`: `"updateCommand": "/usr/local/libexec/t3-golive/current/bin/t3-golive-update"`.
Details: [fork-kit/golive/README.md](../../../fork-kit/golive/README.md).
