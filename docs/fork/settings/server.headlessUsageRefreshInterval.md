# `server.headlessUsageRefreshInterval`

Default: `600000`, which differs from upstream's. Decided in [#42](https://github.com/scuttletoby/t3code/issues/42).

How often the server reads usage limits while no app is open, in milliseconds. On by default every
10 minutes, so pacing has current numbers on a machine nobody is looking at. Read only: it changes no
thread, setting or install. Never more often than the provider status refresh.

Switch off in `settings.json`: `"headlessUsageRefreshInterval": 0`.
