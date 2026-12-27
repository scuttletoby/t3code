# `client.desktopUpdatesOncePerDay`

Default: `true`, which differs from upstream's. Decided in [#3009](https://github.com/scuttletoby/t3code/issues/3009).

This fork publishes many builds a day. On, the desktop app offers at most one of them in 24 hours:
its checks at startup, every hour and after wake wait until a day has passed since the last offer,
over restarts too. **Check for Updates** always checks. Off, each check can offer the newest build, as
upstream's app does. The switch is **Settings → Fork → Offer app updates once a day**, shown in the
desktop app only. It says nothing about a server's own updates
([`server.automaticUpdates`](server.automaticUpdates.md)).

**An app that already ran a fork build keeps every offer.** On the first start with this setting, the
app looks for `fork-desktop-backend-port.json` in its state folder, which each fork build writes on its
first start (since #2316). When it is there, the app saves the setting off. That happens once: after it,
only the person changes the setting. Someone who moves here from stock T3 Code counts as new.

State, in `fork-desktop-update-pace.json` next to it: the last build offered and when.

- **Stopped half-way:** the setting is saved before the pace file, so a start that stops between them
  does the same again.
- **Pace file empty or cut off:** read as no offer yet, so the next check runs. The setting stays.
- **Pace file deleted:** the app counts as one that ran a fork build, and offers every build again.
- **Client settings unreadable:** no check is held back.
- **Clock set back:** the next check runs.
