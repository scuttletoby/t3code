# `server.hiddenUsageWindows`

Default: `[]`, which leaves the machine as upstream's. Decided in [#2748](https://github.com/scuttletoby/t3code/issues/2748).

Hides specific rate-limit window rows on the **Usage · Limits** screen without changing pacing or
agent limits. Each entry can be a `<driver>:<windowId>` key (for example `antigravity:3p-5h`), a
window id, a window label, or a shared bucket prefix (for example `Claude & GPT (shared)`).

Configure in **Settings → Fork** or in `settings.json`, e.g.:

```json
"hiddenUsageWindows": ["Claude & GPT (shared)"]
```
