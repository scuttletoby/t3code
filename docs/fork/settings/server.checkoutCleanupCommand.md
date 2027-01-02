# `server.checkoutCleanupCommand`

Default: `[]`, which leaves the machine as upstream's: no command runs. Since [#3016](https://github.com/scuttletoby/t3code/pull/3016).

A program and its fixed arguments that T3 runs, without a shell, when a thread, a delegated task or a linked pull
request ends. T3 appends `event` and what ended. The
[checkout-cleanup kit](../../../fork-kit/checkout-cleanup/README.md#events-from-t3-code) is such a program: it removes
the checkouts nobody needs any more. The program must be a full path.

Settings file only, in `settings.json`:

```json
{
  "checkoutCleanupCommand": [
    "/usr/bin/python3",
    "-I",
    "-B",
    "/opt/checkout-cleanup/bin/checkout-cleanup",
    "--config",
    "/etc/fork-kit.json"
  ]
}
```

T3 reads it for each batch of events, so a change needs no restart, also in the desktop app. A value that is not a list
of texts reads as off, with a warning in the server's log. A go-live rehearsal always runs with it off.

It replaces the environment variable `T3_CHECKOUT_CLEANUP_COMMAND`, which the desktop app could not be given in a way
that lasts through a restart of the machine.
