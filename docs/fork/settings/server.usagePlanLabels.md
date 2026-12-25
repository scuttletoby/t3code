# `server.usagePlanLabels`

Default: `{}`, which leaves the machine as upstream's. Decided in [#2748](https://github.com/scuttletoby/t3code/issues/2748).

Optional map from provider instance id to a custom plan label (for example `Pro`) shown in the
**Usage · Limits** reset popover and used when a provider does not report a subscription tier. When
no account in a window reports a plan and no override is set, the Plan column is omitted cleanly.

Configure in **Settings → Fork** or in `settings.json`, e.g.:

```json
"usagePlanLabels": { "antigravity": "Pro" }
```
