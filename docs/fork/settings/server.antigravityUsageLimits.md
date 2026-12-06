# `server.antigravityUsageLimits`

Default: `true`, which differs from upstream's. Decided in [#1149](https://github.com/scuttletoby/t3code/issues/1149).

Shows a Google account Antigravity instance's plan limits, read from the CLI's own `/usage` report
(CLI 1.5.18 or later; it normally spends no model turn, and T3 calls no Google API). On by default, and
runs only for an instance whose usage access is allowed (asked in the app, or in its provider settings). Each run
reads that instance's own sign-in through a copy in a throwaway home folder, so it never reads or
writes the real `~/.gemini` or the instance's own sign-in file; a sign-in to another account hides
the old reading at once. A business account whose sign-in lives in the system keyring (no file of
its own) is not read, as that keyring is shared with other accounts. Runs at most every 10 minutes, and
only while [`headlessUsageRefreshInterval`](server.headlessUsageRefreshInterval.md) is on and the host
may do background work (not locked, on battery or in low power, as the background activity
settings say); a refresh of the provider or a turn that hits a usage limit asks again after a
minute. A CLI that answers `/usage` with a model turn is not asked again until its version changes,
also after a restart. API key and Vertex instances are not affected.

Switch off in `settings.json`: `"antigravityUsageLimits": false`.
