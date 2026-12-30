# `client.desktopUpdatesOncePerDay`

Default: `false`, which leaves the machine as upstream's. Decided in [#3249](https://github.com/scuttletoby/t3code/issues/3249).

This fork publishes many builds a day. On, the desktop app offers at most one of them in 24 hours:
its checks at startup, every hour and after wake wait until a day has passed since the last offer,
over restarts too. **Check for Updates** always checks. Off, each check can offer the newest build, as
upstream's app does. The switch is **Settings → Fork → Offer app updates once a day**, shown in the
desktop app only. It says nothing about a server's own updates
([`server.automaticUpdates`](server.automaticUpdates.md)).

Existing installations keep their saved choice. Without a saved choice, only earlier fork runs
with a saved backend port and no offer history keep every offer. Other existing installations
keep the daily limit. The migration saves preferences before marking the upgrade complete.

- **Missing or incomplete offer history** means the next check runs. The setting stays.
- **Client settings unreadable:** no check is held back.
- **Clock set back:** the next check runs.
